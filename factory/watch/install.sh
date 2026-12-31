#!/usr/bin/env bash
set -euo pipefail
# Install only into the previously empty locations checked at intake.
cd /opt/popcorn-watch
sha256sum --check release.sha256
backup=/var/backups/popcorn-watch
state=/var/lib/popcorn-watch
window=/var/lib/popcorn-chrome/release/helper/slack_window.py
helper=/opt/popcorn-door/factory/helper
units=(popcorn-{watch,daily}.{service,timer})
exec 8<>/run/popcorn-chrome-release.lock
flock -n 8
exec 9<>/var/lib/popcorn-chrome/state/chrome-proof-lock.popcorn
flock -n 9
for path in "$backup" "$state" "$helper/slack_window.py" "${units[@]/#//etc/systemd/system/}"; do
    [[ ! -e "$path" && ! -L "$path" ]] || { echo "Refusing to replace $path"; exit 1; }
done
[[ "$(stat -c '%U:%G:%a' "$helper")" == root:popcorn:750 ]]
[[ "$(stat -c '%U:%G:%a' "$window")" == root:popcorn:640 ]]
[[ "$(sha256sum "$window" | cut -d' ' -f1)" == 2ff8f93882279669ea99efa3d851fe29d10a3ea6359a374ef77ed934aedfca43 ]]
cmp "$helper/keeper.py" keeper.py
cmp "$helper/popcorn_settings.py" popcorn_settings.py
systemd-analyze verify "${units[@]}"
mkdir -m 0700 "$backup"
cp -a "$helper" "$backup/helper"
cp -a "$window" "$backup/slack_window.py"
diff -qr "$helper" "$backup/helper"
cmp "$window" "$backup/slack_window.py"
printf 'absent %s\n' "$state" "$helper/slack_window.py" "${units[@]}" > "$backup/before.txt"
install -d -o popcorn -g popcorn -m 0700 "$state" "$state/log"
chown root:popcorn . ./*.py
chmod 0750 .
chmod 0640 ./*.py
python3 -IB link_keeper.py "$helper" "$window"
cmp "$helper/slack_window.py" "$window"
flock -u 9
flock -u 8
for unit in "${units[@]}"; do
    install -m 0644 "$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl start popcorn-watch.service popcorn-daily.service
cat "$state/tester-now.txt" "$state/report.json"
systemctl enable --now popcorn-watch.timer popcorn-daily.timer
systemctl is-active popcorn-watch.timer popcorn-daily.timer
