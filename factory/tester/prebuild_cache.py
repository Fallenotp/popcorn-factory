"""Seal and verify a target seed made from registry dependencies only."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

from measure import digest


REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
BUILD_ENV = re.compile(r"^(?:CARGO_|RUST|CC$|CFLAGS$|CXX|AR$|ARFLAGS$|HOST_|TARGET_|PKG_CONFIG|LIBSQLITE|PATH$)")
SEALED_ENV = frozenset({
    "AR", "ARFLAGS", "CC", "CFLAGS", "CXX", "CXXFLAGS", "PATH", "RUSTC", "RUSTFLAGS",
    "CARGO_BUILD_JOBS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_HOME", "CARGO_LOG", "CARGO_NET_OFFLINE",
    "CARGO_PROFILE_DEV_DEBUG", "CARGO_PROFILE_TEST_DEBUG", "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER",
})


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def paths_in(root):
    return sorted(root.rglob("*"))


def target_inventory(root):
    files = {}
    for path in paths_in(root):
        relative = path.relative_to(root).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError(f"non-regular target seed entry: {relative}")
        info = path.stat()
        files[relative] = [digest(path), stat.S_IMODE(mode), info.st_mtime_ns]
    return files


def lock_and_manifests(work, members):
    return {name: digest(work / name) for name in sorted({"Cargo.lock", "Cargo.toml", *members})}


def sealed_environment(environment):
    keys = {name for name in environment if BUILD_ENV.search(name)}
    if not keys <= SEALED_ENV:
        raise ValueError("unapproved build environment variable; use only the sealed toolchain settings")
    return {name: environment[name] for name in sorted(keys)}


def group_inputs(work, cargo, root):
    env = sealed_environment(os.environ)
    for directory in (work, *work.parents):
        if any((directory / ".cargo" / name).exists() for name in ("config", "config.toml")):
            raise ValueError(f"workspace Cargo config must be supplied through the sealed environment: {directory}")
    flags = ["--locked", "--offline", "--format-version", "1", "--filter-platform", "x86_64-unknown-linux-gnu"]
    result = subprocess.run([cargo, "metadata", *flags], cwd=work, capture_output=True, check=True)
    parsed = json.loads(result.stdout)
    workspace = set(parsed["workspace_members"])
    identifiers = {}
    members = {}
    for package in parsed["packages"]:
        package_id, source = package["id"], package["source"]
        if package_id in workspace:
            name = package["name"]
            relative = Path(package["manifest_path"]).relative_to(work).as_posix()
            members[relative] = name
            identifiers[package_id] = f"workspace:{relative}"
        elif source == REGISTRY:
            identifiers[package_id] = package_id
        else:
            raise ValueError(f"non-sealed package source: {package_id}")
    closure = {}
    for node in parsed["resolve"]["nodes"]:
        deps = sorted((entry["name"], identifiers[entry["pkg"]], entry["dep_kinds"])
                      for entry in node["deps"])
        closure[identifiers[node["id"]]] = {"features": sorted(node["features"]), "deps": deps}
    serial = {"environment": env, "closure": closure, "target": "x86_64-unknown-linux-gnu",
              "profile": ["test", "unoptimized", "debug=0"],
              "toolchain_receipt": digest(root / "toolchain-identity.json"),
              "cargo_config": digest(Path(os.environ["CARGO_HOME"]) / "config.toml"),
              "inputs": lock_and_manifests(work, sorted(members))}
    return serial, members


def key(identity):
    return hashlib.sha256(canonical(identity)).hexdigest()


def verify(seed, identity, receipt_sha):
    receipt = seed / "seed.json"
    if not receipt_sha or digest(receipt) != receipt_sha:
        raise ValueError("seed receipt digest differs from the approved digest")
    data = json.loads(receipt.read_text())
    if data["key"] != key(identity) or data["identity"] != json.loads(canonical(identity)):
        raise ValueError("seed key differs from current lock, feature closure, flags or toolchain")
    if data["files"] != target_inventory(seed / "target"):
        raise ValueError("seed target inventory differs from the approved receipt")
    return data


def copy_target(seed, target):
    start = time.monotonic()
    shutil.copytree(seed / "target", target, copy_function=shutil.copy2)
    return round(time.monotonic() - start, 3)


def approved_identity(seed, receipt_sha):
    receipt = seed / "seed.json"
    if seed.is_symlink() or receipt.is_symlink() or digest(receipt) != receipt_sha:
        raise ValueError("seed receipt differs from the approved digest")
    return json.loads(receipt.read_text())["identity"]


def install_seed(archive, archive_sha, receipt_sha, root):
    seed = root / "seed"
    if digest(archive) != archive_sha:
        raise ValueError("archive digest differs from the approved digest")
    if seed.exists() or seed.is_symlink():
        verify(seed, approved_identity(seed, receipt_sha), receipt_sha)
        print("Seed already installed and verified")
        return
    with tempfile.TemporaryDirectory(prefix="sample-seed-stage-", dir=root) as location:
        unpacked = Path(location)
        with tarfile.open(archive) as packed:
            packed.extractall(unpacked, filter="data")
        stage = unpacked / "seed"
        identity = approved_identity(stage, receipt_sha)
        target = stage / "target"
        expected = json.loads((stage / "seed.json").read_text())["files"]
        captured = target_inventory(target)
        if {p: facts[:2] for p, facts in captured.items()} != {p: facts[:2] for p, facts in expected.items()}:
            raise ValueError("seed archive contents differ from its receipt")
        for relative, (_, _, timestamp) in expected.items():
            os.utime(target / relative, ns=(timestamp, timestamp), follow_symlinks=False)
        verify(stage, identity, receipt_sha)
        stage.rename(seed)
    print("Verified dependency seed installed")


def rollback_seed(receipt_sha, root):
    seed = root / "seed"
    removed = root / "seed-rollback"
    if removed.exists() or removed.is_symlink():
        raise ValueError("seed rollback destination already exists")
    verify(seed, approved_identity(seed, receipt_sha), receipt_sha)
    seed.rename(removed)
    verify(removed, approved_identity(removed, receipt_sha), receipt_sha)
    print("Dependency seed rolled back and retained")


def build_seed(work, cargo, root, output):
    identity, members = group_inputs(work, cargo, root)
    stage = output / "seed-stage"
    stage.mkdir()
    target = stage / "target"
    with tempfile.TemporaryDirectory(prefix="sample-dependencies-") as location:
        stub = Path(location) / "workspace"
        stub.mkdir()
        for relative in sorted(identity["inputs"]):
            dest = stub / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work / relative, dest)
        for relative in members:
            if relative == "Cargo.toml":
                continue
            manifest = stub / relative
            # The approved workspace uses implicit library targets only.
            source = manifest.parent / "src/lib.rs"
            source.parent.mkdir()
            source.write_text("// Cache-preparation placeholder.\n")
        stub_identity, _ = group_inputs(stub, cargo, root)
        if key(stub_identity) != key(identity):
            raise ValueError("placeholder manifests resolve a different cache key")
        common = ["--locked", "--offline", "--target-dir", str(target)]
        members_only = sorted(name for path, name in members.items() if path != "Cargo.toml")
        commands = [["--workspace"], *[["-p", name] for name in members_only]]
        for selection in commands:
            subprocess.run([cargo, "test", "--no-run", "--verbose", *selection, *common], cwd=stub, check=True)
        cleanup = [arg for name in members_only for arg in ("-p", name)]
        subprocess.run([cargo, "clean", *cleanup, *common], cwd=stub, check=True)

    for local_cache in (target / ".rustc_info.json", target / "debug/.cargo-lock"):
        local_cache.unlink(missing_ok=True)
    product_tokens = [name.replace("-", "_") for name in members_only]
    files = target_inventory(target)
    for path in files:
        normalized = path.replace("-", "_")
        if any(name in normalized for name in [*product_tokens, "acceptance_storage", "acceptance_types"]):
            raise ValueError(f"workspace artifact in seed: {path}")
    receipt = stage / "seed.json"
    receipt.write_bytes(canonical({"key": key(identity), "identity": identity, "files": files}) + b"\n")
    verify(stage, identity, digest(receipt))
    stage.rename(output / "seed")
    print(f"Registry seed sealed: {len(files)} files, key {key(identity)}, receipt {digest(output / 'seed/seed.json')}")


def self_test():
    assert sealed_environment({"RUSTFLAGS": "-C strip=debuginfo", "HOME": "/tmp"}) == {
        "RUSTFLAGS": "-C strip=debuginfo"}
    try:
        sealed_environment({"CARGO_REGISTRIES_CRATES_IO_TOKEN": "test-sentinel"})
    except ValueError:
        pass
    else:
        raise AssertionError("unexpected registry credential acceptance")
    with tempfile.TemporaryDirectory(prefix="sample-seed-check-") as location:
        seed = Path(location)
        (seed / "target").mkdir()
        artifact = seed / "target/libexternal.rlib"
        artifact.write_bytes(b"external")
        identity = {"lock": "locked", "flags": "debug=0"}
        receipt = seed / "seed.json"
        receipt.write_bytes(canonical({"key": key(identity), "identity": identity,
                                       "files": target_inventory(seed / "target")}))
        pin = digest(receipt)
        verify(seed, identity, pin)
        for changed_key, changed_pin, changed_file in (
            ({"lock": "different", "flags": "debug=0"}, pin, b"external"),
            (identity, "incorrect", b"external"),
            (identity, pin, b"tampered"),
        ):
            if artifact.read_bytes() != changed_file:
                artifact.write_bytes(changed_file)
            try:
                verify(seed, changed_key, changed_pin)
            except ValueError:
                continue
            raise AssertionError("unexpected seed acceptance")
    print("Seed verifier rejects unsupported environment, lock, receipt and artifact mismatches")


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "--self-test":
        self_test()
    else:
        root = Path(args[-1])
        info = root.lstat()
        if (os.geteuid() == 0 or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise SystemExit("seed destination must be non-root-owned scratch without shared write access")
        if command == "install" and len(args) == 4:
            install_seed(Path(args[0]), args[1], args[2], root)
        elif command == "rollback" and len(args) == 2:
            rollback_seed(args[0], root)
        else:
            raise SystemExit("Use install ARCHIVE ARCHIVE_SHA RECEIPT_SHA ROOT or rollback RECEIPT_SHA ROOT")
