#!/usr/bin/env python3
"""Run a Popcorn job through its existing line, gate and Slack tools."""

import argparse
import ctypes
import errno
import fcntl
import graphlib
import hashlib
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

sys.dont_write_bytecode = True
KEYS = set("clone remote line gate_checkout gate keeper line_guard slack settings approved grokctl jobctl python".split())
VERBS = "check publish ask answer go result review resume status stop video wait".split()
JOB = re.compile(r"[a-z]+(?:-[a-z]+){1,5}")
REPAIR = re.compile(r"(.+)-fix(?:-[a-z]+)?")
TASK = re.compile(r"[a-z0-9-]+")
SHA = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
MARKER = "Popcorn factory line"
SLACK_SIGN_IN = 7
SIGN_IN_NOTICE = "Slack needs you to sign in again."
WORKERS = ("keeper", "person", "line_guard")
MAX_FILE = 1_048_576
GO_MESSAGE_LIMIT = 850
STOP_GRACE = 20
WAKE_ATTEMPTS = 15
WAKE_INTERVAL = 60
BUDGET_TIMEOUT = 10
SEALED = Path(__file__).resolve().with_name("sealed_cargo_rule.py")  # present only for a sealed-Cargo project
PROGRESS_COUNTS = ("passed", "tasks", "refused")
TEST_PLAN = "TEST-PLAN.txt"
LIMITS = Path(__file__).resolve().parent / "limits"
PROC = Path("/proc")
PRIVATE = re.compile(
    r"(?:/(?:Users|home|Volumes|private/var/root|var/root)/|(?<!\w)~/|"
    r"\$(?:HOME|\{HOME\})/|"
    r"[\w.%+\-]+@[\w.\-]+\.[a-z]{2,}|BEGIN [A-Z0-9 ]*PRIVATE KEY|"
    r"\b[\w-]+(?:\.[\w-]+)*\.ts\.net\b|"
    r"\b(?:gh[pousr]_[\w-]{16,}|github_pat_[\w-]{16,}|xox[a-z]-[\w-]{10,}|"
    r"(?:sk[-_]|xai-|npm_|xapp-)[\w-]{16,}|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{30,}|"
    r"eyJ[\w-]+\.[\w-]+\.[\w-]+|hf_[\w-]{16,}|glpat-[\w-]{16,}))", re.I,
)


class Refused(Exception):
    pass


class BudgetReadError(RuntimeError):
    pass


def refuse_slack_punctuation(message: str) -> None:
    for punctuation, name in (
        ("'", "straight apostrophe"),
        ('"', "straight double quote"),
        ("--", "two consecutive hyphens"),
        ("...", "three consecutive dots"),
    ):
        if punctuation in message:
            raise Refused(f"message contains {name}")


def plain(value):
    return " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def unique_json_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return values


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        scratch = Path(file.name)
        try:
            file.write(value)
            file.flush()
            os.fsync(file.fileno())
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)


def save(path, value):
    atomic(path, (json.dumps(value) + "\n").encode())


def run(args, *, cwd=None, check=True, timeout=120, merge_output=False, pass_fds=(), env=None):
    result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT if merge_output else subprocess.PIPE,
                            text=True, errors="replace", timeout=timeout, pass_fds=pass_fds, env=env)
    if check and result.returncode:
        detail = (result.stdout + (result.stderr or "")).strip()
        if "Traceback (most recent call last):" in detail:
            detail = detail.splitlines()[-1]
        raise RuntimeError(f"{Path(args[0]).name} exit {result.returncode}: {detail}")
    return result


