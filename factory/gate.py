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
Exit 0 when the poll ran, 1 when it could not (nothing is merged in that case).
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "dot/"
CHECK_SECONDS = 300
IDENT = ["-c", "user.name=Popcorn gate", "-c", "user.email=popcorn-gate@localhost"]
ASSEMBLED = "refs/heads/factory/assembled"


def git(cwd, *args, check=True):
    run = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and run.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {run.stderr.strip()[-300:]}")
    return run


def show(repo, ref, path):
    run = git(repo, "show", f"{ref}:{path}", check=False)
    return run.stdout if run.returncode == 0 else None


def read_verdict(repo, ref, task_id):
    text = show(repo, ref, f"factory/verdicts/{task_id}.json")
    return json.loads(text) if text else {}


def stage_verdict(tree, task_id, verdict):
    out = tree / "factory" / "verdicts" / f"{task_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(verdict, indent=1) + "\n")
    git(tree, "add", "-f", str(out.relative_to(tree)))


@contextmanager
def worktree(repo, ref):
    tree = Path(tempfile.mkdtemp(prefix="popcorn-gate-"))
    try:
        git(repo, "worktree", "add", "-q", "--detach", str(tree), ref)
        yield tree
    finally:
        git(repo, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)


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


def walled(argv, cwd):
    """The command shut in. On Linux it sees the system's programs and its own folder: no home, no keys, no
    sockets, no network, no other process. On a Mac only the network is closed."""
    if sys.platform != "linux":
        return [*NO_NETWORK, *argv]
    words = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--ro-bind", "/usr", "/usr"]
    for name in ("bin", "lib", "lib64"):
        words += ["--symlink", f"usr/{name}", f"/{name}"]
    for name in ("/etc/alternatives", "/etc/ld.so.cache"):
        words += ["--ro-bind-try", name, name]
    return [*words, "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--bind", str(cwd), str(cwd),
            "--chdir", str(cwd), "--", *argv]


def network_block_works():
    """The wrapper is killed when the gate itself already runs inside a sandbox; then run without it."""
    try:
        with tempfile.TemporaryDirectory() as empty:
            return subprocess.run(walled(["/usr/bin/true"], Path(empty).resolve()), capture_output=True,
                                  timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_done(command, cwd, must_wall=False):
    """Run the plan's done command (trusted: it comes from the line branch) on the merged result."""
    argv = shlex.split(command)
    # shortcut: without must_wall it runs open where no wall works. The door always asks for the wall on Linux.
    if must_wall or network_block_works():
        argv = walled(argv, Path(cwd).resolve())
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        run = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=CHECK_SECONDS)
    except subprocess.TimeoutExpired:
        return f"done check ran longer than {CHECK_SECONDS} seconds"
    except OSError as exc:
        return f"done check could not start: {exc}"
    if run.returncode and run.stderr.startswith("bwrap: "):
        return f"done check could not start: {run.stderr.strip()[-300:]}"
    if run.returncode:
        return f"done check failed (exit {run.returncode}): {(run.stdout + run.stderr).strip()[-600:]}"
    return None


