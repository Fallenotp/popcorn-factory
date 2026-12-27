#!/usr/bin/env python3.11
import argparse
from contextlib import contextmanager, suppress
import fcntl
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import time
from uuid import uuid4

WATCH_SECONDS = 20
TOTAL_SECONDS = 40
STUCK = ("NEEDS A PERSON", "STALLED")
ACTIVE = (*STUCK, "WAITING FOR DOT", "BUILDING")
TERMINAL = ("DONE", "CANCELLED")
STATE_FILE = "card-state.json"


@contextmanager
def directory(name, parent=None, *, create=False):
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, dir_fd=parent)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def read_json(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular file")
        return json.load(stream)


def swap(parent, name, text):
    temporary = f".card-{uuid4().hex}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)


def program(path, args, timeout, env=None):
    return subprocess.run([sys.executable, "-B", str(path), *args],
                          capture_output=True, text=True, errors="replace",
                          timeout=timeout, env=env)


def watch(args):
    try:
        result = program(args.watch, [str(args.home / "state")], WATCH_SECONDS)
    except subprocess.TimeoutExpired:
        return 1, "Popcorn: job_watch timed out.", []
    except OSError:
        return 1, "Popcorn: could not run job_watch.", []
    if result.returncode:
        return 1, f"Popcorn: job_watch failed (exit {result.returncode}).", []
    try:
        report = json.loads(result.stdout)
        line = " ".join(report["line"].splitlines()).strip()
        jobs = report["jobs"]
        for job in jobs:
            name = job["job"]
            if (name in ("", ".", "..") or Path(name).name != name or "\0" in name
                    or job["state"] not in (*ACTIVE, "CANNOT TELL", "DONE", "STOPPED", "NOT STARTED")):
                raise ValueError("invalid job")
        if not line or not isinstance(jobs, list):
            raise ValueError("invalid report")
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return 1, "Popcorn: invalid job_watch output.", []
    if any(job["state"] in STUCK for job in jobs):
        return 1, line, jobs
    for job in jobs:
        if job["state"] == "CANNOT TELL":
            name = " ".join(job["job"].splitlines())
            return 1, f"Popcorn: cannot tell how {name} is doing.", jobs
    return 0, f"WARN {line}" if any(job["state"] in ACTIVE for job in jobs) else "", jobs


def job_metadata(home, name):
    try:
        with directory(home / "state" / name) as job:
            record = read_json(job, "job.json")
        return len(record.get("runs", [])), record.get("published", {}).get("repair", {}).get("base")
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None, None


def remember(entry, job, run, line):
    name, state = job["job"], job["state"]
    if state in ACTIVE:
        entry.setdefault("tracker", "new")
        entry["heartbeat"] = state
    failures = entry.setdefault("failures", {})
    if state in STUCK and run is not None:
        key = f"popcorn-{name}-{run}-{state}"
        if key not in failures:
            detail = f"Popcorn: {name} is {state}"
            if line.startswith((detail + ".", detail + ",")):
                detail = line
            else:
                if job.get("tasks") is not None:
                    detail += f", {job['passed']} of {job['tasks']} parts passed"
                if job.get("quiet_minutes") is not None:
                    detail += f", quiet {job['quiet_minutes']} minutes"
                detail += "."
            blockers = ", ".join(f"{b['cause']}: {b['count']}" for b in job.get("blockers", []))
            failures[key] = dict(run=run, state=state, error=detail + (f" ({blockers})" if blockers else ""))
    for failure in failures.values():
        if state == "DONE" or (state not in (*STUCK, "CANNOT TELL") and
                               run is not None and run > failure["run"]):
            failure["recovered"] = True


def log_steps(call, save, failures, name):
    for key, failure in failures.items():
        if "id" not in failure:
            added = call("log", "add", "--kind", "failure", "--what",
                         f"Popcorn job {name}: {failure['state']}", "--where", "popcorn",
                         "--error", failure["error"], "--job", "popcorn", "--key", key)
            if added.returncode not in (0, 3):
                continue
            failure["id"] = added.stdout.strip()
            save()
        if failure["id"] and failure.get("recovered"):
            if call("log", "state", failure["id"], "closed job went on").returncode == 0:
                failure["id"] = ""
                save()


def tracker_steps(call, save, board, folder, entry, state, replaced):
    phase = entry.get("tracker")
    if phase is None or (phase == "finished" and state not in ACTIVE):
        return
    attempt = entry.get("attempt", 1)
    if phase == "finished":
        attempt += 1
        entry.update(tracker="new", attempt=attempt)
        phase = "new"
        save()
    checkout = folder.with_name(f"{folder.name}-again-{attempt}") if attempt > 1 else folder
    jid = f"popcorn-built-{checkout.name}"
    result = str(checkout / "result.txt")
    check = shlex.join(["/usr/bin/grep", "-qx", "DONE", result])

    def invoke(action, *args):
        return call("jobctl", action, "--job-id", jid, *args, job_id=jid)

    def ctl(expected, action, *args):
        if invoke(action, *args).returncode == 0:
            return True
        shown = invoke("show")
        if shown.returncode == 0:
            if expected is None:
                return True
            with suppress(KeyError, TypeError, ValueError, RecursionError):
                return json.loads(shown.stdout)["job"]["status"] == expected
        return False

    with directory(checkout.name, board, create=True) as job_dir:
        with suppress(FileNotFoundError):
            info = os.stat("result.txt", dir_fd=job_dir, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                return
        if phase not in TERMINAL and (state in (*ACTIVE, "DONE") or phase == "new"):
            heartbeat = "DONE" if state == "DONE" else entry["heartbeat"]
            swap(job_dir, "result.txt", heartbeat + "\n")
        if phase == "new":
            task = " ".join(folder.name.replace("-", " ").replace("_", " ").split())
            if not ctl(None, "new", "--source", "popcorn-bot", "--owner", "popcorn-dot",
                       "--worker", "Dot", "--worker-provider", "openai", "--kind", "code",
                       "--task", f"Popcorn Factory build: {task}", "--watch", f"agent:{result}",
                       "--require-file", result, "--check", check, "--checkout", str(checkout)):
                return
            entry["tracker"] = "working-event"
            save()
        if entry["tracker"] == "working-event":
            if not ctl("WORKING", "event", "--event-id", f"{jid}-working", "--status", "WORKING",
                       "--note", "Dot is building"):
                return
            entry["tracker"] = "watching"
            save()
    if phase not in TERMINAL:
        if state != "DONE" and not (state == "STOPPED" and replaced):
            return
        phase = "DONE" if state == "DONE" else "CANCELLED"
        entry["tracker"] = phase
        save()
    if phase == "DONE":
        finished = ctl("DONE", "check", "--dir", str(checkout), "--cmd", check)
    else:
        finished = ctl("CANCELLED", "event", "--event-id", f"{jid}-replaced", "--status",
                       "CANCELLED", "--note", "replaced by its repair")
    if finished:
        entry["tracker"] = "finished"
        save()
        if state in ACTIVE:
            tracker_steps(call, save, board, folder, entry, state, replaced)


def update(args, home, jobs, line, deadline):
    def call(tool, *argv, job_id=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(tool, 0)
        env = {**os.environ, "JOBCTL_JOB": job_id} if job_id else None
        return program(getattr(args, tool), argv, remaining, env)

    with directory("board", home, create=True) as board:
        ledger = {}
        with suppress(FileNotFoundError):
            ledger = read_json(board, STATE_FILE)

        def save():
            swap(board, STATE_FILE, json.dumps(ledger) + "\n")

        repairs = []
        for job in jobs:
            name, state = job["job"], job["state"]
            run, base = (None, None) if state == "CANNOT TELL" else job_metadata(args.home, name)
            if state == "DONE":
                repairs.append(base)
            if state in ACTIVE or name in ledger:
                remember(ledger.setdefault(name, {}), job, run, line)
        if ledger:
            save()
        for job in jobs:
            name, state = job["job"], job["state"]
            if name in ledger:
                entry = ledger[name]
                with suppress(OSError):
                    log_steps(call, save, entry["failures"], name)
                with suppress(OSError):
                    tracker_steps(call, save, board, args.home / "board" / name,
                                  entry, state, name in repairs)


def main():
    deadline = time.monotonic() + TOTAL_SECONDS
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=lambda value: Path(value).absolute(), required=True)
    for option in ("watch", "jobctl", "log"):
        parser.add_argument("--" + option, required=True)
    args = parser.parse_args()
    home = None
    locked = False
    try:
        with suppress(OSError):
            home = os.open(args.home, os.O_RDONLY | os.O_DIRECTORY)
            fcntl.flock(home, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        code, line, jobs = watch(args)
        if line:
            print(line, file=sys.stderr, flush=True)
        if locked and jobs:
            with suppress(OSError, ValueError, KeyError, TypeError, AttributeError,
                          RecursionError, subprocess.TimeoutExpired):
                update(args, home, jobs, line, deadline)
        return code
    finally:
        if home is not None:
            os.close(home)


if __name__ == "__main__":
    sys.exit(main())
