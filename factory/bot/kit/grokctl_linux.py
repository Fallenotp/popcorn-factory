#!/usr/bin/env python3
"""Run a private, read-only Grok review for the Popcorn Door."""

import argparse
import os
import re
import resource
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path("/home/popcorn")
SETPRIV = Path("/usr/bin/setpriv")
REVIEW_SECONDS = 3600
OUTPUT_LIMIT = 1024 * 1024
FILE_LIMIT = 64 * 1024 * 1024  # any one file Grok writes, its own session notes included
VERDICTS = {"VERDICT: PASS", "VERDICT: FIX FIRST"}
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


class Refused(RuntimeError):
    """A review could not yield a trusted terminal result."""


def command(checkout: Path, private_tmp: Path, focus: str) -> list[str]:
    grok_state = HOME / ".grok"
    binary = HOME / ".local/bin/grok"
    # Grok's own sandbox needs mount(2), which any Landlock filesystem domain forbids, so this one domain
    # does both jobs: reads only what is listed, writes only Grok's state and this run's temp folder.
    argv = [str(SETPRIV), "--pdeathsig", "SIGKILL", "--landlock-access", "fs"]

    def grant(access, path):
        argv.extend(["--landlock-rule", f"path-beneath:{access}:{path}"])

    for directory in (checkout, "/etc/ssl/certs"):
        grant("read-file,read-dir", directory)
    grant("execute,read-file,read-dir", "/usr")
    for directory in (grok_state, private_tmp):
        grant("read-file,read-dir,write-file,truncate,make-reg,make-dir,make-sym,make-sock,"
              "remove-file,remove-dir,refer", directory)
    grant("execute,read-file", binary.resolve())
    if (grok_state / "vendor").is_dir():  # the bundled rg behind the grep tool
        grant("execute", grok_state / "vendor")
    for filename in (
        "/etc/ld.so.cache", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf",
        "/etc/passwd", "/etc/group", "/etc/localtime", "/dev/urandom",
    ):
        if Path(filename).exists():
            grant("read-file", filename)
    if Path("/dev/null").exists():
        grant("read-file,write-file", "/dev/null")
    argv.extend([
        "--", str(binary), "-p", focus, "--cwd", str(checkout),
        "--sandbox", "disabled", "--permission-mode", "dontAsk",
        "--tools", "read_file,grep",
        "--disable-web-search", "--no-subagents", "--no-memory", "--no-plan",
        "--max-turns", "80", "--output-format", "plain",
    ])
    for tool in ("Read", "Grep"):
        argv.extend(["--allow", f"{tool}({checkout}/**)"])
        # The CLI can match a home-relative argument before expanding the tilde.
        for state in (grok_state, "~/.grok"):
            argv.extend(["--deny", f"{tool}({state})"])
            argv.extend(["--deny", f"{tool}({state}/**)"])
    return argv


def cap_output() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))


def single_verdict(payload: bytes) -> bool:
    text = payload.decode("utf-8").rstrip("\n")
    lines = text.split("\n")
    if text.splitlines() != lines:  # a lone CR or U+2028 would show or parse as a line break
        return False
    if not lines or lines[-1] not in VERDICTS:
        return False
    if sum(line in VERDICTS for line in lines) != 1:
        return False
    fence = ""
    for line in lines[:-1]:
        if match := FENCE.match(line):
            marker, tail = match.groups()
            if not fence:
                # ```x``` on one line is inline code, not the start of a block.
                if not (marker[0] == "`" and "`" in tail):
                    fence = marker
            elif marker.startswith(fence) and not tail.strip():
                fence = ""
    return not fence


def refuse_checkout_links(checkout: Path) -> None:
    directories = [checkout]
    while directories:
        with os.scandir(directories.pop()) as entries:
            for entry in entries:
                # The provider state is a separate Landlock-allowed directory.
                if entry.is_symlink():
                    raise Refused("review checkout contains a symlink")
                if entry.is_dir(follow_symlinks=False):
                    directories.append(Path(entry.path))


def review(checkout: Path, artifacts: Path, focus: str) -> bytes:
    slot = checkout.parent
    metadata = slot.stat()
    if (
        checkout != Path.cwd()
        or checkout.name != "checkout"
        or not checkout.is_relative_to(HOME)
        or not slot.name.startswith("review-")
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != os.getuid()
    ):
        raise Refused("review requires the private Door checkout as its cwd")
    if artifacts != slot / "artifacts":
        raise Refused("artifacts must be the Door checkout's sibling directory")
    refuse_checkout_links(checkout)
    artifacts.mkdir(mode=0o700)
    environment = {
        "HOME": str(HOME), "USER": "popcorn", "LOGNAME": "popcorn",
        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
    }
    with (
        tempfile.TemporaryDirectory(prefix="popcorn-grok-provider-") as tmp,
        open(artifacts / "provider.stdout", "x+b", opener=private_file) as output,
        open(artifacts / "provider.stderr", "xb", opener=private_file) as errors,
    ):
        environment["TMPDIR"] = tmp
        try:
            result = subprocess.run(
                command(checkout, Path(tmp), focus), stdin=subprocess.DEVNULL,
                stdout=output, stderr=errors, env=environment,
                timeout=REVIEW_SECONDS, preexec_fn=cap_output, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise Refused("Grok review timed out") from exc
        if any(os.fstat(stream.fileno()).st_size >= OUTPUT_LIMIT for stream in (
            output, errors
        )):
            raise Refused("Grok review exceeded the output limit")
        if result.returncode:
            raise Refused(f"Grok review exit {result.returncode}")
        output.seek(0)
        payload = output.read(OUTPUT_LIMIT)
    if not single_verdict(payload):
        raise Refused("Grok output must contain a single unquoted terminal verdict")
    return payload


def private_file(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--cwd", required=True, type=Path)
    parser.add_argument("--artifact-dir", required=True, type=Path)
    parser.add_argument("mode", choices=["review"])
    parser.add_argument("focus")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        log = args.cwd.parent / "review.log"
        if log.is_file() and os.path.samestat(log.lstat(), os.fstat(1)):
            os.fchmod(1, 0o600)
        sys.stdout.buffer.write(review(args.cwd, args.artifact_dir, args.focus))
    except (OSError, Refused, UnicodeDecodeError) as exc:
        print(f"review refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
