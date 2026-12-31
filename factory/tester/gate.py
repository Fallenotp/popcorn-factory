#!/usr/bin/env python3
"""Factory gate: a worker's branch counts only if it matches its task on the plan. No AI.

usage: gate.py poll --repo CHECKOUT [--line BRANCH]

For every pushed branch named dot/<task-id> that has not been judged at its current commit:
  REFUSED if the task is not in factory/tasks.json, a task it needs has not passed,
          it touches a file outside the task's "files", or the task's "done" command fails.
  PASSED  otherwise, and only then is the branch merged into the line branch.
The rules are read from the line branch, never from the worker's branch.
Two refusals at distinct commits park a task until its verdict is deleted.
The verdict is written to factory/verdicts/<task-id>.json on the line branch and pushed.
The gate checks the combined result when the passed commits change.
Exit 0 when the poll finished, 1 if a check or publication could not complete.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unicodedata import category

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wall_tools  # noqa: E402

PREFIX = "dot/"
CHECK_SECONDS = 300
LINUX = sys.platform.startswith("linux")
JOBS = Path("/var/lib/popcorn/jobs")
PASSED = JOBS.with_name("passed")
PASS_SECONDS = 7 * 24 * 3600
ASSEMBLY_SECONDS = 20
RELEASE = Path(__file__).resolve().parent.name
WALL = Path("/var/lib/popcorn-wall")
PROJECT_TOOLS = ContextVar("project_tools", default=None)
IDENT = ["-c", "user.name=Popcorn gate", "-c", "user.email=popcorn-gate@localhost"]
SIGNING_KEY = os.environ.get("POPCORN_SIGNING_KEY")
ASSEMBLED = "refs/heads/factory/assembled"
SAMPLE_RETRY_SHA = None
SAMPLE_RETRY_VERDICT_SHA256 = None
LAUNCH_FAULTS = {
    errno.ENOENT: "command not found",
    errno.EACCES: "command is not executable",
    errno.ENOEXEC: "command is not executable",
    125: "wall preflight failed",
}


class JudgmentError(RuntimeError):
    """A judgment error with a fixed reason that is safe to log."""


class SignedCommitError(RuntimeError):
    """A signed verdict could not be created, so the poll cannot publish."""


def git(cwd, *args, check=True):
    expected = os.environ.get("POPCORN_ORIGIN")
    if expected and args[0] in ("fetch", "push"):
        direction = ("--push",) if args[0] == "push" else ()
        urls = git(cwd, "remote", "get-url", *direction, "--all", "origin",
                   check=False)
        if urls.returncode or urls.stdout != expected + "\n":
            raise JudgmentError("Git destination changed during the poll")
    options = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
               "-c", "submodule.recurse=false"] if LINUX else []
    run = subprocess.run(["git", *options, "-C", str(cwd), *args], capture_output=True, text=True)
    if check and run.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {run.stderr.strip()[-300:]}")
    return run


def commit_settings() -> list[str]:
    if not LINUX:
        return IDENT
    if not SIGNING_KEY:
        raise SignedCommitError("Set POPCORN_SIGNING_KEY before signing verdicts")
    return [*IDENT, "-c", "commit.gpgSign=true", "-c", "gpg.format=ssh",
            "-c", f"user.signingKey={SIGNING_KEY}", "-c", "gpg.ssh.program=/usr/bin/ssh-keygen"]


def commit_verdict(tree: Path, message: str) -> None:
    run = git(tree, *commit_settings(), "commit", "-q", "-m", message, check=not LINUX)
    if run.returncode:
        raise SignedCommitError(f"could not create signed verdict: {run.stderr.strip()[-240:]}")


def show(repo, ref, path):
    if LINUX:
        entry = git(repo, "ls-tree", "-z", "--full-tree", ref, "--", path).stdout
        if not entry:
            return None
        mode, kind, oid = entry.split("\t", 1)[0].split()
        if kind != "blob" or mode not in ("100644", "100755"):
            raise RuntimeError("rule or verdict path is not a regular file")
        return git(repo, "cat-file", "blob", oid).stdout
    run = git(repo, "show", f"{ref}:{path}", check=False)
    return run.stdout if run.returncode == 0 else None


def read_verdict(repo, ref, task_id):
    text = show(repo, ref, f"factory/verdicts/{task_id}.json")
    return json.loads(text) if text else {}


def stage_verdict(tree, task_id, verdict):
    out = tree / "factory" / "verdicts" / f"{task_id}.json"
    if any(path.is_symlink() for path in (out, out.parent, out.parent.parent)):
        raise RuntimeError("verdict path is a symlink")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(verdict, indent=1) + "\n")
    git(tree, "add", "-f", str(out.relative_to(tree)))


def worktree_prefix(repo):
    checkout = str(Path(repo).resolve()).encode()
    return "popcorn-gate-" + hashlib.sha256(checkout).hexdigest()[:20] + "-"


def prune_worktrees(repo):
    git(repo, "worktree", "prune")
    for tree in Path(tempfile.gettempdir()).glob(worktree_prefix(repo) + "*"):
        try:
            fd = os.open(tree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except (FileNotFoundError, NotADirectoryError):
            continue
        try:
            if os.fstat(fd).st_uid != os.getuid() or time.time() - os.fstat(fd).st_mtime < 3600:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            git(repo, "worktree", "remove", "--force", str(tree), check=False)
            if tree.exists():
                shutil.rmtree(tree)
        finally:
            os.close(fd)


@contextmanager
def worktree(repo, ref):
    tree = Path(tempfile.mkdtemp(prefix=worktree_prefix(repo)))
    fd = os.open(tree, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        git(repo, "worktree", "add", "-q", "--detach", str(tree), ref)
        yield tree
    finally:
        try:
            git(repo, "worktree", "remove", "--force", str(tree), check=False)
            shutil.rmtree(tree, ignore_errors=True)
        finally:
            os.close(fd)


def allowed(path, files):
    return any(path == f or (f.endswith("/") and path.startswith(f)) for f in files)


def scope_faults(task_id, tasks, changed, passed):
    """Pure plan check: the faults that need no code to be run."""
    task = next((t for t in tasks if t.get("id") == task_id), None)
    if task is None:
        return [f"task '{task_id}' is not on the plan (factory/tasks.json)"]
    faults = [f"needs task '{n}' to pass first" for n in task.get("needs", []) if n not in passed]
    if not changed:
        faults.append("branch changes nothing")
    faults += [f"file not in this task: {p}" for p in changed if not allowed(p, task.get("files", []))]
    return faults


# Inline rule: the named "no-network" profile is gone on this macOS (the wrapper exits 137).
NO_NETWORK = ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]


def network_block_works():
    """The wrapper is killed when the gate itself already runs inside a sandbox; then run without it."""
    try:
        return subprocess.run([*NO_NETWORK, "/usr/bin/true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def wall_failure(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ValueError("report too long")
        report = json.loads(raw.decode("utf-8"))
        code, tail = report["exit"], report["tail"]
        if type(code) is not int or code == 0 or not -255 <= code <= 255:
            raise ValueError("invalid exit number")
        if not isinstance(tail, str) or len(tail) > 600 or any(
            c not in "\n\t" and category(c) in ("Cc", "Cf", "Cs") for c in tail
        ):
            raise ValueError("invalid output tail")
    except FileNotFoundError:
        return "done check failed: output report is missing"
    except OSError:
        return "done check failed: output report could not be read"
    except (ValueError, TypeError, KeyError, RecursionError):
        return "done check failed: output report is invalid"
    return f"done check failed (exit {code}): {tail}"


def wall_result(job_id):
    unit = f"popcorn-wall@{job_id}.service"
    started = subprocess.run(["systemctl", "start", "--wait", "--no-ask-password", unit],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=350)
    if started.returncode < 0:
        raise JudgmentError("wall wait was interrupted")
    try:
        outcome = (WALL / f"{job_id}.result").read_bytes().removesuffix(b"\n")
    except OSError as exc:
        raise JudgmentError("wall outcome is unavailable") from exc
    if outcome == b"success exited 0":
        return "success", None
    if outcome == b"exit-code exited 1":
        return "exit-code", wall_failure(WALL / f"{job_id}.output")
    # The supervisor reserves these exit codes for failures before the check ran.
    if outcome == f"exit-code exited {errno.ENOSPC}".encode():
        return "files-too-big", None
    for status, reason in LAUNCH_FAULTS.items():
        if outcome == f"exit-code exited {status}".encode():
            return "launch-fault", reason
    limit = re.fullmatch(rb"(oom-kill|timeout) (?:exited [0-9]+|(?:killed|dumped) [A-Z0-9+-]+)", outcome)
    if limit:
        return limit[1].decode("ascii"), None
    if re.fullmatch(rb"[a-z][a-z0-9-]* (?:killed|dumped) [A-Z0-9+-]+", outcome):
        return "signal", None
    raise JudgmentError("wall did not report a completed check")


def run_wall(argv, cwd, *, tools=None):
    """Only systemd can attest to a completed check or a resource limit."""
    tools = PROJECT_TOOLS.get() if tools is None else tools
    job_id = uuid.uuid4().hex
    if any((WALL / f"{job_id}.{suffix}").exists() for suffix in ("result", "output")):
        raise JudgmentError("wall instance already has output")
    job = JOBS / job_id
    job.mkdir()
    unit = f"popcorn-wall@{job.name}.service"
    pending = False
    try:
        if tools is not None:
            wall_tools.validate_host(tools)
            (job / "tools").symlink_to(wall_tools.HOST_TOOLS, target_is_directory=True)
            (job / "tools.json").write_text(json.dumps(tools.payload()))
            (job / "tools.json").chmod(0o644)
        source = job / "src"
        shutil.copytree(cwd, source, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for directory, _, files in os.walk(source):
            Path(directory).chmod(0o755)
            for name in files:
                path = Path(directory) / name
                if not path.is_symlink():
                    path.chmod(0o644 | (path.stat().st_mode & 0o111))
        (job / "cmd.json").write_text(json.dumps(argv))
        (job / "cmd.json").chmod(0o644)
        job.chmod(0o755)
        pending = True
        result = wall_result(job_id)
        pending = False
        return result
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise JudgmentError("wall unavailable") from exc
    finally:
        try:
            if pending:
                stopped = subprocess.run(["systemctl", "stop", "--no-ask-password", unit],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                if stopped.returncode:
                    raise JudgmentError("wall could not be stopped")
            shutil.rmtree(job)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise JudgmentError("wall cleanup failed") from exc


@dataclass
class Check:
    fault: str | None = None
    without_network: bool = False
    seconds: float = 0
    limit_hit: bool = False


def run_done(command, cwd):
    """Run the line's check on the merged tree."""
    argv = shlex.split(command)
    if not argv:
        raise ValueError("empty done command")
    start = time.monotonic()
    if LINUX:
        result, fault = run_wall(argv, cwd)
        retryable = ("oom-kill", "timeout", "files-too-big", "signal")
        limited = result in retryable
        stopped = result == "signal"
        if limited:
            result, fault = run_wall(argv, cwd)
        if result == "launch-fault":
            raise JudgmentError(f"done check could not start: {fault}")
        if result not in (*retryable, "success", "exit-code"):
            raise JudgmentError("unrecognized wall result")
        if stopped or result == "signal":
            fault = "the test stopped its own test box"
        elif result == "files-too-big":
            fault = "limit: files too big for the test box"
        elif result in ("oom-kill", "timeout"):
            fault = f"limit: {result} after retry"
        return Check(fault, True, time.monotonic() - start, limited)

    offline = network_block_works()
    if offline:
        argv = [*NO_NETWORK, *argv]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        run = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=CHECK_SECONDS)
    except subprocess.TimeoutExpired:
        return Check(f"done check ran longer than {CHECK_SECONDS} seconds", offline, time.monotonic() - start)
    except OSError as exc:
        return Check(f"done check could not start: {exc}", False)
    fault = None
    if run.returncode:
        fault = f"done check failed (exit {run.returncode}): {(run.stdout + run.stderr).strip()[-600:]}"
    return Check(fault, offline, time.monotonic() - start)


