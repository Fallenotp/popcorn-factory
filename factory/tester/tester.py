#!/usr/bin/env python3
"""Look for new Git tips, run one gate poll per project, and publish liveness."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wall_tools import SAMPLE_LINE, SAMPLE_ORIGIN, Tools  # noqa: E402

GATE = Path(__file__).resolve().with_name("gate.py")
VERSION = GATE.parent.name
STATE = Path("/var/lib/popcorn")
CONFIG = Path("/etc/popcorn/projects.json")
SSH = "/usr/bin/ssh"
LOOK_SECONDS = 5
POLL_SECONDS = 3600
LOG_BYTES = 5_000_000


class Problem(RuntimeError):
    """An error safe to put in the status file and daily log."""


def utc_now():
    return datetime.now(timezone.utc)


def atomic_json(path, data):
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(data) + "\n")
    scratch.replace(path)


@dataclass
class Project:
    name: str
    checkout: Path
    line: str
    tips: dict = field(default_factory=dict)
    first_seen: dict = field(default_factory=dict)
    waiting_parts: int = 0
    assembly_pending: bool = False
    assembly_progress: str | None = None
    assembly_resume: dict | None = None
    last_good_look: str | None = None
    last_error: str | None = None
    failures: int = 0
    retry_at: float = 0
    line_only_assembly: bool = False
    origin: str | None = None
    ssh_key: Path | None = None
    config_error: str | None = None
    test_tools: Tools | None = None

    def validate(self, directory: Path) -> None:
        if type(self.line_only_assembly) is not bool:
            raise Problem("line_only_assembly must be a boolean")
        if self.test_tools and (self.name != "sample" or self.origin != SAMPLE_ORIGIN
                                or self.line != SAMPLE_LINE or not self.line_only_assembly):
            raise Problem("Test tools are permitted only for the exact Sample line")
        if not (self.line_only_assembly or self.origin or self.ssh_key):
            return
        if self.line != "factory/popcorn-line":
            raise Problem("Expected the remote factory/popcorn-line branch")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", self.name):
            raise Problem("Invalid project name")
        if self.checkout != directory / self.name or self.checkout.is_symlink():
            raise Problem("Project checkout does not match its name")
        git_dir = self.checkout / ".git"
        if git_dir.is_symlink() or git_dir.is_file():
            raise Problem("Unexpected project Git directory")
        if self.origin is None and self.name == "popcorn" and not self.ssh_key:
            return
        match = re.fullmatch(
            r"git@github\.com:[A-Za-z0-9][A-Za-z0-9-]*/([A-Za-z0-9_-]+)\.git",
            self.origin or "",
        )
        name = self.name.lower()
        repositories = {name}
        if name == "archive":
            repositories.add("example-archive")
        if not match or match[1].lower() not in repositories:
            raise Problem("Expected the project's exact GitHub origin")
        if self.ssh_key:
            stem = {"popcorn": "id", "example-archive": "archive"}.get(name, name)
            if name == "id" or self.ssh_key != CONFIG.parent / (stem + "_ed25519"):
                raise Problem("SSH key does not belong to this project")

    def check_key(self) -> None:
        if not self.ssh_key:
            return
        try:
            info = self.ssh_key.lstat()
        except OSError as exc:
            raise Problem("Project SSH key is unavailable") from exc
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or info.st_uid != os.geteuid() or info.st_nlink != 1
                or not os.access(self.ssh_key, os.R_OK)):
            raise Problem("Project SSH key is not private and readable")


def child_env(project: Project | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("NOTIFY_SOCKET", "POPCORN_ORIGIN")
           and not k.startswith("WATCHDOG_")}
    if project and project.origin:
        env["POPCORN_ORIGIN"] = project.origin
        env["GIT_ALLOW_PROTOCOL"] = "ssh"
    if project and project.ssh_key:
        env["GIT_SSH_COMMAND"] = shlex.join([
            SSH, "-F", "/dev/null", "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={CONFIG.parent / 'known_hosts'}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-i", str(project.ssh_key),
        ])
        env["GIT_SSH_VARIANT"] = "ssh"
    return env


class Tester:
    def __init__(self, root, projects):
        self.root = root.resolve()
        self.projects_dir = self.root / "projects"
        self.projects = []
        if not isinstance(projects, list):
            raise ValueError("Expected an array of projects")
        names, checkouts, keys = set(), set(), set()
        for index, row in enumerate(projects):
            project = Project(f"<row {index + 1}>", self.projects_dir, "")
            try:
                if not isinstance(row, dict) or not all(
                    isinstance(row.get(k), str) and row[k]
                    for k in ("name", "line", "checkout")
                ):
                    raise Problem("Invalid project settings")
                if row["name"] in names:
                    raise Problem("Duplicate project name")
                project.name = row["name"]
                project.line = row["line"]
                project.checkout = Path(row["checkout"])
                project.line_only_assembly = row.get("line_only_assembly", False)
                if "origin" in row:
                    if not isinstance(row["origin"], str) or not row["origin"]:
                        raise Problem("Invalid project origin")
                    project.origin = row["origin"]
                if "ssh_key" in row:
                    if not isinstance(row["ssh_key"], str) or not row["ssh_key"]:
                        raise Problem("Invalid project SSH key")
                    project.ssh_key = Path(row["ssh_key"])
                if "test_tools" in row:
                    project.test_tools = Tools.from_row(row["test_tools"])
                project.validate(self.projects_dir)
                project.checkout = self.checkout_path(project.checkout)
                if project.checkout in checkouts:
                    raise Problem("Duplicate project checkout")
                if project.ssh_key and project.ssh_key in keys:
                    raise Problem("Duplicate project SSH key")
                checkouts.add(project.checkout)
                if project.ssh_key:
                    keys.add(project.ssh_key)
            except (Problem, ValueError, OSError, RuntimeError) as exc:
                project.config_error = project.last_error = (
                    str(exc) if isinstance(exc, Problem) else "Invalid project path"
                )
            names.add(project.name)
            self.projects.append(project)
        for directory in ("jobs", "log", "tmp"):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        self.origin_file = root / "origins.json"
        self.origins = json.loads(self.origin_file.read_text()) if self.origin_file.exists() else {}
        self.notify_address = os.environ.get("NOTIFY_SOCKET", "")
        if self.notify_address.startswith("@"):
            self.notify_address = "\0" + self.notify_address[1:]
        self.next_watchdog = 0.0
        self.next_alive = 0.0

    def notify(self, message):
        if self.notify_address:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.sendto(message.encode(), self.notify_address)

    def heartbeat(self):
        now = time.monotonic()
        if now >= self.next_watchdog:
            self.notify("WATCHDOG=1")
            self.next_watchdog = now + 1
        if self.notify_address and now >= self.next_alive:
            self.alive()
            self.next_alive = now + LOOK_SECONDS

    def command(self, argv, timeout, *, input=None, project=None):
        deadline = time.monotonic() + timeout
        env = child_env(project)
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                              start_new_session=True, text=True) as child:
            while (left := deadline - time.monotonic()) > 0:
                self.heartbeat()
                try:
                    out, _ = child.communicate(input=input, timeout=min(left, 1))
                    return child.returncode, out
                except subprocess.TimeoutExpired:
                    input = None
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            raise Problem("Child command timed out")

    def command_for(self, project):
        return partial(self.command, project=project) if project.origin else self.command

    def git(self, project, *args, timeout=30, cwd=None):
        return self.command_for(project)([
            "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-C", str(cwd or project.checkout), *args,
        ], timeout)

    def checkout_path(self, checkout):
        try:
            path = checkout.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise Problem("Could not resolve the project checkout") from exc
        if self.projects_dir not in path.parents:
            raise Problem(f"Project checkout must be under {self.projects_dir}")
        return path

    def valid_checkout(self, project):
        checkout = project.checkout
        if not (checkout / ".git").exists():
            return False
        code, path = self.git(project, "rev-parse", "--show-toplevel")
        return code == 0 and Path(path.strip()).resolve() == checkout

    def check_remote(self, project: Project) -> None:
        if project.origin:
            for args in (("config", "--get-all", "remote.origin.url"),
                         ("remote", "get-url", "--all", "origin"),
                         ("remote", "get-url", "--push", "--all", "origin")):
                code, value = self.git(project, *args)
                if code or value != project.origin + "\n":
                    raise Problem("Git origin does not match project settings")

    def remember_origin(self, project):
        if project.origin:
            return project.origin
        key = str(project.checkout)
        config = project.checkout / ".git/config"
        if config.is_file():
            code, origin = self.git(project, "config", "--file", str(config),
                                    "--get", "remote.origin.url")
            origin = origin.strip()
            if code == 0 and origin:
                if ":" not in origin and not os.path.isabs(origin):
                    origin = str((project.checkout / origin).resolve())
                if self.origins.get(key) != origin:
                    self.origins[key] = origin
                    atomic_json(self.origin_file, self.origins)
        return self.origins.get(key)

    def repair(self, project, origin):
        if not origin:
            raise Problem("Broken checkout has no recorded origin")
        checkout = project.checkout
        if project.origin:
            code, url = self.git(project, "ls-remote", "--get-url", origin,
                                 cwd=checkout.parent)
            if code or url != project.origin + "\n":
                raise Problem("Repair origin does not match project settings")
        clone = checkout.with_name(checkout.name + ".popcorn-clone")
        old = checkout.with_name(checkout.name + ".popcorn-old")
        if clone.exists():
            shutil.rmtree(clone)
        code, _ = self.git(project, "clone", "--no-local", "--no-checkout", "--",
                           origin, str(clone), timeout=180, cwd=checkout.parent)
        if code:
            raise Problem("Could not clone the project again")
        if checkout.exists():
            if old.exists():
                shutil.rmtree(old)
            checkout.rename(old)
        clone.rename(checkout)
        project.tips = {}

    def look(self, project):
        if project.config_error:
            raise Problem(project.config_error)
        project.validate(self.projects_dir)
        project.check_key()
        checkout = project.checkout = self.checkout_path(project.checkout)
        origin = self.remember_origin(project)
        if not self.valid_checkout(project):
            self.repair(project, origin)
        self.check_remote(project)
        line = "refs/heads/" + project.line
        code, rows = self.git(project, "ls-remote", "--refs", "origin", line, "refs/heads/dot/*")
        if code:
            raise Problem("Git could not read remote tips")
        tips = {ref: sha for sha, ref in (row.split("\t") for row in rows.splitlines())}
        if line not in tips:
            raise Problem("The line branch is missing")
        seen_at = time.time()
        project.first_seen = {sha: project.first_seen.get(sha, seen_at)
                              for ref, sha in tips.items() if ref.startswith("refs/heads/dot/")}
        project.last_good_look = utc_now().isoformat()
        if tips == project.tips and not project.waiting_parts and not project.assembly_pending:
            project.last_error = None
            return False
        project.waiting_parts = sum(ref.startswith("refs/heads/dot/") for ref in tips)
        argv = [sys.executable, "-B", str(GATE), "poll", "--repo", str(checkout),
                "--line", project.line, "--max", "1"]
        if project.line_only_assembly:
            argv.append("--line-only-assembly")
        if project.test_tools:
            argv.extend(("--test-tools", json.dumps(project.test_tools.payload())))
        command = self.command_for(project)
        if project.assembly_resume:
            code, output = command([*argv, "--resume-assembly"], POLL_SECONDS,
                                   input=json.dumps(project.assembly_resume))
        else:
            code, output = command(argv, POLL_SECONDS)
        try:
            report = json.loads(output)
        except ValueError:
            report = {}
        checked = isinstance(report, dict) and report.get("status") == "checked"
        reason = report.get("reason") if isinstance(report, dict) else None
        if code and not (checked and report.get("raised")):
            fsck, _ = self.git(project, "fsck", "--no-dangling", timeout=120)
            if fsck:
                self.repair(project, origin)
                raise Problem(f"Recloned a damaged checkout ({reason})" if reason else "Recloned a damaged checkout")
            raise Problem(reason or "Gate did not report a failure reason")
        if not checked:
            raise Problem(reason or "Gate did not confirm the poll")
        for verdict in report["judged"]:
            sha = verdict["commit"]
            first_seen = project.first_seen.get(sha, seen_at)
            self.record(project.name, part=verdict["task"], commit=sha, verdict=verdict["verdict"],
                        seconds_waited=round(seen_at - first_seen, 3),
                        seconds_testing=verdict["seconds_testing"], limit_hit=verdict["limit_hit"])
        # Gate reports the exact tips it fetched and the exact line it published.
        # A push arriving after that fetch must still trigger the next look.
        raised = report.get("raised", [])
        project.assembly_pending = report.get("assembly_pending", False)
        project.assembly_resume = report.get("assembly_resume")
        if "assembly_progress" in report or not project.assembly_resume:
            project.assembly_progress = report.get("assembly_progress")
        project.tips = {} if raised or project.assembly_pending else report["tips"]
        project.waiting_parts = report["waiting_parts"]
        if assembly := report.get("assembly"):
            self.record(project.name, part="_assembly", **assembly)
        for error in raised:
            self.record(project.name, part=error["task"], error=error["reason"])
        project.last_error = "; ".join(f"{error['task']}: {error['reason']}" for error in raised) or None
        return bool(code)

    def record(self, project, **details):
        now = utc_now()
        row = {"time": now.isoformat(), "project": project, "part": None, "commit": None,
               "verdict": None, "seconds_waited": None, "seconds_testing": None,
               "limit_hit": False, "error": None, **details}
        entry = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        path = self.root / "log" / f"{now.date()}.jsonl"
        with path.open("ab") as log:
            if log.tell() + len(entry) <= LOG_BYTES:
                log.write(entry)

    def housekeeping(self):
        cutoff = (utc_now().date() - timedelta(days=59)).isoformat()
        for log in (self.root / "log").glob("????-??-??.jsonl"):
            if log.stem < cutoff:
                log.unlink(missing_ok=True)
        # A wall instance has a bounded job and run time. Older folders can
        # only belong to an interrupted poll. Completed jobs are removed by gate.
        for job in (self.root / "jobs").iterdir():
            if (re.fullmatch("[a-f0-9]{32}", job.name) and not job.is_symlink()
                    and job.is_dir() and time.time() - job.stat().st_mtime > 3600):
                shutil.rmtree(job)
            self.heartbeat()

    def alive(self):
        atomic_json(self.root / "alive.json", {
            "time": utc_now().isoformat(), "version": VERSION,
            "projects": {p.name: {"last_good_look": p.last_good_look, "waiting_parts": p.waiting_parts,
                                  "last_error": p.last_error, "assembly_progress": p.assembly_progress}
                         for p in self.projects},
        })

    def tick(self):
        self.housekeeping()
        for project in self.projects:
            self.heartbeat()
            now = time.monotonic()
            if now < project.retry_at:
                continue
            try:
                retry = self.look(project)
            except (Problem, OSError, ValueError, TypeError, KeyError) as exc:
                project.last_error = str(exc) if isinstance(exc, Problem) else "Could not complete the project look"
                self.record(project.name, error=project.last_error)
                retry = True
            if retry:
                project.failures = min(project.failures + 1, 5)
                project.retry_at = time.monotonic() + min(60, 5 * 2 ** (project.failures - 1))
            else:
                project.failures = 0
                project.retry_at = 0
            self.alive()
        self.alive()

    def run(self):
        self.alive()
        self.notify("READY=1")
        while True:
            next_look = time.monotonic() + LOOK_SECONDS
            self.tick()
            while (left := next_look - time.monotonic()) > 0:
                self.heartbeat()
                time.sleep(min(1, left))


if __name__ == "__main__":
    Tester(STATE, json.loads(CONFIG.read_text())).run()
