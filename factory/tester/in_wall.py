#!/usr/bin/env python3
"""Run one argv on a writable copy of the wall's read-only job."""
import ctypes
import errno
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from unicodedata import category

PATH = "/opt/popcorn/node/bin:/usr/bin:/bin"
JOB = Path("/opt/popcorn/job")
WALL = Path("/var/lib/popcorn-wall")


def write_outcome(job_id):
    if not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("invalid wall instance")
    outcome = " ".join(os.environ.get(key, "") for key in ("SERVICE_RESULT", "EXIT_CODE", "EXIT_STATUS"))
    with tempfile.NamedTemporaryFile(mode="w", dir=WALL, delete=False) as stream:
        stream.write(outcome + "\n")
        os.fchmod(stream.fileno(), 0o644)
    Path(stream.name).replace(WALL / f"{job_id}.result")


def prune_outcomes():
    cutoff = time.time() - 3600
    for path in WALL.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            pass


def run_has_only_directories():
    pending = ["/run"]
    while pending:
        try:
            with os.scandir(pending.pop()) as scan:
                entries = list(scan)
        except PermissionError:
            continue
        for entry in entries:
            if not stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                return False
            pending.append(entry.path)
    return True


def probe_fault(other, host_network):
    try:
        check = "non-root user"
        if os.geteuid() == 0:
            return check
        check = "private network namespace"
        if os.readlink("/proc/self/ns/net") == host_network:
            return check
        check = "network interfaces"
        lines = Path("/proc/net/dev").read_text().splitlines()[2:]
        if {line.rpartition(":")[0].strip() for line in lines} != {"lo"}:
            return check
        check = "/run"
        if not run_has_only_directories():
            return check
        for path, check in (("/etc/popcorn/projects.json", "private config"), (other, "other job isolation")):
            try:
                with open(path, "rb"):
                    return check
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.EACCES, errno.EPERM):
                    return check
        check = "read-only /opt/popcorn"
        target = Path("/opt/popcorn") / ("wall-probe-" + Path(other).parent.name)
        try:
            with target.open("x"):
                return check
        except OSError as exc:
            if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
                return check
        check = "sudo"
        sudo = shutil.which("sudo")
        if sudo and subprocess.run([sudo, "-n", "/usr/bin/true"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT).returncode == 0:
            return check
        check = "NoNewPrivs"
        if "NoNewPrivs:\t1\n" not in Path("/proc/self/status").read_text():
            return check
        for check in ("/usr/share/nodejs", "/usr/share/git-core"):
            if not Path(check).is_dir():
                return check
        check = "/usr/share/zoneinfo/UTC"
        if not Path(check).is_file():
            return check
        check = "node fs.promises.readFile"
        with tempfile.NamedTemporaryFile(mode="w", suffix=".cjs") as script:
            script.write("require('node:fs').promises.readFile(__filename)"
                         ".catch(() => { process.exitCode = 1; });\n")
            script.flush()
            for check, args in ((check, []), ("node --check", ["--check"])):
                if subprocess.run(["node", *args, script.name], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.STDOUT).returncode:
                    return check
    except (OSError, UnicodeError):
        return check
    return None


def probe(other, host_network):
    if fault := probe_fault(other, host_network):
        print(f"Wall probe failed: {fault}")
        return 1
    return 0


def child_environment(cwd):
    env = {"PATH": PATH, "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"}
    settings = JOB / "tools.json"
    if settings.is_symlink():
        raise ValueError("Project test tools metadata must be regular")
    if settings.exists():
        if not settings.is_file():
            raise ValueError("Project test tools metadata must be regular")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from wall_tools import Tools, room_settings

        env.update(room_settings(Tools.from_row(json.loads(settings.read_bytes()))))
    return env


def run():
    # Tested code has the same UID. It cannot use /proc or ptrace to modify the
    # supervisor or change its exit status into evidence of a successful check.
    if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
        return 125
    try:
        argv = json.loads((JOB / "cmd.json").read_text())
        if (not isinstance(argv, list) or not argv or
                any(not isinstance(arg, str) or "\0" in arg for arg in argv)):
            return 125
        try:
            cwd = Path(tempfile.mkdtemp(dir="/tmp")) / "src"
            shutil.copytree(JOB / "src", cwd, symlinks=True)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                return errno.ENOSPC
            # copytree stores per-file OSErrors as strings in its aggregate error.
            if isinstance(exc, shutil.Error) and exc.args[0] and all(
                reason.startswith(f"[Errno {errno.ENOSPC}]") for _, _, reason in exc.args[0]
            ):
                return errno.ENOSPC
            return 125
        env = child_environment(cwd)
        if "CARGO_HOME" in env:
            try:
                cargo = subprocess.run(["/measure/cargo", "--version"], cwd=cwd, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                return 125
            if cargo.returncode:
                return 125
        try:
            command = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.EACCES, errno.ENOEXEC):
                return exc.errno
            raise
        with command:
            tail = trimmed = ""
            output = io.TextIOWrapper(command.stdout, encoding="utf-8", errors="replace", newline="")
            while chunk := output.read(8192):
                clean = "".join(c for c in chunk if c in "\n\t" or category(c) not in ("Cc", "Cf"))
                if not trimmed:
                    clean = clean.lstrip()
                if clean.rstrip():
                    trimmed = (tail + clean.rstrip())[-600:]
                tail = (tail + clean)[-600:]
            result = command.wait()
        print(json.dumps({"exit": result, "tail": trimmed}), flush=True)
        return int(result != 0)
    except (OSError, ValueError, TypeError):
        return 125


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["--prune"]:
            prune_outcomes()
        case ["--outcome", job_id]:
            write_outcome(job_id)
        case ["--probe", other, host_network]:
            sys.exit(probe(other, host_network))
        case []:
            sys.exit(run())
        case _:
            sys.exit(125)
