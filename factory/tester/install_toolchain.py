#!/usr/bin/env python3
"""Stage pinned toolchain bytes under a private unprivileged scratch root."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile
import tempfile


RECEIPT = "receipt.json"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(base):
    files = {}
    for path in base.rglob("*"):
        relative = path.relative_to(base).as_posix()
        if relative == RECEIPT:
            continue
        mode = path.lstat().st_mode
        if path.is_symlink():
            files[relative] = ["link", os.readlink(path)]
        elif stat.S_ISREG(mode):
            files[relative] = [stat.S_IMODE(mode), sha256(path)]
        elif stat.S_ISDIR(mode):
            files[relative] = [stat.S_IMODE(mode)]
        else:
            raise ValueError(f"unexpected entry: {relative}")
    return files


def verify_install(active, pins_sha):
    receipt = active / RECEIPT
    if active.is_symlink() or receipt.is_symlink() or not receipt.is_file():
        raise ValueError("active directory has no installer receipt")
    if json.loads(receipt.read_text()) != {"pins": pins_sha, "files": inventory(active)}:
        raise ValueError("active install differs from its receipt")


def install(root, active, archives, pins, pins_sha):
    for pin in pins:
        if sha256(archives / pin["archive"]) != pin["sha256"]:
            raise ValueError(f"archive checksum mismatch: {pin['archive']}")
    if active.exists() or active.is_symlink():
        verify_install(active, pins_sha)
        return "already installed"

    with tempfile.TemporaryDirectory(prefix="extract-", dir=root) as work:
        stage = Path(work) / "payload"
        stage.mkdir()
        for index, pin in enumerate(pins):
            unpack = Path(work) / str(index)
            unpack.mkdir()
            with tarfile.open(archives / pin["archive"]) as archive:
                archive.extractall(unpack, filter="data")
            component = unpack / pin["component"]
            destination = stage / pin["into"]
            if destination.exists():
                shutil.copytree(component, destination, dirs_exist_ok=True, symlinks=True,
                                ignore=shutil.ignore_patterns("manifest.in"))
            else:
                component.rename(destination)
        (stage / RECEIPT).write_text(json.dumps({"pins": pins_sha, "files": inventory(stage)},
                                               sort_keys=True) + "\n")
        stage.rename(active)
    return "installed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback"))
    parser.add_argument("root", type=Path)
    parser.add_argument("archives", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.action == "install") != (args.archives is not None):
        parser.error("install requires an archive directory, rollback takes only the root")

    try:
        root = args.root.resolve(strict=True)
        info = root.stat()
        if (os.geteuid() == 0 or not stat.S_ISDIR(info.st_mode) or
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("use an existing caller-owned 0700 directory and a non-root account")
        pins_path = Path(__file__).with_name("pins.json")
        pins = json.loads(pins_path.read_text())
        pins_sha = sha256(pins_path)
        active = root / "toolchain"
        lock = os.open(root / ".installer-lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock, "r+") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if args.action == "install":
                print(install(root, active, args.archives, pins, pins_sha))
            else:
                verify_install(active, pins_sha)
                archived = root / "toolchain-rollback"
                if archived.exists() or archived.is_symlink():
                    raise ValueError("rollback destination is occupied")
                active.rename(archived)
                print("rolled back")
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"toolchain: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