def judge(repo, line, branch, sha):
    """Judge one worker branch in a throwaway worktree and push the verdict to the line."""
    line_ref = f"origin/{line}"
    task_id = branch[len(PREFIX):]
    tasks = json.loads(show(repo, line_ref, "factory/tasks.json"))["tasks"]
    passed = {t["id"] for t in tasks if read_verdict(repo, line_ref, t["id"]).get("verdict") == "PASSED"}
    old = read_verdict(repo, line_ref, task_id)
    changed = git(repo, "diff", "--name-only", f"{line_ref}...{sha}").stdout.split()
    faults = scope_faults(task_id, tasks, changed, passed)
    closed = task_id in passed  # a passed task is finished: a later push never reopens or replaces it
    with worktree(repo, line_ref) as tree:
        merged = False
        if not faults and not closed:
            if git(tree, *IDENT, "merge", "--no-ff", "--no-commit", sha, check=False).returncode:
                faults.append("does not merge cleanly into the line; rebase on the line branch")
            else:
                merged = True
                task = next(t for t in tasks if t["id"] == task_id)
                fault = run_done(task["done"], tree)
                if fault:
                    faults.append(fault)
        if faults and (merged or (tree / ".git").exists()):
            git(tree, "merge", "--abort", check=False)
            git(tree, "reset", "-q", "--hard", line_ref)
            git(tree, "clean", "-qfd")
        verdict = {"task": task_id, "branch": branch, "commit": sha,
                   "verdict": "REFUSED" if faults else "PASSED", "faults": faults,
                   "check_ran_without_network": merged and network_block_works(),
                   "judged_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if closed:
            verdict = {**old, "refused_after_pass": [*old.get("refused_after_pass", []), sha]}
        elif faults and old.get("verdict") == "REFUSED" and old["commit"] != sha:
            verdict.update(verdict="PARKED", refused_commits=[old["commit"], sha],
                           reason="refused at two different commits")
        stage_verdict(tree, task_id, verdict)
        word = "REFUSED (task already passed)" if closed else verdict["verdict"]
        git(tree, *IDENT, "commit", "-q", "-m", f"gate: {word} {task_id} at {sha[:9]}")
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{line}")
        return verdict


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


def assemble(repo, base, tasks, inputs):
    """Merge and check the judged commits, returning the assembly verdict fields."""
    with worktree(repo, base) as tree:
        for task_id, sha in inputs.items():
            merge = git(tree, *IDENT, "merge", "-q", "--no-ff", "--no-edit", sha, check=False)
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
        failures = {}
        for task in tasks:
            if task["id"] in inputs:
                fault = run_done(task["done"], tree)
                if fault:
                    failures[task["id"]] = fault
        if failures:
            return {"status": "REFUSED", "failures": failures}
        return {"status": "PASSED", "commit": commit, "tasks": list(inputs)}


def poll_assembly(repo, line):
    base = git(repo, "rev-parse", f"origin/{line}").stdout.strip()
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
        return

    old = read_verdict(repo, base, "_assembly")
    updated = inputs != old.get("inputs")
    if inputs:
        verdict = assemble(repo, base, tasks, inputs) if updated else old
    else:
        verdict = {"status": "WAITING", "tasks": []}
    if updated or blocked != old.get("blocked"):
        verdict = {**verdict, "inputs": inputs, "blocked": blocked}
        with worktree(repo, base) as tree:
            stage_verdict(tree, "_assembly", verdict)
            git(tree, *IDENT, "commit", "-q", "-m", f"gate: assembly {verdict['status']}")
            refs = [f"HEAD:refs/heads/{line}"]
            if updated and verdict["status"] == "PASSED":
                refs.append(f"+{verdict['commit']}:{ASSEMBLED}")
            git(tree, "push", "-q", "--atomic", "origin", *refs)
    if verdict["status"] == "PASSED":
        local = git(repo, "rev-parse", "--verify", ASSEMBLED, check=False).stdout.strip()
        if local != verdict["commit"]:
            git(repo, "update-ref", ASSEMBLED, verdict["commit"])


def safe_task_id(name):
    return bool(name) and all(c.isalnum() or c in "-_" for c in name)


def poll(repo, line):
    git(repo, "fetch", "-q", "--prune", "origin")
    rows = git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", f"refs/remotes/origin/{PREFIX}").stdout
    results = []
    for row in sorted(rows.splitlines()):
        ref, sha = row.split()
        branch = ref[len("origin/"):]
        task_id = branch[len(PREFIX):]
        if not safe_task_id(task_id) or task_id == "_assembly":
            continue
        seen = read_verdict(repo, f"origin/{line}", task_id)
        if seen.get("verdict") == "PARKED" or sha == seen.get("commit") or sha in seen.get("refused_after_pass", []):
            continue
        results.append(judge(repo, line, branch, sha))
        git(repo, "fetch", "-q", "origin")
    poll_assembly(repo, line)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=["poll"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--line", default="factory/popcorn-line")
    args = parser.parse_args(argv)
    try:
        results = poll(args.repo, args.line)
    except (RuntimeError, ValueError, KeyError, OSError) as exc:
        print(json.dumps({"status": "failed-closed", "reason": str(exc)[:300]}))
        return 1
    print(json.dumps({"status": "checked", "judged": [{k: r[k] for k in ("task", "verdict", "faults")} for r in results]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
