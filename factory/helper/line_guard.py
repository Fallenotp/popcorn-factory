#!/usr/bin/env python3
import argparse
import fcntl
from functools import partial
import math
import os
from pathlib import Path
import re
import subprocess
import time
from typing import TextIO

FULL_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE | re.ASCII)
MAX_LINE = 200


def full_ids(values: list[str]) -> list[str]:
    if any(not FULL_ID.fullmatch(value) for value in values):
        raise ValueError("expected full Git object IDs")
    return [value.lower() for value in values]


def approvals(file: TextIO) -> tuple[str, set[str]]:
    text = file.read()
    return text, set(full_ids(text.split()))


def approve(path: Path, values: list[str]) -> None:
    ids = full_ids(values)
    with path.open("a+", encoding="ascii") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        text, existing = approvals(file)
        new = [oid for oid in dict.fromkeys(ids) if oid not in existing]
        if new:
            if text and not text.endswith("\n"):
                file.write("\n")
            file.write("\n".join(new) + "\n")


def git(checkout: Path, *args: str, allow_one: bool = False,
        input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    result = subprocess.run(
        ["git", "-C", str(checkout), *args], capture_output=True,
        input=input_text, encoding="utf-8", errors="replace", env=env,
    )
    if result.returncode and not (allow_one and result.returncode == 1):
        raise ValueError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result


def plain(text: str) -> str:
    return "".join(char for char in text if char.isprintable())


def check(checkout: Path, path: Path, since: str, line: str,
          signers: Path | None = None) -> list[str] | None:
    since, = full_ids([since])
    with path.open(encoding="ascii") as file:
        fcntl.flock(file, fcntl.LOCK_SH)
        _, approved = approvals(file)

    verify_args = ()
    if signers is not None:
        if not signers.is_file():
            raise ValueError("--signers must name a regular file")
        if not signers.read_bytes().strip():
            raise ValueError("--signers file is empty")
        verify_args = (
            "-c", "gpg.format=ssh",
            "-c", f"gpg.ssh.allowedSignersFile={signers.absolute()}",
            "-c", "gpg.ssh.program=ssh-keygen",
            "-c", "gpg.minTrustLevel=fully",
            # Git selects the verifier from the signature, regardless of gpg.format.
            "-c", "gpg.openpgp.program=false",
            "-c", "gpg.x509.program=false",
        )

    run = partial(git, checkout)
    ref = f"refs/remotes/origin/{line}"
    run("check-ref-format", ref)
    if run("rev-parse", "--is-shallow-repository").stdout.strip() != "false":
        raise ValueError("checkout history is shallow")
    if run("cat-file", "-t", since).stdout.strip() != "commit":
        raise ValueError("--since must identify a commit")
    log_path = Path(run("rev-parse", "--path-format=absolute", "--git-path",
                        f"logs/{ref}").stdout.rstrip("\n"))
    for _ in range(3):
        entries = log_path.read_bytes().split(b"\n")
        current = run("show-ref", "--verify", "--hash", ref).stdout.strip()
        if (len(entries) > 1 and not entries[-1]
                and entries[-2].split()[1:2] == [current.encode("ascii")]):
            break
    else:
        raise ValueError("reflog is empty, incomplete or behind the tracking ref")

    previous = since
    started = False
    trusted = [since]
    findings: dict[str, bool] = {}
    for entry in entries[:-1]:
        header, tab, reason = entry.partition(b"\t")
        fields = header.decode("utf-8", errors="replace").split(maxsplit=2)
        if not tab or len(fields) != 3:
            raise ValueError("malformed reflog entry")
        old, tip = full_ids(fields[:2])
        if not started:
            if old != since:
                started = tip == since
                continue
            started = True
        if old != previous:
            raise ValueError("gap in reflog after baseline")

        rewrite = run("merge-base", "--is-ancestor", old, tip,
                      allow_one=True).returncode == 1
        if reason == b"update by push":
            trusted.append(tip)
            stray = []
        else:
            revisions = "\n".join([tip, f"^{old}", *(f"^{oid}" for oid in trusted)])
            commits = run("rev-list", "--reverse", "--topo-order", "--stdin",
                          input_text=revisions + "\n").stdout.split()
            verified: set[str] = set()
            if verify_args:
                for oid in commits:
                    if run(*verify_args, "verify-commit", oid, allow_one=True).returncode:
                        continue
                    verified.add(oid)
                    second = run("rev-parse", "--verify", "--quiet", f"{oid}^2",
                                 allow_one=True)
                    if second.returncode == 0:
                        verified.update(run("rev-list", f"{oid}^1..{oid}^2").stdout.split())
            stray = [oid for oid in commits if oid not in approved and oid not in verified]
        for oid in stray or ([tip] if rewrite else []):
            findings[oid] = findings.get(oid, False) or rewrite
        previous = tip

    if not started:
        raise ValueError("--since not found in reflog")

    alarms = []
    for oid, rewrite in findings.items():
        stamp, title = run(
            "show", "-s", "--no-notes", "--no-show-signature", "--encoding=UTF-8",
            "--format=%cI%x00%s", oid,
        ).stdout.rstrip("\n").split("\0", 1)
        names = run(
            "diff-tree", "-r", "-m", "--root", "--no-commit-id", "--no-renames",
            "--ignore-submodules=none", "--name-only", "-z", oid,
        ).stdout.split("\0")
        files = ", ".join(dict.fromkeys(filter(None, names))) or "-"
        marker = "history rewritten " if rewrite else ""
        alarms.append(plain(f"{marker}{oid[:12]} {stamp} {plain(title)[:100]} "
                            f"[{files}]")[:MAX_LINE])
    refs = run("for-each-ref", "--format=%(objectname) %(refname)", ref).stdout
    if f"{current} {ref}" not in refs.splitlines():
        return None
    return alarms


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    approval = commands.add_parser("approve")
    approval.add_argument("--approved", type=Path, required=True)
    approval.add_argument("ids", nargs="+")
    checker = commands.add_parser("check")
    checker.add_argument("--checkout", type=Path, required=True)
    checker.add_argument("--approved", type=Path, required=True)
    checker.add_argument("--since", required=True)
    checker.add_argument("--line", default="factory/popcorn-line")
    checker.add_argument("--loop", type=float)
    checker.add_argument("--signers", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "approve":
            approve(args.approved, args.ids)
            return 0
        if args.loop is not None and (not math.isfinite(args.loop) or args.loop <= 0):
            raise ValueError("--loop must be a positive finite number")
        while True:
            alarms = check(args.checkout, args.approved, args.since, args.line, args.signers)
            if alarms is None:
                if args.loop is None:
                    raise ValueError("tracking ref changed during check")
            elif alarms:
                print("\n".join(alarms))
                return 3
            elif args.loop is None:
                return 0
            time.sleep(args.loop)
    except (OSError, ValueError) as error:
        print(plain(f"Cannot tell: {error}")[:MAX_LINE])
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
