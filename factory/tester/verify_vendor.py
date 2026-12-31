#!/usr/bin/env python3
"""Verify a Cargo directory source against its fixture lock and crate archives."""

import argparse
import hashlib
import json
from pathlib import Path
import tomllib


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path)
    parser.add_argument("vendor", type=Path)
    parser.add_argument("original_crates", type=Path, nargs="?")
    args = parser.parse_args()

    locked = tomllib.loads(args.lock.read_text())["package"]
    packages = {f"{entry['name']}-{entry['version']}": entry["checksum"]
                for entry in locked if "source" in entry}
    if set(packages) != {entry.name for entry in args.vendor.iterdir()}:
        parser.error("vendor directories differ from the lock")

    for name, checksum in packages.items():
        directory = args.vendor / name
        recorded = json.loads((directory / ".cargo-checksum.json").read_text())
        actual = {path.relative_to(directory).as_posix(): sha256(path)
                  for path in directory.rglob("*") if path.is_file() and
                  path != directory / ".cargo-checksum.json"}
        if recorded != {"package": checksum, "files": actual}:
            parser.error(f"crate checksums differ: {name}")
        if args.original_crates and sha256(args.original_crates / f"{name}.crate") != checksum:
            parser.error(f"original crate checksum differs: {name}")

    scope = " including original .crate archives" if args.original_crates else ""
    print(f"verified {len(packages)} locked vendor packages{scope}")


if __name__ == "__main__":
    main()
