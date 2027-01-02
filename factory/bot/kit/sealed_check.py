"""Before publishing: run a row's done check with a stand-in cargo that applies the sealed tester's own rule."""
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

CARGO = """#!{python} -IB
import importlib.machinery, importlib.util, json, sys, types
from pathlib import Path
sys.dont_write_bytecode = True
sys.modules["wall_tools"] = types.SimpleNamespace(ROOM_TOOLS=None, stage_target=None)
loader = importlib.machinery.SourceFileLoader("rule", {rule!r})
rule = importlib.util.module_from_spec(importlib.util.spec_from_loader("rule", loader))
loader.exec_module(rule)
argv, work = sys.argv[1:], Path.cwd()
if argv != ["--version"]:
    try:
        rule.reject_workspace_config(work)
        if argv != rule.METADATA and not rule.piece_command(argv, work):
            rule.acceptance_target(argv, work).mkdir()  # used once, as the real build would leave it
    except (OSError, ValueError) as error:
        with open({log!r}, "a") as file:
            file.write(json.dumps([str(error), argv, work.name]) + "\\n")
        sys.exit(125)
    # answer like a passing test, so a check that makes a second call gets as far as making it
    print("{{}}" if argv == rule.METADATA else "test result: ok. 1 passed; 0 failed")
"""


def faults(gate, tree, row, rule, must_wall=False):
    """Refusals the sealed tester would give. Files the row will build are stood in for by empty ones."""
    for name in row.get("files") or []:
        if not isinstance(name, str) or name.endswith("/"):
            continue
        path = tree / name
        # never write outside the throwaway tree, whatever the row says
        if path.resolve().is_relative_to(tree.resolve()) and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    shim = Path(tempfile.mkdtemp(prefix=".popcorn-cargo-", dir=tree))  # the wall shows the check nothing outside the tree
    old = os.environ.get("PATH", "/usr/bin:/bin")
    try:
        log = shim / "refused.jsonl"
        shutil.copyfile(rule, shim / "rule.py")
        (shim / "cargo").write_text(CARGO.format(python=sys.executable, rule=str(shim / "rule.py"), log=str(log)))
        (shim / "cargo").chmod(0o700)
        os.environ["PATH"] = f"{shim}{os.pathsep}{old}"
        gate.run_done(row["done"], tree, must_wall)
        calls = []
        if os.path.lexists(log):
            # The check could write here too: never follow a link, and take only what the stand-in writes.
            try:
                with os.fdopen(os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as file:
                    if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                        raise ValueError("not a file")
                    for line in dict.fromkeys(file.read(1_000_000).splitlines()):
                        reason, argv, folder = json.loads(line)
                        calls.append((str(reason), " ".join(argv), str(folder)))
            except (OSError, ValueError, TypeError, RecursionError):
                return ["done tampered with the record of its Cargo calls"]
    finally:
        os.environ["PATH"] = old
        shutil.rmtree(shim, ignore_errors=True)
    return [f"done starts Cargo outside the sealed tester's forms ({reason}): cargo {argv} in {folder}"
            for reason, argv, folder in calls]
