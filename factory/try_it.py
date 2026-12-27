"""Run the temperature-converter factory in a disposable local Git repository."""

import sys

if __name__ == "__main__" and sys.version_info < (3, 11):
    sys.exit("Install Python 3.11 or newer and rerun this command with it.")

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


LINE = "factory/popcorn-line"
ASSEMBLED = "factory/assembled"
PARTS = {
    "tc-convert": '''\
from math import isfinite


def _finite(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("expected a finite number")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError("expected a finite number") from None
    if not isfinite(number):
        raise ValueError("expected a finite number")
    return number


def c_to_f(value):
    return _finite(_finite(value) * (9 / 5) + 32)


def f_to_c(value):
    return (_finite(value) - 32) * (5 / 9)
''',
    "tc-format": '''\
from math import isfinite


def format_value(value, unit):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("expected a finite number")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError("expected a finite number") from None
    if not isfinite(number):
        raise ValueError("expected a finite number")
    if not isinstance(unit, str) or unit not in ("C", "F"):
        raise ValueError("expected C or F")
    return f"{number:.1f} {unit}"
''',
    "tc-cli": '''\
import sys

from .convert import c_to_f, f_to_c
from .format import format_value


def main(args):
    if len(args) != 2:
        print("Usage: python -m tempconv VALUE UNIT", file=sys.stderr)
        return 2
    value, unit = args
    if unit not in ("C", "F"):
        print("tempconv: expected C or F", file=sys.stderr)
        return 2
    convert, destination = (c_to_f, "F") if unit == "C" else (f_to_c, "C")
    try:
        result = convert(float(value))
    except ValueError:
        print("tempconv: expected a finite number", file=sys.stderr)
        return 2
    print(format_value(result, destination))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
''',
}


def demo(source, temp):
    bare = temp / "origin.git"
    work = temp / "work"
    # Keep inherited Git settings away from both the disposable repo and the gate.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp))

    def run(*args, cwd=work):
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                               or f"{args[0]} exited {result.returncode}")
        return result.stdout

    def git(*args, cwd=work):
        return run("git", *args, cwd=cwd)

    def read_verdict(task_id):
        return json.loads(git("show", f"origin/{LINE}:factory/verdicts/{task_id}.json"))

    print("Building a small temperature converter in three parts.\n"
          "First we hand in each part unfinished, on purpose. The gate should refuse it.\n", flush=True)
    plan = json.loads((source / "factory/tasks.json").read_text(encoding="utf-8"))
    tasks = {row["id"]: row for row in plan["tasks"]}
    part_paths = {task_id: tasks[task_id]["files"][0] for task_id in PARTS}
    git("init", "-q", "--bare", f"--initial-branch={LINE}", "--template=", bare, cwd=temp)
    git("clone", "-q", "--template=", bare, work, cwd=temp)
    git("config", "user.name", "Popcorn demo helper")
    git("config", "user.email", "popcorn-demo@localhost")

    # Start the example from an empty line even if the source already built it.
    for name in git("ls-files", "-z", cwd=source).split("\0")[:-1]:
        if name in part_paths.values() or name.startswith("factory/verdicts/"):
            continue
        original = source / name
        if original.is_symlink() or original.is_file():
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, target, follow_symlinks=False)
    git("add", "-f", "--all")
    git("commit", "-qm", "Start the factory demo")
    git("push", "-q", "origin", LINE)

    passed = {}
    for number, (task_id, code) in enumerate(PARTS.items(), 1):
        branch = f"dot/{task_id}"
        git("checkout", "-qb", branch, f"origin/{LINE}")
        path = work / part_paths[task_id]
        if not path.resolve().is_relative_to(work):
            raise RuntimeError(f"Task file is outside the demo checkout: {part_paths[task_id]}")
        for stage, content, expected in (
            ("unfinished", "# This part is unfinished.\n", "REFUSED"),
            ("finished", code, "PASSED"),
        ):
            path.write_text(content, encoding="utf-8")
            git("add", "-f", "--", path)
            git("commit", "-qm", f"{task_id}: {stage}")
            commit = git("rev-parse", "HEAD").strip()
            git("push", "-q", "origin", branch)
            run(sys.executable, "-B", "factory/gate.py", "poll", "--repo", work)
            git("fetch", "-q", "origin")
            verdict = read_verdict(task_id)
            status = verdict["verdict"]
            faults = verdict["faults"]
            if status != expected or verdict["commit"] != commit:
                raise RuntimeError(faults[0] if faults else json.dumps(verdict))
            if status == "REFUSED":
                found = re.search(r"\w+Error: [^(\n]+", faults[0])
                reason = found[0].strip() if found else " ".join(faults[0].split())
                print(f"Part {number}, {stage}: {status}. The test said: {reason}", flush=True)
            else:
                passed[task_id] = commit
                print(f"Part {number}, {stage}: {status}.", flush=True)

    assembly = read_verdict("_assembly")
    if assembly["status"] != "PASSED" or assembly["inputs"] != passed:
        raise RuntimeError(json.dumps(assembly))
    if git("rev-parse", ASSEMBLED).strip() != assembly["commit"]:
        raise RuntimeError(json.dumps(assembly))
    print(f"Whole build: {assembly['status']}.", flush=True)
    git("checkout", "-q", ASSEMBLED)
    output = run(sys.executable, "-B", "-m", "tempconv", "32", "F",
                 cwd=work / "factory/builds/tempconv")
    if output != "0.0 C\n":
        raise RuntimeError(f"Unexpected converter output: {output!r}")
    print(f"\nThe finished program works: 32 F is {output}", end="")


def main():
    if shutil.which("git") is None:
        sys.exit("Git is missing. Install Git and make sure git is on your PATH.")
    try:
        with tempfile.TemporaryDirectory(prefix="popcorn-demo-") as directory:
            demo(Path(__file__).resolve().parents[1], Path(directory).resolve())
    except (OSError, RuntimeError, ValueError, KeyError, IndexError) as error:
        sys.exit(str(error))
    print("Your copy of the repo was not changed.\nRead next: START-HERE.md, step 2.")


if __name__ == "__main__":
    main()