def judge(repo, line_ref, branch, sha):
    """Stage a verdict commit against the exact line used for judgment."""
    task_id = branch[len(PREFIX):]
    tasks = json.loads(show(repo, line_ref, "factory/tasks.json"))["tasks"]
    passed = {t["id"] for t in tasks if read_verdict(repo, line_ref, t["id"]).get("verdict") == "PASSED"}
    old = read_verdict(repo, line_ref, task_id)
    if LINUX:
        changed = git(repo, "diff", "--name-only", "--no-renames", "-z", f"{line_ref}...{sha}").stdout.split("\0")[:-1]
    else:
        changed = git(repo, "diff", "--name-only", f"{line_ref}...{sha}").stdout.split()
    faults = scope_faults(task_id, tasks, changed, passed)
    if LINUX and any(path in ("factory", "factory/tasks.json", "factory/verdicts") or
                     path.startswith("factory/verdicts/") for path in changed):
        faults.append("branch changes the plan or a verdict")
    closed = task_id in passed  # a passed task is finished: a later push never reopens or replaces it
    with worktree(repo, line_ref) as tree:
        check = Check()
        if not faults and not closed:
            if git(tree, *IDENT, "merge", "--no-ff", "--no-commit", sha, check=False).returncode:
                if LINUX and not git(tree, "ls-files", "-u").stdout:
                    raise RuntimeError("could not prepare the merge")
                faults.append("does not merge cleanly into the line; rebase on the line branch")
            else:
                task = next(t for t in tasks if t["id"] == task_id)
                check = run_done(task["done"], tree)
                if check.fault:
                    faults.append(check.fault)
        if faults:
            git(tree, "merge", "--abort", check=False)
            git(tree, "reset", "-q", "--hard", line_ref)
            git(tree, "clean", "-qfd")
        verdict = {"task": task_id, "branch": branch, "commit": sha,
                   "verdict": "REFUSED" if faults else "PASSED", "faults": faults,
                   "check_ran_without_network": check.without_network,
                   "judged_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if closed:
            verdict = {**old, "refused_after_pass": [*old.get("refused_after_pass", []), sha]}
        elif faults and old.get("verdict") == "REFUSED" and old["commit"] != sha:
            verdict.update(verdict="PARKED", refused_commits=[old["commit"], sha],
                           reason="refused at two different commits")
        stage_verdict(tree, task_id, verdict)
        word = "REFUSED (task already passed)" if closed else verdict["verdict"]
        commit_verdict(tree, f"gate: {word} {task_id} at {sha[:9]}")
        observation = {**verdict, "commit": sha,
                       "verdict": "REFUSED" if closed else verdict["verdict"],
                       "seconds_testing": round(check.seconds, 3), "limit_hit": check.limit_hit}
        return git(tree, "rev-parse", "HEAD").stdout.strip(), observation


def task_paths(repo, base, sha, inputs):
    """Find the worker's changes relative to the line and any inherited task tips."""
    fork = git(repo, "merge-base", base, sha).stdout.strip()
    if fork == sha:
        # judge() lands the worker as the second parent of the verdict commit.
        landings = git(repo, "rev-list", "--first-parent", "--ancestry-path", "--reverse",
                       f"{sha}..{base}").stdout.splitlines()
        before = git(repo, "rev-parse", f"{landings[0]}^" if landings else f"{sha}^").stdout.strip()
        if before == sha:
            before = git(repo, "rev-parse", f"{sha}^").stdout.strip()
        fork = git(repo, "merge-base", before, sha).stdout.strip()

    inherited = [tip for tip in set(inputs.values()) if tip != sha
                 and git(repo, "merge-base", "--is-ancestor", tip, sha, check=False).returncode == 0]
    baseline = git(repo, "merge-base", "--independent", fork, *inherited).stdout.splitlines()
    if len(baseline) == 1:
        return set(git(repo, "diff", "--name-only", "--no-renames", "-z",
                       baseline[0], sha).stdout.split("\0")[:-1])
    # With several independent bases, inspect only commits outside their histories.
    changed = git(repo, "log", "--format=", "--name-only", "--diff-merges=combined",
                  "--no-renames", "-z", sha, "--not", *baseline).stdout
    return set(changed.split("\0")[:-1])


def assembly_snapshot(tree, snapshot, task, tasks):
    pending = [task["id"]]
    seen = set()
    paths = set()
    while pending:
        task_id = pending.pop()
        if task_id in seen or task_id not in tasks:
            continue
        seen.add(task_id)
        current = tasks[task_id]
        pending.extend(current.get("needs", []))
        names = set(current.get("files", []))
        for field in ("spec", "done"):
            value = current.get(field, "")
            if isinstance(value, str):
                names.update(re.findall(r"[^\s'\"=,:;()\[\]{}<>|&]+", value))
                if field == "done":
                    names.update(shlex.split(value))
                else:
                    names.add(value)
        for name in names:
            path = Path(name)
            parts = path.parts
            if not parts or path.is_absolute() or ".." in parts or ".git" in parts:
                continue
            if parts[:2] == ("factory", "builds") and len(parts) >= 3:
                path = Path(*parts[:3])
            try:
                if not any((tree / parent).is_symlink() for parent in reversed(path.parents)):
                    (tree / path).lstat()
                    paths.add(path)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                if exc.errno != errno.ENAMETOOLONG:
                    raise

    for path in sorted(paths):
        source, target = tree / path, snapshot / path
        if target.exists() or target.is_symlink():
            continue
        if source.is_symlink() or source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
        elif path.parts[:2] == ("factory", "builds") and len(path.parts) == 3 and source.is_dir():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def tree_hash(tree):
    digest = hashlib.sha256()
    directories = [tree]
    while directories:
        for path in sorted(directories.pop().iterdir()):
            if path.name == ".git":
                continue
            mode = path.lstat().st_mode
            content = None
            if stat.S_ISLNK(mode):
                content = os.readlink(path)
            elif stat.S_ISREG(mode):
                file_hash = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(65536), b""):
                        file_hash.update(chunk)
                content = file_hash.hexdigest()
            elif stat.S_ISDIR(mode):
                directories.append(path)
            else:
                raise JudgmentError("assembly contains an unsupported file type")
            digest.update((json.dumps([path.relative_to(tree).as_posix(), mode, content]) + "\n").encode())
    return digest.hexdigest()


