#!/measure/python/bin/python3
"""Run the frozen acceptance suite and record cgroup and child outcomes."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tomllib


ROOT = Path("/measure")
CGROUP = Path("/sys/fs/cgroup")
OUTPUT = Path("/output")
CARGO = ROOT / "toolchain/rust/bin/cargo"


def read_cgroup(*names):
    return {name: (CGROUP / name).read_text().strip() for name in names}


def snapshot():
    return {**read_cgroup("memory.current", "memory.peak", "memory.events", "memory.swap.current"),
            "tmp_used": shutil.disk_usage("/tmp").used}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(**data):
    with (OUTPUT / "events.jsonl").open("a") as stream:
        stream.write(json.dumps(data) + "\n")


def timed(label, argv, **options):
    before = snapshot()
    start = time.monotonic()
    record(check=label, argv=list(map(str, argv)), before=before)
    child = subprocess.Popen(argv, **options)
    sampled_memory = sampled_tmp = 0
    while child.poll() is None:
        sample = snapshot()
        sampled_memory = max(sampled_memory, int(sample["memory.current"]))
        sampled_tmp = max(sampled_tmp, sample["tmp_used"])
        time.sleep(0.05)
    record(check=label, seconds=round(time.monotonic() - start, 3), exit=child.returncode,
           after=snapshot(), sampled_memory=sampled_memory, sampled_tmp=sampled_tmp)
    return child.returncode


def exit_status(code):
    return code if code >= 0 else 128 - code


def page_floor(size, page_size):
    return size - size % page_size


def cargo():
    lock = Path("Cargo.lock")
    before = digest(lock)
    label = f"cargo-{os.getpid()}"
    with (OUTPUT / f"{label}.stdout").open("wb") as stdout, (OUTPUT / f"{label}.stderr").open("wb") as stderr:
        result = timed(label, [CARGO, *sys.argv[1:]], stdout=stdout, stderr=stderr)
    for suffix, stream in (("stdout", sys.stdout), ("stderr", sys.stderr)):
        with (OUTPUT / f"{label}.{suffix}").open("rb") as saved:
            shutil.copyfileobj(saved, stream.buffer)
    record(check=label, lock_unchanged=before == digest(lock))
    return exit_status(result)


def closure(work):
    command = [CARGO, "metadata", "--locked", "--offline", "--format-version", "1",
               "--filter-platform", "x86_64-unknown-linux-gnu"]
    result = subprocess.run(command, cwd=work, check=True, capture_output=True)
    metadata = json.loads(result.stdout)
    locked = tomllib.loads((work / "Cargo.lock").read_text())["package"]
    def key(package):
        return (package["name"], package["version"], package.get("source"))

    by_key = {key(package): package for package in locked}
    nodes = {node["id"] for node in metadata["resolve"]["nodes"]}
    packages = sorted((by_key[key(pkg)] for pkg in metadata["packages"] if pkg["id"] in nodes),
                      key=key)
    (OUTPUT / "linux-closure.json").write_text(json.dumps(packages, indent=2) + "\n")
    print(f"Linux offline closure: {len(packages)} nodes", flush=True)


def suite():
    limits = read_cgroup("memory.max", "memory.swap.max", "cpu.max", "cpuset.cpus.effective", "pids.max")
    interfaces = sorted(line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:])
    tmp_bytes = shutil.disk_usage("/tmp").total
    requested_memory = int(os.environ["EXPECTED_MEMORY"])
    page_size = os.sysconf("SC_PAGE_SIZE")
    record(check="limits", **limits, affinity=sorted(os.sched_getaffinity(0)), interfaces=interfaces,
           tmp_bytes=tmp_bytes, jobs=os.environ["CARGO_BUILD_JOBS"], kernel=os.uname().release,
           requested_memory=requested_memory, page_size=page_size)
    quota, period = map(int, limits["cpu.max"].split())
    if (int(limits["memory.max"]) != page_floor(requested_memory, page_size) or limits["memory.swap.max"] != "0"
            or limits["pids.max"] != os.environ["EXPECTED_TASKS"]
            or tmp_bytes != int(os.environ["EXPECTED_TMP"])
            or quota != 2 * period or len(os.sched_getaffinity(0)) != 2 or interfaces != ["lo"]):
        raise SystemExit("container limits differ from the requested controls")

    native = ROOT / "toolchain/native/bin/x86_64-buildroot-linux-gnu-gcc"
    for command in ([CARGO, "--version"], [ROOT / "toolchain/rust/bin/rustc", "-vV"],
                    [native, "--version"], [native, "-print-sysroot"], ["getconf", "GNU_LIBC_VERSION"]):
        subprocess.run(command, check=True)
    home = Path("/tmp/cargo-home")
    home.mkdir()
    (home / "config.toml").write_text('[net]\noffline = true\n[source.crates-io]\n'
                                      'replace-with = "sealed"\n[source.sealed]\n'
                                      'directory = "/measure/toolchain/vendor"\n')
    work = Path("/tmp/factory/builds/sample-foundation")
    shutil.copytree(ROOT / "fixture", work)
    original = digest(work / "Cargo.lock")
    closure(work)
    result = timed("acceptance-suite", [sys.executable, "-B", "-m", "unittest", "discover", "-v",
                   "-s", str(work / "tests"), "-p", "test_foundation.py"])
    unchanged = original == digest(work / "Cargo.lock")
    record(check="fixture-lock", sha256=original, lock_unchanged=unchanged, **snapshot())
    return exit_status(result) or int(not unchanged)


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        assert exit_status(subprocess.run([sys.executable, "-c", "raise SystemExit(23)"]).returncode) == 23
        assert exit_status(-9) == 137
        assert page_floor(700_000_000, 4096) == 699_998_208
        assert page_floor(450 * 1024 ** 2, 4096) == 471_859_200
        print("Child exit 23, signal exit 137, and page-rounded limits verified")
    else:
        sys.exit(cargo() if Path(sys.argv[0]).name == "cargo" else suite())
