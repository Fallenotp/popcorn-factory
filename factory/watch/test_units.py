from configparser import ConfigParser
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "kind,schedule,script",
    [
        ("watch", "*-*-* *:00/5:00 UTC", "tester_watch.py"),
        ("daily", "*-*-* 00:02:00 UTC", "daily.py"),
    ],
)
def test_timer(kind: str, schedule: str, script: str) -> None:
    unit = ConfigParser(interpolation=None)
    base = Path(__file__).resolve().parent / f"popcorn-{kind}"
    unit.read([base.with_suffix(".timer"), base.with_suffix(".service")])
    assert unit["Timer"]["OnCalendar"] == schedule
    assert unit["Timer"].getboolean("Persistent")
    assert unit["Install"]["WantedBy"] == "timers.target"
    assert unit["Service"]["User"] == "popcorn"
    assert (
        unit["Service"]["ExecStart"]
        == f"/usr/bin/python3 -EB /opt/popcorn-watch/{script}"
    )
    assert unit["Service"]["Type"] == "oneshot"