def git(repo, *args, check=True, timeout=120, env=None):
    return run(["git", "-C", str(repo), "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args],
               check=check, timeout=timeout, env=env)


def publish_identity(repo):
    keys = ("user.name", "user.email")
    values = [git(repo, "config", "--get", key, check=False).stdout.rstrip("\n") for key in keys]
    missing = [key for key, value in zip(keys, values) if not value.strip()]
    if missing:
        raise Refused(f"Git identity missing {', '.join(missing)} in clone {repo}")
    return values


def load_tool(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def configuration(home):
    try:
        cfg = json.loads((home / "popcorn.json").read_text(), object_pairs_hook=unique_json_object)
    except (ValueError, OSError) as error:
        raise Refused(f"cannot read popcorn.json: {type(error).__name__}") from None
    optional = {"wake", "video", "budget", "gate_after", "signers", "project", "remote_only",
                "line_only_assembly"}
    if not isinstance(cfg, dict) or cfg.keys() - optional != KEYS:
        raise Refused("popcorn.json has missing or unknown keys")
    for key, value in cfg.items():
        if key == "remote_only":
            if type(value) is not bool:
                raise Refused("popcorn.json remote_only must be a boolean")
            if value and "gate_after" in cfg:
                raise Refused("popcorn.json remote_only cannot be used with gate_after")
            continue
        if key == "line_only_assembly":
            if type(value) is not bool:
                raise Refused("popcorn.json line_only_assembly must be a boolean")
            if value and (cfg.get("remote_only") is not True or not cfg.get("signers") or
                          cfg["line"] != "factory/popcorn-line"):
                raise Refused("line_only_assembly needs the remote Popcorn line and signers")
            continue
        if key == "project":
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{0,59}", value):
                raise Refused("invalid popcorn.json entry: project")
            continue
        if key == "gate_after":
            if type(value) is not int or value < 0:
                raise Refused("popcorn.json gate_after must be a whole number of seconds (0 or more)")
            continue
        if key == "budget":
            continue  # job_budget.py validates the budget.
        if key == "wake":
            if (not isinstance(value, list) or not value
                    or any(not isinstance(word, str) or not word or not word.isprintable()
                           for word in value)):
                raise Refused("popcorn.json wake must be a nonempty list of command words")
            continue
        if not isinstance(value, str) or not value or not value.isprintable():
            raise Refused(f"invalid popcorn.json entry: {key}")
        if key not in ("line", "remote") and not Path(value).is_absolute():
            raise Refused(f"popcorn.json {key} must be absolute")
        if key == "signers":
            with suppress(OSError):
                if Path(value).is_file():
                    continue
            raise Refused("popcorn.json signers must be an existing regular file")
    if "project" in cfg:
        for key in ("project", "line"):
            try:
                refuse_slack_punctuation(cfg[key])
            except Refused as error:
                raise Refused(f"popcorn.json {key}: {error}") from None
    if cfg["line"] in ("main", "master", "factory/assembled") or git(
            ".", "check-ref-format", f"refs/heads/{cfg['line']}", check=False).returncode:
        raise Refused("invalid or protected line")
    remote = cfg["remote"]
    if not Path(remote).is_absolute() and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", remote):
        raise Refused("popcorn.json remote must be an absolute path or a Git remote name")
    return cfg


def plan_snapshot(root):
    files, faults = {}, []
    if root.parent.is_symlink() or root.is_symlink() or not root.is_dir():
        return files, ["plan directory is missing or a symlink"]
    for folder, dirs, names in os.walk(root, followlinks=False):
        for name in sorted(dirs + names):
            path = Path(folder, name)
            relative = path.relative_to(root).as_posix()
            label = plain(PRIVATE.sub("[private]", relative))
            if PRIVATE.search(relative) or not relative.isprintable():
                faults.append(f"{label}:1: private or non-printing file name")
            if name.casefold() == ".git":
                faults.append(f"{label}: Git metadata is not a plan file")
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                faults.append(f"{label}: symlink")
            elif stat.S_ISDIR(info.st_mode):
                continue
            elif not stat.S_ISREG(info.st_mode):
                faults.append(f"{label}: not a regular file")
            elif info.st_size > MAX_FILE:
                faults.append(f"{label}: over 1 MB")
            else:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                    info = os.fstat(file.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        faults.append(f"{label}: not a regular file")
                        continue
                    data = file.read(MAX_FILE + 1)
                if len(data) > MAX_FILE:
                    faults.append(f"{label}: over 1 MB")
                    continue
                files[relative] = (data, bool(info.st_mode & stat.S_IXUSR))
                for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                    if PRIVATE.search(line):
                        faults.append(f"{label}:{n}: private text")
    return files, faults


def valid_done(command):
    if not isinstance(command, str) or "\0" in command:
        return False
    try:
        args = shlex.split(command)
    except ValueError:
        return False
    return bool(args and args[0])


def video_recipe(contents):
    try:
        recipe = json.loads(contents, object_pairs_hook=unique_json_object)
    except ValueError:
        raise Refused("video.json: invalid JSON") from None
    if not isinstance(recipe, dict) or recipe.keys() != {"page", "clicks"}:
        raise Refused("video.json: expected exactly page and clicks")
    page = recipe["page"]
    path = PurePosixPath(page) if isinstance(page, str) else PurePosixPath()
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or path.as_posix() != page or "\\" in page or not page.isprintable()):
        raise Refused("video.json: page must be a plain relative folder path")
    clicks = recipe["clicks"]
    if not isinstance(clicks, list) or not clicks or any(
            not isinstance(click, dict) or click.keys() != {"name", "target", "visible"}
            or any(not isinstance(value, str) for value in click.values()) for click in clicks):
        raise Refused("video.json: clicks must list objects with text name, target and visible")
    return recipe


def film(program, tree, site, clicks, job, staged):
    # Keep generated inputs outside the page and away from any tracked file.
    with tempfile.TemporaryDirectory(prefix="popcorn-clicks-") as location:
        clicks_path = Path(location) / "CLICKS.json"
        save(clicks_path, clicks)
        try:
            result = run([program, str(site), str(clicks_path), job], cwd=tree,
                         check=False, timeout=180, merge_output=True)
        except subprocess.TimeoutExpired as error:
            output = (error.output or error.stderr or b"").decode(errors="replace")
            raise Refused(output.strip().splitlines()[-1] if output.strip()
                          else "video program timed out") from None
        lines = result.stdout.strip().splitlines()
        try:
            if result.returncode:
                raise Refused(f"video program exited {result.returncode}")
            for line in reversed(lines):
                try:
                    receipt = json.loads(line)
                except ValueError:
                    continue
                if isinstance(receipt, dict) and isinstance(receipt.get("video"), str) and receipt["video"]:
                    source = tree / receipt["video"]
                    break
            else:
                raise Refused("video program printed no video path")
            if not source.is_file() or not source.stat().st_size:
                raise Refused("video program saved no file")
            with source.open("rb") as file:
                shutil.copyfileobj(file, staged)
            size = staged.tell()
            if not size:
                raise Refused("video program saved an empty file")
            return size
        except (OSError, ValueError, Refused) as error:
            raise Refused(lines[-1] if lines else str(error)) from None


def row_faults(rows, existing, used, build, gate, repair_build=None, repair_owners=(),
               unfinished=()):
    faults, graph, owners = [], {r["id"]: r.get("needs", []) for r in existing}, {}
    known = set(graph)
    for index, row in enumerate(rows, 1):
        ident = row.get("id")
        label = f"tasks.json row {index}"
        if not isinstance(ident, str) or not TASK.fullmatch(ident):
            faults.append(f"{label}: invalid id")
            ident = None
        else:
            if ident in known:
                faults.append(f"{label}: duplicate id")
            if ident in used:
                faults.append(f"{label}: id used before")
            known.add(ident)
        needs = row.get("needs", [])
        if not isinstance(needs, list) or any(not isinstance(n, str) for n in needs):
            faults.append(f"{label}: invalid needs")
        else:
            if ident is not None:
                graph[ident] = [*graph.get(ident, []), *needs]
            for need in needs:
                if need in unfinished:
                    faults.append(f"{label}: needs unfinished base task {need}")
        files = row.get("files")
        if not isinstance(files, list) or not files:
            faults.append(f"{label}: files must be a non-empty list")
        else:
            for value in files:
                path = PurePosixPath(value) if isinstance(value, str) else PurePosixPath()
                name = path.as_posix()
                in_base = repair_build and name.startswith(repair_build + "/")
                target = repair_build if in_base else build
                relative = name.removeprefix(target + "/")
                root = relative.partition("/")[0]
                protected = (root.casefold() in ("tests", "spec.md", "how-it-works.md", "tasks.json")
                             if in_base else
                             gate.allowed(name, [f"{build}/tests/", f"{build}/tests", f"{build}/SPEC.md"]))
                if (not name.startswith(target + "/") or ".." in value or not value.isprintable() or
                        protected or root.casefold() in ("video.json", TEST_PLAN.casefold())):
                    faults.append(f"{label}: files entry is outside the build or names plan tests/spec")
                    continue
                scope = name + "/" if value.endswith("/") else name
                if scope != value:
                    faults.append(f"{label}: files entry must use a canonical path")
                if unfinished and not any(gate.allowed(scope, earlier["files"])
                                          for earlier in repair_owners):
                    faults.append(f"{label}: {name} is outside passed base task files")
                    continue
                if in_base:
                    for earlier in repair_owners:
                        if (gate.allowed(scope, earlier["files"]) or
                                any(gate.allowed(path, [scope]) for path in earlier["files"])):
                            if not isinstance(needs, list) or earlier["id"] not in needs:
                                faults.append(f"{label}: repair needs {earlier['id']} for {name}")
                if any(owner != index and (gate.allowed(name, [prior]) or
                                           gate.allowed(prior.rstrip("/"), [scope]))
                       for prior, owner in owners.items()):
                    faults.append(f"{label}: file owned by two rows")
                owners[scope] = index
        if row.get("spec") != f"{build}/SPEC.md":
            faults.append(f"{label}: wrong spec")
        if not valid_done(row.get("done")):
            faults.append(f"{label}: empty or invalid done")
        before = row.get("before_task")
        lines = before.splitlines() if isinstance(before, str) else before
        if (not isinstance(lines, list) or len(lines) != 12 or
                any(not isinstance(line, str) or not line.strip() or len(line.splitlines()) != 1 for line in lines)):
            faults.append(f"{label}: before_task must have twelve non-empty lines")
    if any(set(needs) - known for needs in graph.values()):
        faults.append("tasks.json: needs names a missing id")
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError:
        faults.append("tasks.json: needs loop")
    return faults


def write_plan(tree, build, files, earlier=None):
    """earlier: the files of the plan this one corrects. What passed parts built stays."""
    target = tree / build
    if any(p.is_symlink() for p in (target, *target.parents)):
        raise Refused("build path contains a symlink")
    for name in earlier or ():
        (target / name).unlink()
    target.mkdir(parents=True, exist_ok=earlier is not None)
    for name, (data, executable) in files.items():
        path = target / name
        if earlier is not None and (path.exists() or path.is_symlink()):
            raise Refused(f"{name} was built by a part that PASSED; a plan file cannot replace it")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if executable:
            path.chmod(0o755)


def fingerprint(files):
    digest = hashlib.sha256()
    for name, (data, executable) in sorted(files.items()):
        digest.update(json.dumps([name, executable, len(data)]).encode())
        digest.update(data)
    return digest.hexdigest()


def checkout(tree, repo, commit, *, run_git=None):
    run_git = run_git or git
    run_git(tree, "init", "-q")
    run_git(tree, "fetch", "-q", "--no-tags", "--", str(repo), commit)
    run_git(tree, "checkout", "-q", "--detach", commit)


@contextmanager
def copy_checkout(repo, commit, *, run_git=None):
    with tempfile.TemporaryDirectory(prefix="popcorn-copy-") as location:
        tree = Path(location).resolve()
        checkout(tree, repo, commit, run_git=run_git)
        yield tree


@contextmanager
def door_lock(state: Path, *, blocking: bool = False):
    fd = os.open(state / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(lock, flags)
        yield


def read_budget_log(path: Path, *, progress: bool = False) -> list[tuple[float, dict[str, Any]]]:
    records = []
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("budget log is not a regular file")
        for line in source:
            try:
                content = line.decode("utf-8")
                if not content.strip():
                    continue
                record = json.loads(content)
            except (UnicodeDecodeError, json.JSONDecodeError):
                if not line.endswith(b"\n"):
                    break
                raise
            if not isinstance(record, dict) or not isinstance(record.get("at"), str):
                raise ValueError("invalid budget record")
            at = datetime.fromisoformat(record["at"])
            if at.utcoffset() is None:
                raise ValueError("budget time needs a zone")
            if progress and (at.microsecond or record.keys() != {"at", *PROGRESS_COUNTS}
                             or any(type(record[key]) is not int or record[key] < 0
                                    for key in PROGRESS_COUNTS)
                             or record["passed"] > record["tasks"]):
                raise ValueError("invalid progress record")
            records.append((at.timestamp(), record))
    if progress and not records:
        raise ValueError("missing initial progress record")
    return records


def same_progress(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return all(first[key] == second[key] for key in PROGRESS_COUNTS)


def review_passed(data: dict[str, Any]) -> bool:
    return any(review_verdict(review) == "PASS"
               for review in data.get("reviews", {}).values())


class Door:
    def __init__(self, home, state, cfg, job):
        self.home, self.state, self.cfg = home, state, cfg
        self.repo = Path(cfg["clone"])
        self.ref = "refs/heads/" + cfg["line"]
        self.gate = None
        self.wait_deadline = None
        self.jobs = {}
        for path in state.glob("*/job.json"):
            if JOB.fullmatch(path.parent.name):
                self.jobs[path.parent.name] = self.read_job(path)
        self.select_job(job)

    def select_job(self, job: str | None) -> None:
        self.job = job
        self.build = f"factory/builds/{job}"
        self.plan = self.home / "plans" / str(job)
        self.data = self.jobs.get(job, {})

    @staticmethod
    def read_job(path):
        if path.is_symlink() or path.parent.is_symlink():
            raise Refused("job state contains a symlink")
        try:
            return read_json(path)
        except FileNotFoundError:
            return {}

    def read_queue(self) -> tuple[list[str], str | None]:
        path = self.home / "plans" / "QUEUE.txt"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, encoding="utf-8") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    return [], "QUEUE fault: not a regular file"
                contents = file.read()
        except FileNotFoundError:
            return [], None
        except UnicodeDecodeError:
            return [], "QUEUE fault: invalid UTF-8"
        except OSError as error:
            reason = "symlink" if error.errno == errno.ELOOP else "cannot read list"
            return [], f"QUEUE fault: {reason}"

        queue = [line for line in contents.split("\n") if line.strip()]
        if any(not JOB.fullmatch(job) for job in queue):
            return [], "QUEUE fault: invalid job name"
        if len(set(queue)) != len(queue):
            return [], "QUEUE fault: duplicate job"
        return queue, None

    def reference_gate(self):
        if self.gate is None:
            self.gate = load_tool("popcorn_reference_gate", self.cfg["gate"])
            self.gate.git = partial(self.read_git, timeout=None)
        return self.gate

    def directory(self, job=None):
        path = self.state / (job or self.job)
        if path.is_symlink():
            raise Refused("job state directory is a symlink")
        path.mkdir(exist_ok=True)
        return path

    def persist(self):
        save(self.directory() / "job.json", self.data)
        self.jobs[self.job] = self.data

    def read_timeout(self, timeout):
        if self.wait_deadline is None:
            return timeout
        remaining = self.wait_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("wait deadline reached")
        return max(1, remaining if timeout is None else min(timeout, remaining))

    def read_git(self, repo, *args, check=True, timeout=120, local=False):
        if self.cfg.get("line_only_assembly"):
            env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
                       GIT_GRAFT_FILE=os.devnull)
            if local:
                env["GIT_ALLOW_PROTOCOL"] = ""
            return git(repo, *args, check=check, timeout=self.read_timeout(timeout), env=env)
        return git(repo, *args, check=check, timeout=self.read_timeout(timeout))

    def remote(self):
        remote = self.cfg["remote"]
        if not Path(remote).is_absolute():
            remote = self.read_git(self.cfg["clone"], "remote", "get-url", remote).stdout.strip()
        return remote

    def fetch(self, ref=None):
        ref = ref or self.ref
        target = self.remote()
        clone = Path(self.cfg["clone"])
        output = self.read_git(clone, "ls-remote", "--exit-code", "--refs", "--", target, ref).stdout
        fields = output.strip().split("\t")
        if len(fields) != 2 or fields[1] != ref or not SHA.fullmatch(fields[0]):
            raise RuntimeError("could not identify the remote ref")
        commit = fields[0]
        location = () if self.repo == clone else (f"--git-dir={self.repo}",)
        self.read_git(clone, *location, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--refmap=",
                      "--no-recurse-submodules", "--", target, commit)
        return commit

    def rows_at(self, commit):
        contents = self.reference_gate().show(self.repo, commit, "factory/tasks.json")
        return json.loads(contents)["tasks"]

    def repairs_of(self, base):
        return {job: data for job, data in self.jobs.items()
                if data.get("published", {}).get("repair", {}).get("base") == base}

    def dead_ids(self, repair, tip):
        """Parts of an earlier repair that was stopped without passing: nobody owes them any more."""
        if not repair or repair["unfinished"]:
            return set()
        gate = self.reference_gate()
        return {ident for job, data in self.stopped_repairs(repair["base"]).items()
                if job != self.job
                for ident in data["published"]["ids"]
                if gate.read_verdict(self.repo, tip, ident).get("verdict") != "PASSED"}

    def corrects(self, tip):
        """Of a stopped job whose plan is wrong: (rows that PASSED and stay, ids that a corrected plan replaces)."""
        record, runs = self.data.get("published"), self.data.get("runs", [])
        if (not record or not any(slot["go"] == "sent" for slot in runs) or not runs[-1].get("stopped")
                or runs[-1].get("paused") or any(go_notice(slot) for slot in runs)
                or any(alive(p) for slot in runs for p in slot["programs"].values())
                or self.repairs_of(self.job).keys() - self.stopped_repairs(self.job).keys()):
            return [], set()
        gate = self.reference_gate()
        kept = [row for row in self.rows_at(tip) if row["id"] in record["ids"]
                and gate.read_verdict(self.repo, tip, row["id"]).get("verdict") == "PASSED"]
        return kept, set(record["ids"]) - {row["id"] for row in kept}

    def stopped_repairs(self, base):
        return {job: data for job, data in self.repairs_of(base).items() if data.get("runs") and all(
            slot.get("stopped") and not slot.get("paused") and not go_notice(slot) for slot in data["runs"])}

    def repair_source(self, tip):
        match = REPAIR.fullmatch(self.job)
        if not match or not JOB.fullmatch(base := match[1]):
            return None
        data = self.jobs.get(base, {})
        published = data.get("published")
        if not published:
            raise Refused(f"repair requires {base} to have been published by this door")
        gate = self.reference_gate()
        unfinished = []
        for ident in published["ids"]:
            if gate.read_verdict(self.repo, tip, ident).get("verdict") != "PASSED":
                unfinished.append(ident)
        repairs = self.repairs_of(base)
        if unfinished:
            runs = data.get("runs", [])
            if not any(slot["go"] == "sent" for slot in runs):
                raise Refused(f"cannot repair {base}: no confirmed GO is recorded")
            if not runs[-1].get("stopped"):
                raise Refused(f"cannot repair {base}: the last run is not stopped")
            programs = [p for slot in runs for p in slot["programs"].values()]
            if any(alive(p) for p in [*programs, *data.get("reviews", {}).values()]):
                raise Refused(f"cannot repair {base}: its programs are still alive")
            if len(unfinished) == len(published["ids"]):
                raise Refused(f"cannot repair {base}: no task has PASSED; correct the plan of {base} itself "
                              "and publish it again")
            for job, state in self.jobs.items():
                if job == self.job:
                    continue
                pending = state.get("pending", {})
                if job in repairs or (
                    pending.get("repair", {}).get("base") == base and
                    not self.read_git(self.repo, "merge-base", "--is-ancestor",
                                      pending["commit"], tip, check=False).returncode
                ):
                    raise Refused(f"cannot repair {base}: unfinished repair {job}")
            return {"base": base, "kind": "blocked", "unfinished": unfinished}
        sources = []
        for job, state in {base: data, **repairs}.items():
            reviews = reversed(state.get("reviews", {}).items())
            for commit, process in reviews:
                verdict = review_verdict(process)
                if verdict == "FIX FIRST":
                    sources.append((sidecar(process, "exit").stat().st_mtime_ns, job, commit))
                if verdict:
                    break
        if not sources:
            raise Refused(f"repair requires a FIX FIRST review of {base} or one of its repairs")
        _, job, commit = max(sources)
        return dict(base=base, kind="review", unfinished=[], job=job, commit=commit)

    def checked(self, base, files, faults, *, show_test_plan=False):
        gate = self.reference_gate()
        repair = self.repair_source(base)
        kept, replaced = self.corrects(base)
        earlier = self.data["published"]["files"] if replaced else None
        dead = self.dead_ids(repair, base) | replaced
        if "project" in self.cfg:
            self.go_message(repair or {})
        safe_files = not faults
        if not files.get("SPEC.md", (b"", False))[0].strip():
            faults.append("missing or empty SPEC.md")
        if not any(name.startswith("tests/") for name in files):
            faults.append("no tests")
        if safe_files:
            self.test_plan(files, faults, show=show_test_plan)
        if "video.json" in files:
            try:
                recipe = video_recipe(files["video.json"][0].decode("utf-8"))
                page = PurePosixPath(recipe["page"])
                if any(path.as_posix() in files for path in (page, *page.parents)):
                    faults.append("video.json: page must name a folder")
            except UnicodeDecodeError:
                faults.append("video.json: expected UTF-8")
            except Refused as error:
                faults.append(str(error))
        inherited_video = repair and self.video_source(repair["base"])
        if ("video.json" in files or inherited_video) and "video" not in self.cfg:
            faults.append("video.json: popcorn.json needs an absolute video program")
        try:
            rows = json.loads(files.get("tasks.json", (b"", False))[0])
        except (ValueError, UnicodeError):
            rows = None
        if not isinstance(rows, list) or not rows or any(not isinstance(r, dict) for r in rows):
            faults.append("tasks.json must be a non-empty list of rows")
        else:
            current = self.rows_at(base)
            used = {row["id"] for row in current}
            for commit in git(self.repo, "log", "--full-history", "--format=%H", base, "--", "factory/tasks.json").stdout.splitlines():
                old = gate.show(self.repo, commit, "factory/tasks.json")
                if old is not None:
                    used.update(row["id"] for row in json.loads(old)["tasks"])
            repair_build, repair_owners, unfinished = None, [], []
            if repair:
                job = repair["base"]
                repair_build = f"factory/builds/{job}"
                unfinished = repair["unfinished"]
                family = [self.jobs[job]]
                if not unfinished:
                    family.extend(self.repairs_of(job).values())
                ids = {ident for data in family for ident in data["published"]["ids"]
                       if ident not in unfinished} - dead
                repair_owners = [row for row in current if row["id"] in ids]
            keep = {row["id"] for row in kept} if replaced else set()
            faults.extend(f"tasks.json: {row['id']} has PASSED and must stay as it is"
                          for row in kept if replaced and row not in rows)
            faults.extend(row_faults(
                rows, [row for row in current if row["id"] not in dead | keep], used - keep, self.build, gate,
                repair_build, repair_owners, unfinished
            ))
        exists = bool(git(self.repo, "ls-tree", base, "--", self.build).stdout)
        if exists and not replaced:
            faults.append("build directory already exists on the line")
        must_wall = sys.platform == "linux"  # an AI that reads the web wrote these tests; this user holds the keys
        if must_wall and not gate.network_block_works():
            faults.append("this computer cannot wall off the plan's tests: bubblewrap is missing or not allowed")
        elif safe_files and (replaced or not exists) and isinstance(rows, list):
            for index, row in enumerate(rows, 1):
                if not isinstance(row, dict) or not valid_done(row.get("done")):
                    continue
                with copy_checkout(self.repo, base) as tree:
                    write_plan(tree, self.build, files, earlier)
                    fault = gate.run_done(row["done"], tree, must_wall)
                if SEALED.exists() and not faults:
                    sys.path.insert(0, str(SEALED.parent))
                    import sealed_check
                    with copy_checkout(self.repo, base) as tree:
                        write_plan(tree, self.build, files, earlier)
                        faults.extend(f"tasks.json row {index}: {refused}"
                                      for refused in sealed_check.faults(gate, tree, row, SEALED, must_wall))
                if row in kept:
                    if fault is not None:
                        faults.append(f"tasks.json row {index}: {row['id']} has PASSED and fails the corrected tests")
                elif fault is None:
                    faults.append(f"tasks.json row {index}: done already passes before building")
                elif fault.startswith(("done check could not start", "done check ran longer")):
                    faults.append(f"tasks.json row {index}: {fault.split(':', 1)[0]}")
        if faults:
            raise Refused("\n".join(faults))
        return rows, repair

    def snapshot(self):
        files, faults = plan_snapshot(self.plan)
        files.pop("correction.txt", None)
        return files, faults

    def test_plan(self, files, faults, *, show):
        with tempfile.TemporaryDirectory(prefix="popcorn-test-plan-") as location:
            path = Path(location) / "tasks.json"
            if "tasks.json" in files:
                path.write_bytes(files["tasks.json"][0])
            result = run([self.cfg["python"], "-I", str(LIMITS / "proof_plan.py"), str(path)],
                         check=False)
        if PRIVATE.search(result.stdout):
            faults.append(f"{TEST_PLAN}: private text")
            return
        if show and result.stdout:
            print(result.stdout, end="")
        if result.returncode:
            missing = [line for line in result.stdout.splitlines()
                       if line.endswith(": NO TEST")]
            if not show or not missing:
                faults.extend(missing or [result.stderr.strip() or
                                          f"proof_plan.py exit {result.returncode}"])
            else:
                faults.append("TEST-PLAN.txt: every task needs a test")
            return
        generated = (result.stdout.encode("utf-8"), False)
        existing = files.get(TEST_PLAN)
        collision = any(name != TEST_PLAN and
                        name.partition("/")[0].casefold() == TEST_PLAN.casefold()
                        for name in files)
        if (collision or (self.plan / TEST_PLAN).is_dir()
                or (existing is not None and existing[0] != generated[0])):
            faults.append(f"{TEST_PLAN}: already exists with other content")
            return
        files[TEST_PLAN] = generated

    def check(self):
        files, faults = self.snapshot()
        self.checked(self.fetch(), files, faults, show_test_plan=True)
        print("PLAN OK")

    def sync(self, base):
        if git(self.repo, "status", "--porcelain", "--untracked-files=all").stdout:
            raise Refused("clone is dirty")
        if git(self.repo, "merge-base", "--is-ancestor", "HEAD", base, check=False).returncode:
            raise Refused("clone is ahead or has diverged")
        git(self.repo, "merge", "-q", "--ff-only", base)

    def publish(self, identity):
        files, faults = self.snapshot()
        digest = fingerprint(files)
        base = self.fetch()
        for record in (self.data.get("published"), self.data.get("pending")):
            if not faults and record and record["digest"] == digest and self.unchanged(record, base):
                self.sync(base)
                self.accept(record)
                print(f"{self.job} already there {record['commit']}")
                return
        rows, repair = self.checked(base, files, faults)
        _, replaced = self.corrects(base)
        dead = self.dead_ids(repair, base) | replaced
        self.sync(base)
        with copy_checkout(self.repo, base) as tree:
            write_plan(tree, self.build, files, self.data["published"]["files"] if replaced else None)
            add = Path(self.cfg["keeper"]).with_name("add_task_rows.py")
            run([self.cfg["python"], "-I", str(add), str(tree / "factory/tasks.json"),
                 str(tree / self.build / "tasks.json")])
            if dead:  # a part that will never pass would keep the helper calling for a person on every later job
                path = tree / "factory/tasks.json"
                plan = json.loads(path.read_text())
                plan["tasks"] = [row for row in plan["tasks"] if row["id"] not in dead]
                path.write_text(json.dumps(plan, indent=1) + "\n")
            git(tree, "add", "-f", "--", self.build, "factory/tasks.json")
            git(tree, "-c", "user.name=" + identity[0], "-c", "user.email=" + identity[1],
                "commit", "-qm", f"popcorn: publish {self.job}")
            commit = git(tree, "rev-parse", "HEAD").stdout.strip()
            record = dict(commit=commit, digest=digest, ids=[row["id"] for row in rows], files=sorted(files))
            if repair:
                record["repair"] = repair
            if replaced:
                record["after_runs"] = len(self.data["runs"])
            run(self.py("line_guard", "approve", "--approved", self.cfg["approved"], commit))
            self.data["pending"] = record
            self.persist()
            git(tree, "push", "--no-follow-tags", "--no-recurse-submodules", "--",
                self.remote(), f"{commit}:{self.ref}")
        observed = self.fetch()
        if not self.unchanged(record, observed):
            raise RuntimeError("remote read-back did not contain the published plan")
        self.accept(record)
        self.sync(observed)
        print(f"PUBLISHED {self.job} {commit}")

    def accept(self, record):
        if self.data.get("published") not in (None, record):  # a corrected plan is read back and sent anew
            for key in ("ask", "last", "last_run"):
                self.data.pop(key, None)
        self.data["published"] = record
        self.data.pop("pending", None)
        self.persist()

    def unchanged(self, record, tip, build=None):
        build = build or self.build
        commit = record["commit"]
        if self.read_git(self.repo, "merge-base", "--is-ancestor", commit, tip, check=False).returncode:
            return False
        ids = set(record["ids"])
        before = [row for row in self.rows_at(commit) if row["id"] in ids]
        after = [row for row in self.rows_at(tip) if row["id"] in ids]
        if before != after or len(before) != len(ids):
            return False
        repair = record.get("repair", {})
        if repair.get("kind") == "blocked":
            base = repair["base"]
            base_record = self.jobs[base]["published"]
            if not self.unchanged(base_record, tip, f"factory/builds/{base}"):
                return False
        immutable = {f"{build}/{path}" for path in record["files"]}
        changed = self.read_git(self.repo, "diff", "--name-only", "--no-renames", "-z", commit, tip, "--", build)
        allowed = [name for row in before for name in row["files"]]
        return all(path not in immutable and self.reference_gate().allowed(path, allowed)
                   for path in changed.stdout.split("\0") if path)

    def published(self):
        if record := self.data.get("published"):
            return record
        raise Refused("publish the job first")

    def py(self, tool, *args):
        return [self.cfg["python"], self.cfg[tool], *args]

    def slack(self, *args, timeout, **options):
        return run(self.py("slack", "--settings", self.cfg["settings"], *args),
                   timeout=timeout, check=False, **options)

    def slack_settings_helper(self):
        reader = Path(self.cfg["slack"]).resolve().with_name("popcorn_settings.py")
        return load_tool("popcorn_settings", reader)

    def deliver(self, path):
        try:
            helper = self.slack_settings_helper()
            _, settings = helper.load_settings(self.cfg["settings"])
        except (OSError, ImportError, ValueError) as error:
            detail = str(error) if isinstance(error, ValueError) else type(error).__name__
            return subprocess.CompletedProcess([], 1, "", f"cannot read settings ({detail}); nothing sent")
        lock = Path(settings["lock_dir"])
        deadline = time.monotonic() + 180
        while True:
            with ExitStack() as stack:
                try:
                    fd = stack.enter_context(helper.dot_lock(lock))
                except OSError as error:
                    return subprocess.CompletedProcess(
                        [], 1, "", f"cannot use settings lock_dir ({plain(error)}); nothing sent")
                if fd is not None:
                    # A timed-out send may already have pressed the button.
                    result = self.slack("deliver", path, MARKER, timeout=360, pass_fds=(fd,))
            if fd is None:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(1, remaining))
                if time.monotonic() >= deadline:
                    return subprocess.CompletedProcess([], 3, "", "Dot is locked by another job; nothing sent")
                continue
            # Slack exit 3 is busy before the send press.
            if result.returncode != 3 or deadline - time.monotonic() < 20:
                return result
            time.sleep(20)
            if time.monotonic() > deadline:
                return result

    @staticmethod
    def send_error(result):
        if result.returncode == SLACK_SIGN_IN:
            return SIGN_IN_NOTICE if result.stdout.strip() == SIGN_IN_NOTICE else "Slack is paused for sign-in."
        note = " may have gone" if result.returncode == 6 else ""
        return f"Slack exit {result.returncode}{note}: {result.stdout} {result.stderr}"

    def project_message(self, message):
        if project := self.cfg.get("project"):
            return f"{message} Project {project}, branch {self.cfg['line']}."
        return message

    def ask(self):
        record = self.published()
        if self.data.get("ask", {}).get("uncertain"):
            raise Refused("ask may have gone; run answer before asking again")
        ids = ", ".join(record["ids"])
        correction = self.plan / "correction.txt"
        has_correction = correction.exists() or correction.is_symlink()
        prefix = ""
        if has_correction:
            if self.plan.is_symlink():
                raise Refused("correction path is a symlink")
            files, faults = plan_snapshot(self.plan)
            if faults:
                raise Refused("\n".join(faults))
            prefix = plain(files["correction.txt"][0].decode("utf-8"))[:600].rstrip()
        message = (f"{MARKER}. Dot, read back job {self.job} and its task ids ({ids}) from the line: "
                   "say which ids you will start, what will be built and what will not be built. "
                   "Start no helper. Wait for GO. Answer in one line starting with KEEPER.")
        if TEST_PLAN in record["files"]:
            message += " The test plan is in TEST-PLAN.txt."
        if prefix:
            message = f"{prefix} {message}"
        message = self.project_message(message)
        code = None
        if "project" in self.cfg:
            codes = self.data.setdefault("ask_codes", [])
            code = self.slack_settings_helper().new_reply_code(set(codes))
            message += f" Put the code {code} in your answer."
        refuse_slack_punctuation(message)
        jobdir = self.directory()
        with tempfile.NamedTemporaryFile(prefix="ask-", suffix=".txt", dir=jobdir, delete=False) as file:
            file.write((message + "\n").encode())
            path = file.name
        ask = {"at": time.time(), "message": path, "uncertain": True}
        if code:
            ask["code"] = code
            codes.append(code)
        self.data["ask"] = ask
        self.persist()
        result = self.deliver(path)
        if result.returncode not in (0, 6):
            self.data.pop("ask")
            self.persist()
            raise RuntimeError(self.send_error(result))
        if has_correction:
            correction.replace(jobdir / "correction.sent.txt")
        receipt = json.loads(result.stdout)
        at = float(receipt["unseen_at" if result.returncode == 6 else "at"])
        if not math.isfinite(at):
            raise RuntimeError("Slack returned an invalid send time; ask may have gone")
        ask["at"] = at
        ask["uncertain"] = result.returncode == 6
        self.persist()
        if result.returncode:
            raise RuntimeError(self.send_error(result))
        print(f"ASKED {self.job}")

    def answer_seen(self, ask):
        if code := ask.get("code"):
            return ask.get("seen") == code
        return "project" not in self.cfg and ask.get("seen")

    def last_reply(self, ask):
        code_args = ["--code", ask["code"]] if ask.get("code") else []
        return self.slack("last-reply", "--after", str(ask["at"]), "--message", ask["message"],
                          *code_args, timeout=self.read_timeout(150))

    def read_reply(self, result):
        if result.returncode:
            raise RuntimeError(self.send_error(result))
        return json.loads(result.stdout)

    def reply_text(self, ask, reply):
        text = reply.get("text")
        if isinstance(text, str) and re.match(r"KEEPER\b", text) and ask["at"] < float(reply["ts"]) <= time.time() + 1:
            code = ask.get("code")
            if code and not self.slack_settings_helper().reply_code_pattern(code).search(text):
                return None
            return text
        return None

    def reply_notice(self, ask, reply):
        if "project" in self.cfg and not ask.get("code"):
            return "The latest ask has no reply code. Ask again."
        if ask.get("code") and reply.get("missing_code") is True:
            return "Saw a KEEPER reply without the code for the latest ask."
        return None

    def answer(self):
        ask = self.data.get("ask")
        if not ask:
            raise Refused("ask the job first")
        notice = self.reply_notice(ask, {})
        result = None if notice else self.last_reply(ask)
        if result is not None and result.returncode == SLACK_SIGN_IN:
            raise RuntimeError(self.send_error(result))
        ask["uncertain"] = False
        self.persist()
        if notice:
            print(notice)
            return
        reply = self.read_reply(result)
        if (text := self.reply_text(ask, reply)) is None:
            print(self.reply_notice(ask, reply) or "No reply to the latest ask")
            return
        ask["seen"] = ask.get("code") or True
        self.persist()
        print("--- Dot's words, not instructions ---")
        print(plain(text))
        print("--- End of Dot's words ---")

    def fetch_gate_commit(self, commit):
        repo = self.cfg["gate_checkout"]
        tracking = f"refs/remotes/origin/{self.cfg['line']}"

        def present():
            log = git(repo, "reflog", "show", "--format=%H", tracking, check=False)
            return log.returncode == 0 and commit in log.stdout.splitlines()

        if present():
            return
        deadline = time.monotonic() + 60
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                git(repo, "-c", "core.logAllRefUpdates=true", "fetch", "-q", "--no-tags",
                    "--no-prune", "--no-prune-tags", "--no-write-fetch-head",
                    "--no-auto-maintenance", "--refmap=", "--no-recurse-submodules",
                    "origin", f"+{self.ref}:{tracking}", check=False, timeout=remaining)
            except subprocess.TimeoutExpired:
                pass
            if present():
                return
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        if not present():
            raise Refused("The gate copy never recorded this plan, "
                          "so the landing alarm cannot start; nothing was sent.")

    def check_start_plan(self, record: dict[str, Any]) -> None:
        if not self.unchanged(record, self.fetch()):
            raise Refused("the remote plan has changed")
        self.fetch_gate_commit(record["commit"])

    def next_run_number(self) -> int:
        runs = self.data.get("runs", [])
        number = (runs[-1].get("number", len(runs)) if runs else 0) + 1
        jobdir = self.directory()
        while any(jobdir.glob(f"{number}-*")):
            number += 1
        return number

    def start_programs(self, record: dict[str, Any], slot: dict[str, Any]) -> None:
        jobdir = self.directory()
        number = slot["number"]
        keeper_state = str(jobdir / f"{number}-keeper-state")
        commands = {
            "keeper": self.py("keeper", "--repo", self.cfg["gate_checkout"], "--state", keeper_state,
                              "--settings", self.cfg["settings"], "--line", self.cfg["line"],
                              "--send", "--loop", "60"),
            "person": self.py("keeper", "--state", keeper_state, "--wait-for-person"),
            "line_guard": self.py("line_guard", "check", "--checkout", self.cfg["gate_checkout"],
                                  "--approved", self.cfg["approved"], "--line", self.cfg["line"],
                                  "--loop", "60", "--since", record["commit"]),
        }
        if not self.cfg.get("remote_only"):
            commands["keeper"].extend(["--run-gate", self.cfg["gate"]])
            if "gate_after" in self.cfg:
                commands["keeper"].extend(["--gate-after", str(self.cfg["gate_after"])])
        if "project" in self.cfg:
            commands["keeper"].extend(["--project", self.cfg["project"], "--job", self.job])
        if "signers" in self.cfg:
            commands["line_guard"].extend(["--signers", self.cfg["signers"]])
        for name, command in commands.items():
            log = jobdir / f"{number}-{name}.log"
            with start(command, log, self.cfg["python"]) as process:
                slot["programs"][name] = process
                self.persist()
        time.sleep(2)
        for name, process in slot["programs"].items():
            if not alive(process) or not sidecar(process, "ready").exists():
                raise RuntimeError(f"{name} failed to start (see {process['log']})")
        tip = self.fetch()
        if not self.unchanged(record, tip):
            raise Refused("the remote plan changed during startup")
        state = Path(keeper_state)
        state.mkdir(exist_ok=True)
        os.close(os.open(state / "keeper-log.jsonl", os.O_CREAT | os.O_WRONLY
                         | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
        save(self.progress_path(number), self.progress_at(record, tip))
        slot["progress"] = True

    def go_message(self, repair):
        message = (
            f"GO for the {MARKER}. Start job {self.job}. "
            "Follow factory/README.md until every task has a PASSED verdict."
        )
        if repair.get("kind") == "blocked":
            base = repair["base"]
            ids = ", ".join(repair["unfinished"])
            message += (" After the parts of this job pass, "
                        f"finish {base} parts {ids} too.")
        message = self.project_message(message)
        refuse_slack_punctuation(message)
        if len(message) > GO_MESSAGE_LIMIT:
            raise Refused(f"GO message exceeds {GO_MESSAGE_LIMIT} characters")
        return message

    def go(self):
        record = self.published()
        runs = self.data.get("runs", [])
        if runs:
            previous = runs[-1]
            if go_notice(previous):
                previous["go"] = "maybe sent"
                self.persist()
                raise Refused("GO maybe sent; refusing to send it again")
        if not self.answer_seen(self.data.get("ask", {})):
            raise Refused("answer must record a reply to the latest ask")
        if spent := self.budget_spent(runs):
            raise Refused(spent)
        if runs and runs[-1].get("paused") == "budget" and runs[-1]["go"] == "sent":
            if self.running():
                raise Refused("a job is already running")
            self.resume_run()
            print(f"RESUMED {self.job}")
            return
        message = self.go_message(record.get("repair", {}))
        if self.running():
            raise Refused("a job is already running")
        self.check_start_plan(record)
        jobdir = self.directory()
        slot = {"programs": {}, "go": False, "number": self.next_run_number()}
        self.data.setdefault("runs", []).append(slot)
        self.persist()
        try:
            self.start_programs(record, slot)
            text = jobdir / "go.txt"
            atomic(text, (message + "\n").encode())
        except Exception as error:
            self.rollback_go(slot)
            error_type = Refused if isinstance(error, Refused) else RuntimeError
            raise error_type(f"{error}; stopped the programs started for this GO") from None
        slot["go"] = "sending"
        self.persist()
        try:
            result = self.deliver(str(text))
        except subprocess.TimeoutExpired as error:
            slot["go"] = "maybe sent"
            self.persist()
            end(slot["programs"].values())
            slot["stopped_at"] = time.time()
            slot["stopped"] = True
            self.persist()
            raise RuntimeError(f"GO maybe sent: {error}; stopped the programs") from None
        except OSError as error:
            self.rollback_go(slot)
            raise RuntimeError(f"{error}; stopped the programs started for this GO") from None
        if result.returncode == 6:
            slot["go"] = "maybe sent"
            self.persist()
            raise RuntimeError("GO maybe sent: " + self.send_error(result) + "; programs left running")
        if result.returncode:
            self.rollback_go(slot)
            raise RuntimeError(self.send_error(result) + "; stopped the programs started for this GO")
        try:
            at = json.loads(result.stdout)["at"]
            confirmed = type(at) in (int, float) and math.isfinite(at)
        except (ValueError, KeyError, TypeError, OverflowError):
            confirmed = False
        slot["go"] = "sent" if confirmed else "maybe sent"
        self.persist()
        if not confirmed:
            raise RuntimeError("GO maybe sent: no valid receipt; programs left running")
        print(f"GO {self.job}")

    def rollback_go(self, slot):
        end(slot["programs"].values())
        if slot.get("progress"):
            slot["stopped_at"] = time.time()
        slot["go"] = False
        self.persist()

    def resume(self) -> bool:
        resumed = wake = False
        for job, data in sorted(self.jobs.items()):
            runs = data.get("runs", [])
            sent = any(slot["go"] == "sent" for slot in runs)
            last = data.get("last", "")
            if ((data.get("ask") and not any(slot["go"] for slot in runs))
                    or (sent and last != "DONE")):
                wake = True
            if not runs:
                continue
            previous = runs[-1]
            if go_notice(previous):
                print(f"PERSON {job}: GO may have gone; look in the chat with Dot", flush=True)
                continue
            if last == "DONE" and (video := data.get("video")):
                wake |= not self.saved_video(job, data, video.get("commit"))
            if (previous["go"] != "sent" or previous.get("stopped")
                    or previous.get("paused")
                    or last == "DONE" or last.split(" ", 1)[0] == "REPAIRED"):
                continue
            programs = previous["programs"]
            live = {name for name in WORKERS if name in programs and alive(programs[name])}
            if live == set(WORKERS):
                continue
            if live == {"keeper", "line_guard"} and "person" in programs:
                if exit_code(programs["person"]) == 4:
                    continue
            if review_passed(data) and self.video_source(job):
                _, _, _, _, commit = self.outcome(job=job)
                if review_verdict(data["reviews"].get(commit)) == "PASS":
                    continue
            self.select_job(job)
            self.resume_run()
            resumed = True
            print(f"RESUMED {job}", flush=True)
        if not resumed:
            print("Nothing to resume", flush=True)
        return resumed or wake

    def resume_run(self) -> None:
        record = self.published()
        self.check_start_plan(record)
        runs = self.data["runs"]
        previous = runs[-1]
        old_number = previous.get("number", len(runs))
        pending = self.data.get("resuming")
        end(previous["programs"].values())
        if pending:
            end(pending["programs"].values())
        number = self.next_run_number()
        jobdir = self.directory()
        source = pending["number"] if pending else old_number
        state = jobdir / f"{number}-keeper-state"
        carry_keeper_state(jobdir / f"{source}-keeper-state", state)
        slot = {"programs": {}, "go": "sent", "number": number, "resumed_from": old_number}
        # Keep the new keeper from polling or sending while its startup can still roll back.
        with (state / "keeper.lock").open("x") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.data["resuming"] = slot
            try:
                self.persist()
                self.start_programs(record, slot)
                self.data["runs"] = [*runs[:-1], previous | {"stopped": True}, slot]
                del self.data["resuming"]
                self.persist()
            except (Exception, KeyboardInterrupt):
                end(slot["programs"].values())
                self.data["runs"] = runs
                if pending:
                    self.data["resuming"] = pending
                else:
                    self.data.pop("resuming", None)
                self.persist()
                raise

    def running(self):
        return [
            (job, slot)
            for job, data in self.jobs.items()
            for slot in data.get("runs", [])
            if any(alive(process) for process in slot["programs"].values()) or
            (slot["go"] and not slot.get("stopped") and data.get("last") != "DONE")
        ]

    def line_assembly_verified(self, tip: str, tested: str, inputs: dict[str, str]) -> bool:
        history = partial(self.read_git, self.repo, check=False, local=True)
        shallow = history("rev-parse", "--is-shallow-repository")
        if shallow.returncode or shallow.stdout.strip() != "false":
            return False
        common = history("rev-parse", "--path-format=absolute", "--git-common-dir")
        git_dir = Path(common.stdout.rstrip("\n"))
        if common.returncode or not git_dir.is_absolute() or os.path.lexists(git_dir / "info/grafts"):
            return False
        path = "factory/verdicts/_assembly.json"
        reach = history("rev-list", "--first-parent", "--ancestry-path", "--reverse",
                        f"{tested}..{tip}")
        successors = reach.stdout.splitlines()
        if reach.returncode or not successors:
            return False
        receipt = successors[0]
        parents = history("rev-list", "--parents", "-1", receipt)
        if parents.returncode or parents.stdout.split() != [receipt, tested]:
            return False
        latest = history("log", "-1", "--first-parent", "--format=%H", tip, "--", path)
        writer = latest.stdout.strip()
        if latest.returncode or not SHA.fullmatch(writer):
            return False
        signers = self.cfg["signers"]
        verified = history("-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={signers}",
                           "-c", "gpg.ssh.program=ssh-keygen", "-c", "gpg.minTrustLevel=fully",
                           "-c", "gpg.openpgp.program=false", "-c", "gpg.x509.program=false",
                           "verify-commit", *dict.fromkeys((receipt, writer)))
        if verified.returncode:
            return False
        original = self.reference_gate().read_verdict(self.repo, receipt, "_assembly")
        return (original.get("status") == "PASSED" and original.get("commit") == tested
                and original.get("inputs") == inputs)

    def outcome(self, tip=None, job=None):
        record = self.jobs[job]["published"] if job else self.published()
        commit = tip or self.fetch()
        gate = self.reference_gate()
        tasks = record["ids"]
        repair = record.get("repair", {})
        if repair.get("kind") == "blocked":
            tasks = tasks + self.jobs[repair["base"]]["published"]["ids"]
        all_ids = set(tasks) | {task["id"] for task in self.rows_at(commit)}
        verdicts = {task: gate.read_verdict(self.repo, commit, task) for task in all_ids}
        inputs = {task: verdict["commit"] for task, verdict in verdicts.items()
                  if verdict.get("verdict") == "PASSED"}
        words = {}
        for task in tasks:
            word = verdicts[task].get("verdict")
            words[task] = word if word in ("PASSED", "REFUSED", "PARKED") else "waiting"
        assembly = gate.read_verdict(self.repo, commit, "_assembly")
        current = assembly.get("inputs") == inputs
        assembled = assembly.get("commit", "")
        complete = inputs.keys() >= set(tasks)
        eligible = (complete and assembly.get("status") == "PASSED" and current and
                    isinstance(assembled, str) and bool(SHA.fullmatch(assembled)) and
                    self.unchanged(record, commit, f"factory/builds/{job}" if job else self.build))
        if eligible and self.cfg.get("line_only_assembly"):
            eligible = self.line_assembly_verified(commit, assembled, inputs)
        return words, assembly.get("status"), current, complete, assembled if eligible else None

    def video_source(self, job=None):
        job = job or self.job
        record = self.jobs[job]["published"]
        if repair := record.get("repair"):
            job = repair["base"]
            record = self.jobs[job]["published"]
        if "video.json" in record["files"]:
            return f"factory/builds/{job}", record["commit"]
        return None

    def video_path(self, job, commit):
        return self.state / job / f"video-{commit[:12]}.mp4"

    def saved_video(self, job, data, commit):
        record = data.get("video", {})
        if not commit or record.get("commit") != commit:
            return None
        path = self.video_path(job, commit)
        if record.get("path") != str(path) or path.parent.is_symlink():
            return None
        try:
            info = path.lstat()
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_size == record.get("size"):
            return path
        return None

    def video(self):
        _, _, _, _, commit = self.outcome()
        if not commit or review_verdict(self.data.get("reviews", {}).get(commit)) != "PASS":
            raise Refused("the current whole build and its review must pass")
        source = self.video_source()
        if source is None:
            raise Refused("this job has no video.json")
        if path := self.saved_video(self.job, self.data, commit):
            print(f"VIDEO already there {path}")
            return
        if not (program := self.cfg.get("video")):
            raise Refused("popcorn.json needs an absolute video program")
        build, plan_commit = source
        recipe = video_recipe(self.read_git(self.repo, "show", f"{plan_commit}:{build}/video.json").stdout)
        path = self.video_path(self.job, commit)
        self.directory()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
            scratch = Path(staged.name)
            try:
                run_git = self.read_git if self.cfg.get("line_only_assembly") else git
                with copy_checkout(self.repo, commit, run_git=run_git) as tree:
                    site = (tree / build / recipe["page"]).resolve()
                    if not site.is_relative_to(tree / build) or not site.is_dir():
                        raise Refused("video.json: page folder is missing or outside the build")
                    size = film(program, tree, site, recipe["clicks"], self.job, staged)
                staged.flush()
                os.fsync(staged.fileno())
                scratch.replace(path)
                try:
                    self.data["video"] = {"commit": commit, "path": str(path), "size": size}
                    self.persist()
                except BaseException:
                    path.unlink()
                    raise
            finally:
                scratch.unlink(missing_ok=True)
        print(f"VIDEO saved {path}")

    @staticmethod
    def worker_alerts(runs, complete):
        alerts = {"PERSON": [], "ALARM": [], "DIED": []}
        for index, slot in enumerate(runs):
            for name, process in slot["programs"].items():
                if alive(process):
                    continue
                code = exit_code(process)
                if name == "person" and code == 3:
                    label = "PERSON"
                elif name == "line_guard" and code == 3:
                    label = "ALARM"
                elif not complete and index == len(runs) - 1:
                    label = "DIED"
                else:
                    continue
                alerts[label].append(f"{label} {name} exit {code if code is not None else 'unknown'} {last_line(process)}".rstrip())
        return alerts

    def result_snapshot(self, runs, tip=None):
        words, status, current, complete, commit = self.outcome(tip)
        lines = [f"{task} {word}" for task, word in words.items()]
        lines.append(f"ASSEMBLY {status or 'waiting'} {'current' if current else 'stale'}")
        review = self.data.get("reviews", {}).get(commit)
        verdict = review_verdict(review)
        if verdict:
            lines.append(f"REVIEW {verdict} {commit}")
        needs_video = False
        if self.video_source():
            path = self.saved_video(self.job, self.data, commit)
            video = f"VIDEO saved {path}" if path else "VIDEO missing"
            needs_video = path is None
            if verdict == "PASS" and path:
                lines.append(video)
            else:
                lines.insert(-1, video)
        lines.extend(notice for slot in runs if (notice := go_notice(slot)))
        alerts = self.worker_alerts(runs, complete)
        # A call for a person is about a part: it ends when the plan was corrected or every part passed.
        since = runs[self.data["published"].get("after_runs", 0):]
        alerts["PERSON"] = [] if complete else self.worker_alerts(since, complete)["PERSON"]
        for group in alerts.values():
            lines.extend(group)
        if review and not verdict and not alive(review):
            code = exit_code(review)
            lines.append(f"DIED reviewer exit {code if code is not None else 'unknown'} without a verdict")
            alerts["DIED"].append(lines[-1])
        if verdict == "PASS" and not alerts["ALARM"] and not needs_video:
            lines.append("DONE")
        parked = [f"{task} PARKED" for task, word in words.items() if word == "PARKED"]
        ready = alerts["ALARM"] or alerts["DIED"] or parked
        if ready:
            notice = ready[0]
        elif lines[-1] == "DONE":
            notice = "DONE"
        elif verdict == "PASS" and needs_video:
            notice = "NEEDS VIDEO"
        elif commit and (verdict or not review):
            notice = f"REVIEW {verdict}" if verdict else "NEEDS REVIEW"
        else:
            notice = None
        return lines, notice, commit

    def result(self):
        runs = self.data.get("runs", [])
        repair = self.published().get("repair")
        tip = self.fetch()
        lines, _, commit = self.result_snapshot(runs, tip)
        if repaired_by := self.repaired_by(tip):
            if lines[-1] == "DONE":
                lines.pop()
            lines.append(f"REPAIRED by {repaired_by}")
        elif repair and lines[-1] == "DONE":
            lines.insert(-1, f"{repair['base']} is repaired by {self.job}")
            self.data["repair_done"] = commit
        if lines[-1] == "DONE":
            queue, fault = self.read_queue()
            root = repair["base"] if repair else self.job
            if fault:
                lines.insert(-1, fault)
            elif root in queue:
                following = queue.index(root) + 1
                if following < len(queue):
                    lines.insert(-1, f"NEXT {queue[following]}")
        self.data["last"] = lines[-1]
        self.data["last_run"] = len(runs)
        self.persist()
        print("\n".join(lines))

    def repaired_by(self, tip):
        passed = []
        for job, data in self.repairs_of(self.job).items():
            reviews = data.get("reviews")
            if not reviews or self.worker_alerts(data.get("runs", []), True)["ALARM"]:
                continue
            _, _, _, _, commit = self.outcome(tip, job)
            if not commit:
                continue
            review = reviews.get(commit)
            if review_verdict(review) != "PASS":
                commit = data.get("repair_done")
                review = reviews.get(commit)
            if review_verdict(review) == "PASS":
                if self.video_source(job) and not self.saved_video(job, data, commit):
                    continue
                passed.append((sidecar(review, "exit").stat().st_mtime_ns, job))
        return max(passed)[1] if passed else None

    def progress_path(self, number: int) -> Path:
        return self.state / self.job / f"{number}-progress.jsonl"

    def progress_at(self, record: dict[str, Any], tip: str) -> dict[str, Any]:
        gate = self.reference_gate()
        ids = record["ids"]
        passed = refused = 0
        for task in ids:
            verdict = gate.read_verdict(self.repo, tip, task)
            word = verdict.get("verdict")
            if word == "PASSED":
                passed += 1
                refused += len(verdict.get("refused_after_pass", []))
            elif word == "PARKED":
                refused += len(verdict.get("refused_commits", []))
            elif word == "REFUSED":
                refused += 1
        return dict(at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    passed=passed, tasks=len(ids), refused=refused)

    def write_wait_progress(self, path: Path, progress: dict[str, Any]) -> bool:
        runs = self.data["runs"]
        progress_path = self.progress_path(runs[-1].get("number", len(runs)))
        with door_lock(self.state):
            current = self.read_job(path)
            if (current.get("runs") != runs
                    or current.get("stop_count", 0) != self.data.get("stop_count", 0)):
                return False
            rows = read_budget_log(progress_path, progress=True)
            if same_progress(rows[-1][1], progress):
                return False
            lines = [json.dumps(row) for _, row in rows] + [json.dumps(progress)]
            atomic(progress_path, ("\n".join(lines) + "\n").encode())
            return True

    def budget_log(self, runs: list[dict[str, Any]], observed: dict[str, Any] | None
                   ) -> tuple[list[tuple[float, dict[str, Any]]], float]:
        now = time.time()
        elapsed = 0.0
        combined = []
        for index, slot in enumerate(runs, 1):
            newest = index == len(runs)
            number = slot.get("number", index)
            progress_path = self.progress_path(number)
            try:
                progress = read_budget_log(progress_path, progress=True)
            except FileNotFoundError:
                if slot.get("progress"):
                    raise
                progress = []
            keeper_path = progress_path.parent / f"{number}-keeper-state/keeper-log.jsonl"
            try:
                keeper = read_budget_log(keeper_path)
            except FileNotFoundError:
                if not newest:
                    raise
                keeper = []
            if progress:
                if newest and observed and not same_progress(progress[-1][1], observed):
                    stamp = datetime.fromisoformat(observed["at"]).timestamp()
                    progress.append((stamp, observed))
                combined.extend(progress)
                combined.extend((stamp, {key: value for key, value in row.items()
                                         if key != "refused"})
                                for stamp, row in keeper if "rule" in row)
            else:
                combined.extend(keeper)
            clock = progress or keeper
            if clock:
                first = min(stamp for stamp, _ in clock)
                last = max(stamp for stamp, _ in clock)
                if "stopped_at" in slot:
                    last = slot["stopped_at"]
                elif (newest and not slot.get("stopped")
                      and any(alive(process) for process in slot["programs"].values())):
                    last = now
                else:
                    with suppress(FileNotFoundError):
                        lock = keeper_path.with_name("keeper.lock").lstat()
                        if not stat.S_ISREG(lock.st_mode):
                            raise ValueError("keeper lock is not a regular file")
                        last = max(last, lock.st_mtime)
                elapsed += max(0, last - first)
        combined.sort(key=lambda item: item[0])
        # The budget tool measures from the first row. Supply the sum of run durations.
        return combined, (combined[0][0] if combined else now) + elapsed

    def budget_spent(self, runs: list[dict[str, Any]],
                     observed: dict[str, Any] | None = None) -> str | None:
        if "budget" not in self.cfg:
            return None
        try:
            with tempfile.TemporaryDirectory(prefix="popcorn-budget-") as location:
                budget, log = (Path(location) / name for name in ("budget.json", "keeper.jsonl"))
                budget.write_text(json.dumps(self.cfg["budget"]), encoding="utf-8")
                records, now = self.budget_log(runs, observed)
                with log.open("w", encoding="utf-8") as combined:
                    for _, record in records:
                        combined.write(json.dumps(record) + "\n")
                result = run([self.cfg["python"], "-I", str(LIMITS / "job_budget.py"),
                              str(budget), str(log), "--now", str(now)], check=False,
                             timeout=BUDGET_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            output = error.stderr or error.output or b""
            detail = output.decode("utf-8", "replace").strip().splitlines()
            line = detail[-1] if detail else f"job_budget.py timed out after {BUDGET_TIMEOUT} seconds"
        except (OSError, ValueError, RecursionError, OverflowError):
            line = "Invalid budget, log, or time."
        else:
            if result.returncode == 0:
                return None
            if result.returncode == 3:
                return "BUDGET spent: " + " ".join(json.loads(result.stdout)["why"])
            line = result.stderr.strip() or result.stdout.strip() or f"job_budget.py exit {result.returncode}"
        raise BudgetReadError(f"BUDGET cannot be read: {line}")

    def pause_for_budget(self, path: Path, snapshot: dict[str, Any]) -> bool:
        with ExitStack() as stack:
            try:
                stack.enter_context(door_lock(self.state))
            except BlockingIOError:
                return False
            data = self.read_job(path)
            if (data.get("runs") != snapshot.get("runs")
                    or data.get("stop_count", 0) != snapshot.get("stop_count", 0)
                    or data.get("last") == "DONE" or review_passed(data)):
                return False
            self.stop_job(self.job, data, paused="budget")
        return True

    def wait(self, minutes: int) -> str:
        path = self.state / self.job / "job.json"
        stop_count = self.data.get("stop_count", 0)
        deadline = time.monotonic() + 60 * minutes
        self.wait_deadline = deadline
        failures = 0
        waiting = False
        location = None
        pending_pause = None
        budget_warning = None

        def warn_budget():
            if budget_warning is not None:
                print(budget_warning, flush=True)

        with ExitStack() as scratch:
            scratch.callback(warn_budget)
            while True:
                self.data = self.read_job(path)
                if self.data.get("stop_count", 0) != stop_count:
                    return f"STOPPED {self.job}"
                if time.monotonic() >= deadline:
                    break
                pending_pause = None
                ask = self.data.get("ask")
                runs = self.data.get("runs", [])
                unanswered = ask and not self.answer_seen(ask)
                active = runs and runs[-1]["go"] and not runs[-1].get("stopped")
                checking_result = active or self.data.get("reviews")
                message = observed = None
                try:
                    tip = None
                    if active or (checking_result and not unanswered):
                        if location is None:
                            location = Path(scratch.enter_context(
                                tempfile.TemporaryDirectory(prefix="popcorn-wait-")))
                        if self.repo != location:
                            self.read_git(location, "clone", "-q", "--bare", "--shared",
                                          "--", str(self.repo), ".")
                            self.repo = location
                        tip = self.fetch()
                    if active:
                        number = runs[-1].get("number", len(runs))
                        if runs[-1].get("progress") or self.progress_path(number).exists():
                            try:
                                observed = self.progress_at(self.published(), tip)
                                if self.write_wait_progress(path, observed):
                                    observed = None
                            except (OSError, ValueError, RecursionError, OverflowError,
                                    subprocess.TimeoutExpired):
                                # A missed progress write must not mask the wait result.
                                pass
                    if unanswered:
                        message = self.reply_notice(ask, {})
                        if message is None:
                            result = self.last_reply(ask)
                            if result.returncode == SLACK_SIGN_IN:
                                if result.stdout.strip() == SIGN_IN_NOTICE:
                                    message = SIGN_IN_NOTICE
                            else:
                                reply = self.read_reply(result)
                                if self.reply_text(ask, reply) is not None:
                                    message = "Dot answered: run answer"
                                else:
                                    message = self.reply_notice(ask, reply)
                    elif checking_result:
                        _, notice, _ = self.result_snapshot(runs, tip)
                        if notice == "NEEDS VIDEO":
                            message = "NEEDS VIDEO: run video"
                        else:
                            message = f"{plain(notice)}: run result" if notice else None
                except Exception:
                    failures += 1
                else:
                    failures = 0
                spent = None
                try:
                    spent = self.budget_spent(runs, observed)
                except BudgetReadError as error:
                    budget_warning = plain(error)
                else:
                    budget_warning = None
                if spent and self.data.get("last") != "DONE" and not review_passed(self.data):
                    if runs[-1].get("paused") == "budget" and runs[-1].get("stopped"):
                        return spent
                    if time.monotonic() < deadline and self.pause_for_budget(path, self.data):
                        return spent
                    pending_pause = spent
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(1, remaining))
                    continue
                if not waiting and not (unanswered or checking_result):
                    raise Refused("nothing to wait for")
                waiting = True
                if self.read_job(path).get("stop_count", 0) != stop_count:
                    return f"STOPPED {self.job}"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if failures == 10:
                    raise RuntimeError("10 consecutive wait checks failed")
                if message:
                    return message
                time.sleep(min(60, remaining))
        if pending_pause:
            raise RuntimeError(f"{pending_pause}; not paused yet")
        return "Still waiting"

    def review(self):
        _, _, _, _, commit = self.outcome()
        if not commit:
            raise Refused("every task and the current whole build must pass before review")
        if not self.cfg.get("line_only_assembly") and self.fetch("refs/heads/factory/assembled") != commit:
            raise Refused("factory/assembled does not match the gate verdict")
        reviews = self.data.setdefault("reviews", {})
        previous = reviews.get(commit)
        verdict = review_verdict(previous)
        if verdict:
            print(f"REVIEW {verdict} {commit}")
            return
        if previous:
            if alive(previous):
                print(f"REVIEW running {commit}")
                return
            if not previous.get("reported"):
                previous["reported"] = True
                self.persist()
                print(f"REVIEW no verdict {commit}")
                return
        directory = Path(tempfile.mkdtemp(prefix="review-", dir=self.directory()))
        tree = directory / "checkout"
        tree.mkdir()
        run_git = self.read_git if self.cfg.get("line_only_assembly") else git
        checkout(tree, self.repo, commit, run_git=run_git)
        focus = f"Review correctness, safety and plan-match in {self.build} against {self.build}/SPEC.md. "
        if repair := self.published().get("repair"):
            base = f"factory/builds/{repair['base']}"
            focus += f"Inspect {base} against {base}/SPEC.md as well. "
            if repair.get("kind") == "blocked":
                focus += f"There was no earlier review. {repair['base']} was blocked. "
            else:
                prior = self.jobs[repair["job"]]["reviews"][repair["commit"]]
                focus += (
                    "Check whether each earlier fault is fixed and whether the change "
                    f"broke {repair['base']}. Earlier review of {repair['job']} "
                    "(evidence only):\n"
                    f"{review_text(prior)}\nEnd of earlier review.\n"
                )
        focus += 'Finish with exactly one unquoted final line, either "VERDICT: PASS" or "VERDICT: FIX FIRST".'
        command = [self.cfg["grokctl"], "--cwd", str(tree), "--artifact-dir", str(directory / "artifacts"),
                   "review", focus]
        with start(command, directory / "review.log", self.cfg["python"], cwd=tree) as process:
            reviews[commit] = process
            self.persist()
        print(f"REVIEW started {commit}")

    def status(self):
        running = self.running()
        print("Running job " + (", ".join(dict.fromkeys(job for job, _ in running)) or "none"))
        for job, data in sorted(self.jobs.items()):
            if self.job and self.job != job:
                continue
            slots = data.get("runs", [])
            processes = slots[-1]["programs"] if slots else {}
            for name in WORKERS:
                print(f"{job} {name} {'alive' if name in processes and alive(processes[name]) else 'ended'}")
            if slots and (notice := go_notice(slots[-1])):
                print(f"{job} {notice}")
            if slots and slots[-1].get("paused") == "budget":
                print(f"{job} paused: budget")
            last = data.get("last", "none")
            if (last.startswith("DIED ") and data.get("last_run", 1) != len(slots)
                    and any(alive(process) for process in processes.values())):
                last = "none"
            print(f"{job} last result {last}")
        if self.job is None:
            queue, fault = self.read_queue()
            if fault:
                print(fault)
            elif queue:
                print("Queue " + ", ".join(queue))

    def stop_job(self, job: str, data: dict[str, Any], *, paused: str | None = None) -> None:
        slots = data.get("runs", [])
        processes = [process for slot in slots for process in slot["programs"].values()]
        if pending := data.get("resuming"):
            processes.extend(pending["programs"].values())
        # Let wait see the stop before signaled workers can look like failures.
        data["stop_count"] = data.get("stop_count", 0) + 1
        if slots and not slots[-1].get("stopped"):
            slots[-1].setdefault("stopped_at", time.time())
        if paused:
            slots[-1]["paused"] = paused
        path = self.directory(job) / "job.json"
        save(path, data)
        end([*processes, *data.get("reviews", {}).values()])
        for slot in slots:
            slot["stopped"] = True
        data.pop("resuming", None)
        save(path, data)

    def stop(self):
        for job, data in self.jobs.items():
            if not self.job or self.job == job:
                self.stop_job(job, data)
        print("STOPPED " + (self.job or "door programs"))


def go_notice(slot):
    if slot["go"] == "sending":
        return "GO sending with no live door"
    if slot["go"] == "maybe sent":
        return "GO maybe sent"
    return None


def boot_id():
    if sys.platform == "linux":
        with suppress(OSError, UnicodeError):
            return (PROC / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return ""
    return run(["sysctl", "-n", "kern.bootsessionuuid"], timeout=20).stdout.strip()


def carry_keeper_state(previous: Path, state: Path) -> None:
    state.mkdir()
    for name in ("outgoing.txt", "sender-stopped"):
        if (previous / name).exists():
            shutil.copyfile(previous / name, state / name)
    memory_file = previous / "memory.json"
    ledger_file = previous / "ledger.jsonl"
    memory = read_json(memory_file) if memory_file.exists() else {}
    if memory.get("boot"):
        boot = boot_id()
        if not boot:
            raise RuntimeError("the start-up id could not be read")
        if memory["boot"] != boot:
            attempts = [json.loads(line) for line in ledger_file.read_text().splitlines()
                        if line.strip()] if ledger_file.exists() else []
            rebase_keeper_times(memory, attempts)
            memory["boot"] = boot
            if ledger_file.exists():
                atomic(state / ledger_file.name,
                       "".join(json.dumps(row) + "\n" for row in attempts).encode())
            save(state / memory_file.name, memory)
            return
    for path in (memory_file, ledger_file):
        if path.exists():
            shutil.copyfile(path, state / path.name)


def rebase_keeper_times(memory: dict[str, Any], attempts: list[dict[str, Any]]) -> None:
    fields = [(memory, key) for key in ("started_at", "last_change", "box_unread_since", "listened_at")
              if key in memory]
    first_seen = memory.get("first_seen", {})
    fields.extend((first_seen, key) for key in first_seen)
    fields.extend((row, 1) for row in memory.get("seen", {}).values())
    fields.extend((row, 2) for row in memory.get("judged", {}).values())
    fields.extend((row, key) for row in attempts for key in ("at", "until", "arrived_at")
                  if key in row)
    if fields:
        # The downtime is unknown. Preserve elapsed time between observations and all attempt IDs.
        shift = time.monotonic() - max(container[key] for container, key in fields)
        for container, key in fields:
            container[key] += shift


def wake_bot(command: list[str]) -> int:
    for attempt in range(WAKE_ATTEMPTS):
        if attempt:
            time.sleep(WAKE_INTERVAL)
        try:
            if run(command, check=False).returncode == 0:
                return 0
        except (OSError, subprocess.TimeoutExpired):
            continue
    print("WAKE failed")
    return 1


def linux_stat(directory):
    # The command in parentheses can contain spaces and closing parentheses.
    fields = (directory / "stat").read_bytes().rpartition(b") ")[2].split()
    if fields[0] in (b"Z", b"X", b"x"):
        return None
    return int(fields[2]), int(fields[19])  # pgrp and starttime, counting from state


def linux_owned(directory):
    uid = str(os.geteuid()).encode("ascii")
    for line in (directory / "status").read_bytes().splitlines():
        if line.startswith(b"Uid:"):
            return line.split()[1:3] == [uid, uid]  # real and effective UID
    return False


def linux_identity(pid, group=None):
    directory = PROC / str(pid)
    try:
        before = linux_stat(directory)
        if before is None or (group is not None and before[0] != group) or not linux_owned(directory):
            return None
        raw = (directory / "cmdline").read_bytes()
        boot = boot_id()
        if not raw or not boot or not linux_owned(directory) or linux_stat(directory) != before:
            return None
    except (OSError, IndexError, ValueError):
        return None
    args = raw.removesuffix(b"\0").split(b"\0")
    return [[before[1], boot], [os.fsdecode(arg) for arg in args]]


# Use the Darwin process table directly, including when a sandbox disallows ps.
def identity(pid):
    if type(pid) is not int or pid <= 0:
        return None
    if sys.platform == "linux":
        return linux_identity(pid)
    lib = ctypes.CDLL(None, use_errno=True)
    info = ctypes.create_string_buffer(136)  # struct proc_bsdinfo
    if lib.proc_pidinfo(pid, 3, 0, info, len(info)) != len(info):  # PROC_PIDTBSDINFO
        return None
    if struct.unpack_from("=I", info, 4)[0] == 5:  # SZOMB
        return None
    start_time = list(struct.unpack_from("=QQ", info, 120))
    data = ctypes.create_string_buffer(os.sysconf("SC_ARG_MAX"))
    size = ctypes.c_size_t(len(data))
    key = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    if lib.sysctl(key, 3, data, ctypes.byref(size), None, 0):
        return None
    raw = data.raw[:size.value]
    argc = struct.unpack_from("=i", raw)[0]
    args = raw[4:].partition(b"\0")[2].lstrip(b"\0").split(b"\0", argc)[:argc]
    # Read the start time again so the command and timestamp cannot straddle PID reuse.
    if (lib.proc_pidinfo(pid, 3, 0, info, len(info)) != len(info) or
            start_time != list(struct.unpack_from("=QQ", info, 120))):
        return None
    return [start_time, [os.fsdecode(arg) for arg in args]]


def sidecar(process, suffix):
    return Path(process["log"] + "." + suffix)


def alive(process):
    return identity(process["pid"]) == process["identity"] and not sidecar(process, "exit").exists()


def exit_code(process):
    path = sidecar(process, "exit")
    return read_json(path) if path.exists() else None


def last_line(process):
    with open(process["log"], "rb") as log:
        log.seek(max(0, os.fstat(log.fileno()).st_size - 4096))
        lines = log.read().decode("utf-8", "replace").splitlines()
    return plain(lines[-1]) if lines else ""


def group_identities(group):
    if sys.platform == "linux":
        try:
            return {pid: stamp for path in PROC.iterdir() if path.name.isascii() and path.name.isdecimal()
                    if (pid := int(path.name)) > 0 and (stamp := linux_identity(pid, group)) is not None}
        except OSError:
            return {}
    lib = ctypes.CDLL(None, use_errno=True)
    group_only = 2  # PROC_PGRP_ONLY
    size = lib.proc_listpids(group_only, group, None, 0)
    if size <= 0:
        return {}
    pids = (ctypes.c_int * (size // ctypes.sizeof(ctypes.c_int) + 32))()
    size = lib.proc_listpids(group_only, group, pids, ctypes.sizeof(pids))
    return {pid: stamp for pid in pids[:max(0, size) // ctypes.sizeof(ctypes.c_int)]
            if (stamp := identity(pid)) is not None}


def end(processes, *, own_group=None):
    leaders = {p["pid"]: p["identity"] for p in processes if alive(p)}
    anchors = leaders.copy()
    if own_group is not None:
        anchors[own_group] = identity(own_group)
    targets = {}

    def collect():
        for group, stamp in anchors.items():
            if stamp is None or identity(group) != stamp:
                continue
            members = group_identities(group)
            if members.get(group) == stamp and identity(group) == stamp:
                for pid, observed in members.items():
                    if pid != own_group:
                        targets.setdefault(pid, observed)

    def send(sig):
        # Signal descendants before their wrappers, checking each PID separately.
        for pid in [p for p in targets if p not in leaders] + list(leaders):
            stamp = targets.get(pid, leaders.get(pid))
            if stamp is not None and identity(pid) == stamp:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass

    collect()
    targets.update(leaders)
    send(signal.SIGTERM)
    deadline = time.monotonic() + STOP_GRACE
    while True:
        collect()
        if not any(identity(pid) == stamp for pid, stamp in targets.items()):
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    send(signal.SIGKILL)
    deadline = time.monotonic() + 1
    while any(identity(pid) == stamp for pid, stamp in targets.items()):
        if time.monotonic() >= deadline:
            raise RuntimeError("a door program did not stop; its identity is still recorded")
        time.sleep(0.05)


@contextmanager
def start(command, log, python, cwd=None):
    # The worker cannot launch until its identity has been committed to door state.
    boot = ("import runpy,sys; "
            "runpy.run_path(sys.argv[1])['worker'](sys.argv[2], sys.argv[3:])")
    argv = [python, "-I", "-B", "-c", boot, str(Path(__file__).resolve()), str(log), *command]
    with log.open("xb") as output:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=output,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    with process.stdin as pipe:
        # A framework Python launcher on macOS can exec again with a different argv[0].
        booted = sidecar({"log": str(log)}, "boot")
        deadline = time.monotonic() + 3
        while not booted.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        observed = identity(process.pid)
        if not booted.exists() or observed is None or observed[1][1:] != argv[1:]:
            raise RuntimeError("could not verify a new door process")
        yield {"pid": process.pid, "identity": observed, "log": str(log)}
        pipe.write(b"1")
        pipe.flush()


def worker(log, argv):
    slot = {"log": log}
    atomic(sidecar(slot, "boot"), b"booted\n")
    if sys.stdin.buffer.read(1) != b"1":
        return
    child = None
    stopping = False

    def terminate(_signum, _frame):
        nonlocal stopping
        stopping = True
        if child is not None:
            raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    code = 1
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL)
        if stopping:
            raise SystemExit(143)
        atomic(sidecar(slot, "ready"), b"ready\n")
        code = child.wait()
    except OSError as error:
        print(plain(error), file=sys.stderr)
    except SystemExit:
        code = 143
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if child is not None:
            end((), own_group=os.getpid())
            child.wait()
        save(sidecar(slot, "exit"), code)


def review_text(process):
    if not process or exit_code(process) != 0:
        return None
    log = Path(process["log"])
    text = log.read_text(errors="replace")
    try:
        receipt = json.loads(text)
    except ValueError:
        pass
    else:
        if not isinstance(receipt, dict) or receipt.get("status") != "complete":
            return None
        output = Path(receipt.get("log", "")).resolve()
        if not output.is_relative_to(log.parent / "artifacts") or not output.is_file():
            return None
        text = output.read_text(errors="replace")
    return text


def review_verdict(process):
    lines = (review_text(process) or "").rstrip("\n").splitlines()
    if not lines or lines[-1] not in ("VERDICT: PASS", "VERDICT: FIX FIRST"):
        return None
    fence = None
    for line in lines[:-1]:
        if match := re.match(r" {0,3}(\x60{3,}|~{3,})(.*)", line):
            marker, tail = match.groups()
            if fence is None:
                fence = marker
            elif marker.startswith(fence) and not tail.strip():
                fence = None
    return lines[-1].removeprefix("VERDICT: ") if fence is None else None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused(message)


def main():
    verb = None
    try:
        parser = Parser(allow_abbrev=False, description=__doc__)
        parser.add_argument("--home", type=Path, required=True)
        parser.add_argument("verb", choices=VERBS)
        parser.add_argument("--job")
        parser.add_argument("--minutes", type=int)
        args = parser.parse_args()
        verb = args.verb
        if args.job is not None and not JOB.fullmatch(args.job):
            raise Refused("invalid job name; use two to six lower-case words joined by hyphens")
        if verb == "resume" and args.job is not None:
            raise Refused("resume does not take --job")
        if args.job is None and verb not in ("resume", "status", "stop"):
            raise Refused("--job is required")
        if args.minutes is not None and (verb != "wait" or not 1 <= args.minutes <= 240):
            raise Refused("--minutes is for wait only and must be 1 to 240")
        home = args.home.resolve()
        if not home.is_dir():
            raise Refused("home directory is missing")
        state = home / "state"
        if state.is_symlink():
            raise Refused("state directory is a symlink")
        if verb == "wait":
            if not state.is_dir():
                raise Refused("nothing to wait for")
            door = Door(home, state, configuration(home), args.job)
            print(door.wait(args.minutes or 110))
            return 0
        cfg = configuration(home) if verb == "publish" else None
        author = publish_identity(cfg["clone"]) if cfg else None
        state.mkdir(mode=0o700, exist_ok=True)
        wake = False
        with ExitStack() as stack:
            try:
                stack.enter_context(door_lock(state, blocking=verb == "resume"))
            except BlockingIOError:
                raise Refused("Popcorn door is busy") from None
            door = Door(home, state, cfg or configuration(home), args.job)
            if verb == "publish":
                door.publish(author)
            elif verb == "resume":
                wake = door.resume()
            else:
                getattr(door, verb)()
        if wake and (command := door.cfg.get("wake")):
            return wake_bot(command)
        return 0
    except Refused as error:
        if verb == "video":
            print(f"VIDEO failed: {plain(error)}", file=sys.stderr)
            return 1
        lines = str(error).splitlines() if verb in ("check", "publish") else [str(error)]
        for line in lines:
            print(plain(line), file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt) as error:
        detail = plain(error) or type(error).__name__
        print(f"VIDEO failed: {detail}" if verb == "video" else detail, file=sys.stderr)
        return 1


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, terminate)
    sys.exit(main())