def pass_marker(tree_digest, command):
    inputs = [tree_digest, command, RELEASE]
    if (tools := PROJECT_TOOLS.get()) is not None:
        inputs.append(tools.payload())
    key = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
    return PASSED / key


def recent_pass(path, cutoff):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == 0 and info.st_mtime >= cutoff


def check_assembly_linux(repo, base, tree, tasks, inputs, resume):
    PASSED.mkdir(mode=0o700, exist_ok=True)
    cutoff = time.time() - PASS_SECONDS
    for marker in PASSED.iterdir():
        if re.fullmatch(r"[a-f0-9]{64}", marker.name) and not recent_pass(marker, cutoff):
            marker.unlink(missing_ok=True)

    by_id = {task["id"]: task for task in tasks}
    failures = {}
    # The tester carries the unfinished attempt across turns. Only clean passes
    # go into the reusable cache. Other outcomes belong to this exact assembly.
    if resume.get("base") != base:
        resume = {}
    exceptions = {}
    full_digest = None
    elapsed = 0.0
    checked = 0
    for task in tasks:
        task_id = task["id"]
        if task_id not in inputs:
            continue
        if elapsed >= ASSEMBLY_SECONDS:
            return {"progress": f"whole build: {checked} of {len(inputs)} checked",
                    "resume": {"base": base, "seconds": resume.get("seconds", 0) + elapsed,
                               "exceptions": exceptions}}
        command = task["done"]
        with tempfile.TemporaryDirectory(prefix=worktree_prefix(repo)) as temporary:
            snapshot = Path(temporary)
            assembly_snapshot(tree, snapshot, task, by_id)
            marker = pass_marker(tree_hash(snapshot), command)
            if not recent_pass(marker, cutoff):
                if full_digest is None:
                    full_digest = tree_hash(tree)
                full_marker = pass_marker(full_digest, command)
                prior = resume.get("exceptions", {}).get(task_id)
                if prior is not None and prior[0] == full_marker.name:
                    exceptions[task_id] = prior
                elif not recent_pass(full_marker, cutoff):
                    check = run_done(command, snapshot)
                    elapsed += check.seconds
                    if check.fault:
                        marker = full_marker
                        check = run_done(command, tree)
                        elapsed += check.seconds
                    if check.fault or check.limit_hit:
                        exceptions[task_id] = [full_marker.name, check.fault]
                    else:
                        marker.touch()
        if task_id in exceptions and (fault := exceptions[task_id][1]):
            failures[task_id] = fault
        checked += 1
    return {"failures": failures, "seconds_testing": round(resume.get("seconds", 0) + elapsed, 3)}


