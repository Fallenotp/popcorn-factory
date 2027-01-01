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


def test_alive_key_example() -> None:
    unit = ConfigParser(interpolation=None)
    unit.optionxform = str  # systemd names are case-sensitive
    unit.read(Path(__file__).resolve().parent / "alive-key.conf.example")
    assert unit.sections() == ["Service"]
    assert list(unit["Service"]) == ["ExecStartPre"]
    assert unit["Service"]["ExecStartPre"] == (
        "-/bin/sh -c 'cd /var/lib/popcorn-watch && timeout 25 ssh -T -F /dev/null "
        "-i /home/popcorn/.ssh/tester-alive -o IdentitiesOnly=yes -o BatchMode=yes "
        "-o ConnectTimeout=10 -o StrictHostKeyChecking=yes "
        "-o UserKnownHostsFile=/home/popcorn/.ssh/tester_known_hosts "
        "popcornread@TESTER_HOST > alive.new && test -s alive.new "
        "&& mv alive.new alive.json'"
    )
