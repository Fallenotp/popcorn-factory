"""Trusted Sample tool configuration and private Cargo targets."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from install_toolchain import inventory, sha256
from prebuild_cache import copy_target, group_inputs, verify


HOST_TOOLS = Path("/opt/popcorn/sample-toolchain")
ROOM_TOOLS = Path("/measure")
SAMPLE_ORIGIN = "git@github.com:example/Sample.git"
SAMPLE_CHECKOUT = Path("/var/lib/popcorn/projects/sample")
SAMPLE_LINE = "factory/popcorn-line"
TRUSTED_UID = 0
CONFIG = Path("/tmp/cargo-home")
CARGO_CONFIG = ('[net]\noffline = true\n[source.crates-io]\nreplace-with = "sealed"\n'
                '[source.sealed]\ndirectory = "/measure/toolchain/vendor"\n')
RELEASE_FILES = {"cargo": "wall_cargo", "wall_tools.py": "wall_tools.py",
                 "prebuild_cache.py": "prebuild_cache.py", "measure.py": "measure.py",
                 "install_toolchain.py": "install_toolchain.py"}


@dataclass(frozen=True)
class Tools:
    identity_sha256: str
    seed_sha256: str | None = None

    @classmethod
    def from_row(cls, value):
        if (not isinstance(value, dict) or "identity_sha256" not in value
                or not value.keys() <= {"identity_sha256", "seed_sha256"}
                or not all(isinstance(item, str) and re.fullmatch("[a-f0-9]{64}", item)
                           for item in value.values())):
            raise ValueError("Invalid project test_tools digests")
        return cls(**value)

    def payload(self):
        values = {"identity_sha256": self.identity_sha256}
        if self.seed_sha256 is not None:
            values["seed_sha256"] = self.seed_sha256
        return values


def trusted_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != TRUSTED_UID or info.st_mode & 0o022:
        raise ValueError("Tool file must be root-owned and writable only by root")


def trusted_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != TRUSTED_UID or info.st_mode & 0o022:
        raise ValueError("Tool directory must be root-owned and writable only by root")


def validate_identity(root, tools):
    trusted_directory(root)
    identity = root / "toolchain-identity.json"
    trusted_file(identity)
    if sha256(identity) != tools.identity_sha256:
        raise ValueError("Toolchain identity digest differs from project settings")
    if tools.seed_sha256:
        trusted_directory(root / "seed")
        receipt = root / "seed/seed.json"
        trusted_file(receipt)
        if sha256(receipt) != tools.seed_sha256:
            raise ValueError("Seed receipt digest differs from project settings")
        try:
            parent = json.loads(receipt.read_bytes())["identity"]["toolchain_receipt"]
        except (KeyError, TypeError) as exc:
            raise ValueError("Seed receipt does not identify a toolchain") from exc
        if parent != tools.identity_sha256:
            raise ValueError("Seed belongs to a different toolchain")
    return json.loads(identity.read_bytes())


def validate_host(tools):
    for parent in HOST_TOOLS.parents:
        trusted_directory(parent)
    validate_identity(HOST_TOOLS, tools)


def verify_room_bundle(tools):
    root = ROOM_TOOLS
    if not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise ValueError("Project tool mount must be read-only")
    identity = validate_identity(root, tools)
    for entry in root.rglob("*"):
        if entry.is_symlink():
            if entry.lstat().st_uid != TRUSTED_UID or not entry.resolve().is_relative_to(root):
                raise ValueError("Tool link must be root-owned and stay inside its bundle")
        elif entry.is_dir():
            trusted_directory(entry)
        else:
            trusted_file(entry)
    keys = {"files_sha256", "pins", "relocated_prefix"}
    if (not isinstance(identity, dict) or set(identity) != keys
            or identity["relocated_prefix"] != str(root / "toolchain/native")):
        raise ValueError("Toolchain identity does not name the room prefix")
    live = inventory(root / "toolchain")
    actual = hashlib.sha256(json.dumps(live, sort_keys=True).encode()).hexdigest()
    if actual != identity["files_sha256"]:
        raise ValueError("Room toolchain differs from its sealed inventory")
    release = Path(__file__).resolve().parent
    for target, source in RELEASE_FILES.items():
        trusted_file(root / target)
        if sha256(root / target) != sha256(release / source):
            raise ValueError("Room tool launcher differs from this tester release")


def room_settings(tools):
    verify_room_bundle(tools)
    CONFIG.mkdir(mode=0o700)
    (CONFIG / "config.toml").write_text(CARGO_CONFIG)
    root = ROOM_TOOLS
    native = root / "toolchain/native/bin/x86_64-buildroot-linux-gnu"
    settings = {
        "PATH": f"{root}:{root}/toolchain/rust/bin:/usr/bin:/bin",
        "CARGO_HOME": str(CONFIG), "CARGO_NET_OFFLINE": "true", "CARGO_BUILD_JOBS": "1",
        "CARGO_PROFILE_DEV_DEBUG": "0", "CARGO_PROFILE_TEST_DEBUG": "0",
        "CARGO_LOG": "cargo::core::compiler::fingerprint=info",
        "RUSTC": str(root / "toolchain/rust/bin/rustc"), "CC": f"{native}-gcc",
        "AR": f"{native}-ar", "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER": f"{native}-gcc",
    }
    if tools.seed_sha256:
        settings["SAMPLE_SEED_SHA256"] = tools.seed_sha256
    return settings


def verify_seed(work, pin):
    root = ROOM_TOOLS
    identity, _ = group_inputs(work, root / "toolchain/rust/bin/cargo", root)
    seed = root / "seed"
    verify(seed, identity, pin)
    return seed


def stage_target(work, target, pin):
    seed = verify_seed(work, pin)
    copy_target(seed, target)
