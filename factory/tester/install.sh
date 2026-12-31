#!/bin/sh
set -eu
umask 022

base=/opt/popcorn
state=/var/lib/popcorn
wall_state=/var/lib/popcorn-wall
config=/etc/popcorn
units=/etc/systemd/system
polkit=/etc/polkit-1/rules.d/50-popcorn.rules
tester=popcorn-tester.service
wall=popcorn-wall@.service
settings=
settings_stage=
settings_backup=
stage=
other=
previous=
changed=no
switched=no

[ "$(id -u)" = 0 ] || { echo 'Run install.sh as root' >&2; exit 1; }
case "${1-}:$#" in
    :0|--remove:1) ;;
    --projects:2)
        case "$2" in
            /*) settings=$2 ;;
            *) settings=$PWD/$2 ;;
        esac
        [ -f "$settings" ] && [ ! -L "$settings" ] || exit 2
        ;;
    *) echo 'Usage: install.sh [--remove | --projects FILE]' >&2; exit 2 ;;
esac
exec 9>/run/lock/popcorn-install.lock
flock -x 9

sudoers_snapshot() {
    /usr/bin/python3 -IB - <<'PY'
import hashlib
from pathlib import Path

digest = hashlib.sha256()
paths = [Path("/etc/sudoers"), Path("/etc/sudoers.d")]
paths.extend(sorted(paths[1].rglob("*")))
for path in paths:
    digest.update(str(path).encode())
    if path.exists():
        stat = path.stat()
        digest.update(f"{stat.st_mode} {stat.st_uid} {stat.st_gid}".encode())
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
print(digest.hexdigest())
PY
}

sudoers_before=$(sudoers_snapshot)

verify_sudoers() {
    [ "$sudoers_before" = "$(sudoers_snapshot)" ] || {
        echo 'The sudoers snapshot changed' >&2
        return 1
    }
}

put_units() {
    install -m 0644 "$1/$tester" "$units/$tester" &&
    sed "s|$base/current/|$1/|g" "$1/$wall" > "$units/$wall" &&
    install -m 0644 "$1/50-popcorn.rules" "$polkit"
}

drop_units() {
    rm -f -- "$units/$tester" "$units/$wall" "$polkit"
}

switch_current() {
    rm -f -- "$base/.current-next"
    ln -s "$1" "$base/.current-next" &&
    mv -Tf -- "$base/.current-next" "$base/current"
}

rollback() {
    if [ "$switched" = yes ]; then
        systemctl stop "$tester" || return 1
    fi
    if [ -n "$settings_backup" ]; then
        mv -f -- "$settings_backup" "$config/projects.json" || return 1
    fi
    if [ -n "$previous" ]; then
        put_units "$previous" && switch_current "$previous" &&
        systemctl daemon-reload && systemctl enable --now "$tester"
    else
        systemctl disable "$tester" || :
        drop_units && rm -f -- "$base/current" && systemctl daemon-reload
    fi
}

on_exit() {
    result=$?
    trap - EXIT HUP INT TERM
    if [ -n "$settings_stage" ]; then rm -f -- "$settings_stage"; fi
    if [ -n "$other" ]; then rm -rf -- "$other"; fi
    if [ -n "$stage" ]; then rm -rf -- "$stage"; fi
    verify_sudoers || result=1
    if [ "$result" -ne 0 ] && [ "$changed" = yes ]; then
        rollback || echo 'Could not restore the previous tester' >&2
    fi
    exit "$result"
}
trap on_exit EXIT
trap 'exit 1' HUP INT TERM

if [ "${1-}" = --remove ]; then
    if [ -f "$units/$tester" ]; then systemctl disable --now "$tester"; fi
    systemctl stop 'popcorn-wall@*.service'
    drop_units
    systemctl daemon-reload
    rm -rf -- "$base" "$config" "$wall_state"
    if [ -d "$state" ]; then
        find "$state" -mindepth 1 -maxdepth 1 ! -name log -exec rm -rf -- {} +
        chown root:root "$state"
    fi
    if getent passwd popcorn >/dev/null; then userdel popcorn; fi
    if getent group popcorn >/dev/null; then groupdel popcorn; fi
    exit 0
fi

cd "$(dirname "$0")"
set -- gate.py test_gate.py tester.py in_wall.py test_tester.py test_projects.py popcorn-tester.service popcorn-wall@.service 50-popcorn.rules install.sh wall_cargo wall_tools.py prebuild_cache.py measure.py install_toolchain.py test_wall_tools.py
hash=$(sha256sum "$@" | sha256sum)
version=${hash%% *}
release=$base/releases/$version
install -d -o root -g root -m 0755 "$base" "$base/releases" "$base/job"
if [ -L "$base/current" ]; then previous=$(readlink -f "$base/current"); fi

if [ ! -d "$release" ]; then
    stage=$(mktemp -d "$base/releases/.install-XXXXXXXX")
    for file in "$@"; do install -m 0644 "$file" "$stage/$file"; done
    staged_hash=$(cd "$stage" && sha256sum "$@" | sha256sum)
    [ "$staged_hash" = "$hash" ]
    chmod 0755 "$stage"
    chmod 0755 "$stage/install.sh"
    mv -T -- "$stage" "$release"
    stage=
fi
env -i PATH=/usr/bin:/bin HOME="$base" /usr/bin/python3 -B "$release/test_tester.py"
(cd "$release" && env -i PATH=/usr/bin:/bin HOME="$base" /usr/bin/python3 -B -m unittest test_projects)
(cd "$release" && env -i PATH=/usr/bin:/bin HOME="$base" /usr/bin/python3 -B -m unittest test_wall_tools)

if ! getent passwd popcorn >/dev/null; then
    useradd --system --user-group --home-dir "$state" --shell /usr/sbin/nologin popcorn
fi
[ "$(getent passwd popcorn | cut -d: -f7)" = /usr/sbin/nologin ]
[ "$(id -Gn popcorn)" = popcorn ]
install -d -o root -g popcorn -m 0750 "$config"
install -d -o popcorn -g popcorn -m 0700 "$state" "$state/jobs" "$state/log" "$state/tmp" "$state/projects"
install -d -o root -g root -m 0755 "$wall_state"
find "$state/log" -maxdepth 1 -type f -name '????-??-??.jsonl' -exec chown popcorn:popcorn {} +
[ ! -L "$config/projects.json" ] || exit 1
if [ ! -f "$config/projects.json" ]; then
    printf '[]\n' > "$config/projects.json"
    chown root:popcorn "$config/projects.json"
    chmod 0640 "$config/projects.json"
fi
if [ -n "$settings" ]; then
    settings_stage=$(mktemp "$config/projects.staged.XXXXXXXX")
    install -o root -g popcorn -m 0640 "$settings" "$settings_stage"
fi
runuser -u popcorn -- /usr/bin/python3 -IB - "$release" "${settings_stage:-$config/projects.json}" <<'END_SETTINGS'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from tester import STATE, Tester
from wall_tools import validate_host

loop = Tester(STATE, json.loads(Path(sys.argv[2]).read_text()))
for project in loop.projects:
    if project.config_error:
        sys.exit(project.config_error)
    if project.test_tools is not None:
        validate_host(project.test_tools)
    project.check_key()
    if project.origin and (project.checkout / ".git").exists():
        loop.check_remote(project)
END_SETTINGS
[ -x "$base/node/bin/node" ] && [ -d "$base/nodejs" ] || {
    echo 'Stage the Node wrapper and libraries under /opt/popcorn/node and /opt/popcorn/nodejs' >&2
    exit 1
}
[ -z "$(find "$base/node" "$base/nodejs" \( -type f -o -type d \) \( ! -user root -o -perm /022 \) -print -quit)" ] || {
    echo 'Node files must be owned by root and writable only by root' >&2
    exit 1
}

probe_wall() {
    other=$(mktemp -d "$state/jobs/install-other-XXXXXXXX")
    printf 'wall probe\n' > "$other/marker"
    chmod 0755 "$other"
    systemctl daemon-reload
    runuser -u popcorn -- /usr/bin/python3 -IB - "$release" "$other/marker" "$(readlink /proc/self/ns/net)" <<'PY'
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

release, other, host_network = sys.argv[1:]
sys.path.insert(0, release)
from gate import run_wall

with TemporaryDirectory(dir="/var/lib/popcorn/tmp") as source:
    result = run_wall(["/usr/bin/python3", "-IB", str(Path(release) / "in_wall.py"),
                       "--probe", other, host_network], Path(source))
    if result != ("success", None):
        status, detail = result
        sys.exit(f"Wall isolation probe failed: {detail or status}")
    result = run_wall(["/usr/bin/python3", "-IB", "-c",
                       "print('wall probe output'); raise SystemExit(37)"], Path(source))
    if result != ("exit-code", "done check failed (exit 37): wall probe output"):
        sys.exit("Wall did not report the failing command's real exit and output")
PY
    rm -rf -- "$other"
    other=
}

if [ -n "$previous" ]; then systemctl stop "$tester"; fi
changed=yes
if [ -n "$settings_stage" ]; then
    backup=$(mktemp "$config/projects.backup.XXXXXXXX")
    cp -p -- "$config/projects.json" "$backup"
    settings_backup=$backup
    printf 'Previous settings: %s\n' "$settings_backup"
    mv -f -- "$settings_stage" "$config/projects.json"
    settings_stage=
fi
put_units "$release"
probe_wall
verify_sudoers

fresh_after=$(/usr/bin/python3 -IB -c 'import time; print(time.time())')
switch_current "$release"
switched=yes
systemctl enable --now "$tester"
if ! /usr/bin/python3 -IB - "$state/alive.json" "$version" "$fresh_after" <<'PY'
from datetime import datetime
import json
from pathlib import Path
import sys
import time

path, version, started = sys.argv[1:]
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    try:
        record = json.loads(Path(path).read_text())
        if (record["version"] == version and
                datetime.fromisoformat(record["time"]).timestamp() >= float(started)):
            sys.exit(0)
    except (OSError, ValueError, KeyError):
        pass
    time.sleep(0.25)
sys.exit(1)
PY
then
    echo 'The new tester did not write fresh liveness' >&2
    exit 1
fi
verify_sudoers
printf 'Installed Popcorn %s\n' "$version"