def assemble(repo, base, tasks, inputs, resume=None):
    """Merge and check the judged commits, returning the assembly verdict fields."""
    with worktree(repo, base) as tree:
        for task_id, sha in inputs.items():
            merge = git(tree, *commit_settings(), "merge", "-q", "--no-ff", "--no-edit",
                        sha, check=False)
            if merge.returncode:
                files = git(tree, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0")[:-1]
                if not files:
                    raise RuntimeError(f"could not merge {task_id}: {merge.stderr.strip()[-300:]}")
                clashed = []
                for candidate, tip in inputs.items():
                    if any(git(tree, "merge-base", "--is-ancestor", tip, side,
                               check=False).returncode == 0 for side in ("HEAD", sha)):
                        if task_paths(repo, base, tip, inputs).intersection(files):
                            clashed.append(candidate)
                return {"status": "REFUSED", "clash": {"tasks": clashed, "files": files}}

        commit = git(tree, "rev-parse", "HEAD").stdout.strip()
        timing = {}
        if LINUX:
            outcome = check_assembly_linux(repo, base, tree, tasks, inputs, resume or {})
            if "progress" in outcome:
                return outcome
            failures = outcome["failures"]
            timing["seconds_testing"] = outcome["seconds_testing"]
        else:
            failures = {}
            for task in tasks:
                if task["id"] in inputs:
                    check = run_done(task["done"], tree)
                    if check.fault:
                        failures[task["id"]] = check.fault
        if failures:
            return {"status": "REFUSED", "failures": failures, **timing}
        return {"status": "PASSED", "commit": commit, "tasks": list(inputs), **timing}


def poll_assembly(repo, base, summary=None, resume=None, *, line_only_assembly=False):
    tasks = json.loads(show(repo, base, "factory/tasks.json"))["tasks"]
    verdicts = {task["id"]: read_verdict(repo, base, task["id"]) for task in tasks}
    inputs = {task_id: v["commit"] for task_id, v in verdicts.items() if v.get("verdict") == "PASSED"}
    parked = {task_id for task_id, v in verdicts.items() if v.get("verdict") == "PARKED"}
    dependencies = {task["id"]: task.get("needs", []) for task in tasks}
    blocked = {}
    for task_id, needs in dependencies.items():
        seen = {task_id}
        pending = list(needs)
        blockers = set()
        while pending:
            need = pending.pop()
            if need in seen:
                continue
            seen.add(need)
            if need in parked:
                blockers.add(need)
            pending.extend(dependencies.get(need, []))
        if blockers:
            blocked[task_id] = sorted(blockers)

    if not inputs and not blocked:
        return base, None, False

    old = read_verdict(repo, base, "_assembly")
    updated = inputs != old.get("inputs")
    if inputs:
        verdict = assemble(repo, base, tasks, inputs, resume) if updated else old
    else:
        verdict = {"status": "WAITING", "tasks": []}
    if "progress" in verdict:
        if summary is not None:
            summary.update(assembly_pending=True, assembly_progress=verdict["progress"],
                           assembly_resume=verdict["resume"])
        return base, None, False
    if line_only_assembly and updated and verdict["status"] == "PASSED" and verdict.get("commit") != base:
        raise JudgmentError("passed assembly does not match the landed line")
    if updated or blocked != old.get("blocked"):
        if LINUX and summary is not None:
            summary["assembly"] = {"verdict": verdict["status"], "commit": verdict.get("commit"),
                                   "seconds_testing": verdict.pop("seconds_testing", 0)}
        verdict = {**verdict, "inputs": inputs, "blocked": blocked}
        with worktree(repo, base) as tree:
            stage_verdict(tree, "_assembly", verdict)
            commit_verdict(tree, f"gate: assembly {verdict['status']}")
            base = git(tree, "rev-parse", "HEAD").stdout.strip()
    return base, verdict.get("commit") if verdict["status"] == "PASSED" else None, updated


def safe_task_id(name):
    return bool(name) and all(c.isalnum() or c in "-_" for c in name)


def publish(repo, line, head, assembled=None, *, line_only_assembly=False):
    refs = [f"{head}:refs/heads/{line}"]
    if assembled and not line_only_assembly:
        refs.append(f"+{assembled}:{ASSEMBLED}")
    options = ("--no-follow-tags", "--no-recurse-submodules") if line_only_assembly else ()
    run = git(repo, "push", "--porcelain", "--atomic", *options, "origin", *refs)
    if not any(row.startswith((" \t", "*\t")) and row.split("\t")[1].endswith(f":refs/heads/{line}")
               for row in run.stdout.splitlines()):
        raise RuntimeError("git push did not advance the line")


def retry_sample_launch_failure(repo, base, branch, sha):
    tools = PROJECT_TOOLS.get()
    if (branch != "dot/sample-foundation" or sha != SAMPLE_RETRY_SHA or tools is None
            or tools.seed_sha256 is None or Path(repo) != wall_tools.SAMPLE_CHECKOUT
            or os.environ.get("POPCORN_ORIGIN") != wall_tools.SAMPLE_ORIGIN):
        return False
    # Authorize only the exact historical verdict from the trusted factory line.
    raw = show(repo, base, "factory/verdicts/sample-foundation.json")
    return raw is not None and hashlib.sha256(raw.encode()).hexdigest() == SAMPLE_RETRY_VERDICT_SHA256


def poll(repo, line, maximum=None, summary=None, resume=None, *, line_only_assembly=False):
    if line_only_assembly and (not LINUX or line != "factory/popcorn-line"):
        raise JudgmentError("line-only assembly requires the remote Popcorn line")
    prune_worktrees(repo)
    if LINUX:
        git(repo, "fetch", "-q", "--prune", "origin",
            f"+refs/heads/{line}:refs/remotes/origin/{line}",
            "+refs/heads/dot/*:refs/remotes/origin/dot/*")
    else:
        git(repo, "fetch", "-q", "--prune", "origin")
    base = git(repo, "rev-parse", f"refs/remotes/origin/{line}").stdout.strip()
    start = base
    rows = git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", f"refs/remotes/origin/{PREFIX}").stdout
    results = []
    raised = []
    tips = {}
    waiting = 0
    for row in sorted(rows.splitlines()):
        ref, sha = row.split()
        branch = ref[len("origin/"):]
        tips[f"refs/heads/{branch}"] = sha
        task_id = branch[len(PREFIX):]
        if not safe_task_id(task_id) or task_id == "_assembly":
            continue
        seen = read_verdict(repo, base, task_id)
        if seen.get("verdict") == "PARKED" or sha in seen.get("refused_after_pass", []):
            continue
        if sha == seen.get("commit") and not (line_only_assembly and seen.get("verdict") == "REFUSED"
                                              and retry_sample_launch_failure(repo, base, branch, sha)):
            continue
        if maximum is not None and len(results) >= maximum:
            waiting += 1
            continue
        try:
            base, verdict = judge(repo, base, branch, sha)
        except SignedCommitError:
            raise
        except Exception as exc:
            if not LINUX:
                raise
            reason = str(exc) if isinstance(exc, JudgmentError) else f"judgment failed ({type(exc).__name__})"
            raised.append({"task": task_id, "reason": reason})
            waiting += 1
            continue
        results.append(verdict)
        if not LINUX:
            publish(repo, line, base)
            git(repo, "fetch", "-q", "origin")
            base = git(repo, "rev-parse", f"refs/remotes/origin/{line}").stdout.strip()
            start = base
    if LINUX and (results or waiting):
        if summary is not None:
            summary["assembly_pending"] = True
            if resume and not results:
                summary["assembly_resume"] = resume
        head, assembled, assembly_updated = base, None, False
    else:
        head, assembled, assembly_updated = poll_assembly(
            repo, base, summary, resume, line_only_assembly=line_only_assembly)
    if head != start:
        publish(repo, line, head, assembled if assembly_updated else None,
                line_only_assembly=line_only_assembly)
    if assembled and not line_only_assembly:
        local = git(repo, "rev-parse", "--verify", ASSEMBLED, check=False).stdout.strip()
        if local != assembled:
            git(repo, "update-ref", ASSEMBLED, assembled)
    if summary is not None:
        summary.update(tips={**tips, f"refs/heads/{line}": head}, waiting_parts=waiting, raised=raised)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=["poll"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--line", default="factory/popcorn-line")
    parser.add_argument("--max", type=int)
    if LINUX:
        parser.add_argument("--resume-assembly", action="store_true")
        parser.add_argument("--line-only-assembly", action="store_true")
        parser.add_argument("--test-tools")
    args = parser.parse_args(argv)
    if args.max is not None and args.max < 1:
        parser.error("--max must be positive")
    summary = {}
    try:
        resume = json.load(sys.stdin) if LINUX and args.resume_assembly else None
        tools = None
        if LINUX and args.test_tools is not None:
            if (Path(args.repo) != wall_tools.SAMPLE_CHECKOUT
                    or args.line != wall_tools.SAMPLE_LINE or not args.line_only_assembly
                    or os.environ.get("POPCORN_ORIGIN") != wall_tools.SAMPLE_ORIGIN):
                raise ValueError("Project test tools require the registered Sample checkout")
            tools = wall_tools.Tools.from_row(json.loads(args.test_tools))
            wall_tools.validate_host(tools)
        context = PROJECT_TOOLS.set(tools)
        try:
            results = poll(args.repo, args.line, args.max, summary, resume,
                           line_only_assembly=LINUX and args.line_only_assembly)
        finally:
            PROJECT_TOOLS.reset(context)
    except (RuntimeError, ValueError, KeyError, OSError, TypeError) as exc:
        print(json.dumps({"status": "failed-closed", "reason": str(exc)[:300]}))
        return 1
    fields = ("task", "verdict", "faults")
    if LINUX:
        fields += ("commit", "seconds_testing", "limit_hit")
    print(json.dumps({"status": "checked", "judged": [{k: r[k] for k in fields} for r in results],
                      **(summary if LINUX else {})}))
    return int(LINUX and bool(summary["raised"]) and not results)


if __name__ == "__main__":
    sys.exit(main())
