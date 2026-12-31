"""Reproduce the deployed layout with a simulated window, including the lock."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from link_keeper import install

HERE = Path(__file__).resolve().parent
HELPER = HERE.parent / "helper"


def test_keeper_can_reach_window(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    door = tmp_path / "door"
    door.mkdir()
    for name in ("keeper.py", "popcorn_settings.py"):
        shutil.copyfile(HELPER / name, door / name)
    window = tmp_path / "slack_window.py"
    window.write_text(
        "import sys, json\n"
        'assert sys.argv[1] == "deliver"\n'
        'print(json.dumps({"pressed": True, "at": 123}))\n'
    )
    install(door, window)
    install(door, window)
    result = subprocess.check_output(
        [
            sys.executable,
            "-B",
            "-c",
            """
import keeper, json
from pathlib import Path
keeper.DOT_LOCK = Path.cwd() / "lock"
print(json.dumps(keeper.send_to_dot("fixture only", Path.cwd())))
""",
        ],
        cwd=door,
        text=True,
    )
    row = json.loads(result)
    assert row == {"result": "awaiting Slack reply", "sent_at": "123"}
    sibling = door / window.name
    assert sibling.is_symlink() and sibling.samefile(window)
    sibling.unlink()
    assert not sibling.exists() and window.is_file()
    sibling.write_text("different")
    with pytest.raises(FileExistsError):
        install(door, window)
    assert sibling.read_text() == "different"
