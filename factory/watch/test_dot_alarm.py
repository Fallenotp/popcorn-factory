import contextlib
import json
import os
import re
import subprocess
from configparser import ConfigParser
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import alive_words
import dot_alarm as alarm
from popcorn_settings import dot_lock

HERE = Path(__file__).resolve().parent
NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
# A stand-in for slack_window.py. It refuses (exit 99) a wrong call: wrong words,
# no settings variable, or the shared lock not held and passed down.
FAKE = """import fcntl, json, os, sys, time
from pathlib import Path
root = Path(__file__).parent
verb, args = sys.argv[1], sys.argv[2:]
message = str(root / "dot-alarm.txt")
if verb == "deliver":
    good = args == [message, "tester has stopped answering"]
else:
    good = (len(args) == 4 and args[0] == "--after" and float(args[1]) > 0
            and args[2:] == ["--message", message])
good &= os.environ.get("POPCORN_HELPER_SETTINGS") == str(root / "settings.json")
side = root / "lock.popcorn"
def passed(fd):
    try:
        return os.path.samestat(os.fstat(fd), side.stat())
    except OSError:
        return False
good &= any(passed(fd) for fd in range(3, 256))
with open(side) as other:
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        good = False
    except BlockingIOError:
        pass
with open(root / "calls", "a") as out:
    out.write((verb if good else "BAD") + "\\n")
code = int((root / (verb + ".code")).read_text())
if code == 99 or not good:
    sys.exit(99)
if code == 100:
    time.sleep(30)
if code == 101:
    os.kill(os.getpid(), 9)
print(json.dumps({"unseen_at": 5.0} if code == 6 else {}))
sys.exit(code)
"""


def quiet_line(tmp_path: Path) -> str:
    stamp = (NOW - timedelta(minutes=9)).isoformat()
    row = {"last_good_look": stamp, "waiting_parts": 0, "last_error": None}
    note = tmp_path / "note.json"
    note.write_text(json.dumps({"time": stamp, "projects": {"a": row}}))
    return "BROKEN " + alive_words.describe(note, NOW)[0] + " Checked now"


class Box:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.looks = 0
        (root / "window.py").write_text(FAKE)
        lock = {"sender_name": "me", "dot_name": "Dot", "lock_dir": str(root / "lock")}
        (root / "settings.json").write_text(json.dumps(lock))
        (root / "on").write_text("")
        self.codes(0, 1)

    def codes(self, deliver: int, check: int) -> None:
        (self.root / "deliver.code").write_text(str(deliver))
        (self.root / "last-reply.code").write_text(str(check))

    def run(self, line: str, same: bool = False) -> list[str]:
        """One alarm run after one watch look (or the same look again)."""
        self.looks += not same
        (self.root / alarm.LINE).write_text(f"{line} {self.looks}")
        root = self.root
        alarm.run(root, root / "window.py", root / "settings.json", root / "on")
        return self.calls()

    def twice(self, line: str) -> list[str]:
        self.run(line)
        return self.run(line)

    def calls(self) -> list[str]:
        calls = self.root / "calls"
        return calls.read_text().split() if calls.exists() else []


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.mark.parametrize("back", ["QUIET No parts", "WORKING Waiting for"])
def test_once_per_outage_then_armed_again(box: Box, back: str) -> None:
    line = quiet_line(box.root)
    assert box.run(line) == []
    assert box.run(line, same=True) == []
    assert box.run(line) == ["deliver"]
    assert box.twice(line) == ["deliver"]
    assert box.run("BROKEN Cannot read x verdict line") == ["deliver"]
    assert box.twice(line) == ["deliver"]
    box.run(back)
    assert box.twice(line) == ["deliver", "deliver"]


def test_two_quiet_looks_in_a_row(box: Box) -> None:
    line = quiet_line(box.root)
    assert box.run("BROKEN The tester has trouble with a.") == []
    assert box.run(line) == []
    assert box.run("BROKEN The tester has trouble with a.") == []
    assert box.run(line) == []
    assert box.run(line) == ["deliver"]


def test_overlapping_runs_send_once(box: Box, monkeypatch) -> None:
    line = quiet_line(box.root)
    box.run(line)
    real, nested = alarm.load_settings, []

    def meanwhile(file):
        # A second run starts after this one has read the record.
        if not nested:
            nested.append(True)
            box.run(line, same=True)
        return real(file)

    monkeypatch.setattr(alarm, "load_settings", meanwhile)
    box.run(line)
    assert box.calls() == ["deliver"]


@pytest.mark.parametrize("how", [100, 101, "crash"])
def test_crash_or_timeout_never_sends_twice(box: Box, monkeypatch, how) -> None:
    line = quiet_line(box.root)
    box.run(line)
    with monkeypatch.context() as patch:
        if how == "crash":

            def die(*args, **kwargs):
                raise KeyboardInterrupt

            patch.setattr(alarm.subprocess, "run", die)
        else:
            box.codes(how, 1)
            patch.setattr(alarm, "DELIVER_WAIT", 2)
        with contextlib.suppress(KeyboardInterrupt, subprocess.TimeoutExpired):
            box.run(line)
    box.codes(0, 1)
    assert box.twice(line)[-2:] == ["last-reply", "last-reply"]
    assert box.calls().count("deliver") == (0 if how == "crash" else 1)


@pytest.mark.parametrize(
    "line",
    [
        "BROKEN The tester has trouble with a.",
        "BROKEN The tester's clock is wrong.",
        "BROKEN The tester's sign of life cannot be read: bad.",
        "BROKEN No timely verdict for a",
        "BROKEN Watch history damaged",
        "QUIET No parts waiting.",
        "WORKING Waiting for a",
    ],
)
def test_other_states_send_nothing(box: Box, line: str) -> None:
    assert box.twice(line) == []


def test_switched_off_sends_nothing(box: Box) -> None:
    (box.root / "on").unlink()
    assert box.twice(quiet_line(box.root)) == []


def test_waits_while_a_job_holds_the_chat(box: Box) -> None:
    line = quiet_line(box.root)
    with dot_lock(box.root / "lock") as fd:
        assert fd is not None
        assert box.twice(line) == []
    assert box.run(line) == ["deliver"]


@pytest.mark.parametrize("code", [1, 3, 7])
def test_nothing_pressed_is_tried_later(box: Box, code: int) -> None:
    line = quiet_line(box.root)
    box.codes(code, 1)
    box.twice(line)
    box.codes(0, 1)
    assert box.run(line) == ["deliver", "deliver"]
    assert box.run(line) == ["deliver", "deliver"]


@pytest.mark.parametrize("code", [6, 2])
def test_uncertain_is_checked_never_resent(box: Box, code: int) -> None:
    line = quiet_line(box.root)
    box.codes(code, 1)
    box.twice(line)
    assert box.run(line) == ["deliver", "last-reply"]
    assert box.run(line) == ["deliver", "last-reply", "last-reply"]
    box.codes(code, 0)
    box.run(line)
    assert box.run(line) == ["deliver", "last-reply", "last-reply", "last-reply"]


def test_fixed_sentence_only(box: Box) -> None:
    box.twice(quiet_line(box.root))
    sent = (box.root / "dot-alarm.txt").read_text()
    assert sent == (
        "Popcorn\u2019s tester has stopped answering. Please reply here so I see it.\n"
    )
    assert alarm.MARKER in sent
    source = (HERE / "dot_alarm.py").read_text()
    assert not re.search(r"https?:|token|api[_ -]?key|urllib|socket\.", source, re.I)


def test_failure_leaves_the_watch_alone(box: Box) -> None:
    line = quiet_line(box.root)
    box.codes(2, 1)
    box.twice(line)
    assert (box.root / alarm.LINE).read_text() == f"{line} 2"
    assert not (box.root / "watch.json").exists()
    for name in ("popcorn-watch.service", "popcorn-watch.timer"):
        assert "alarm" not in (HERE / name).read_text()


def test_unit(tmp_path: Path) -> None:
    unit = ConfigParser(interpolation=None, strict=False)
    unit.read(HERE / "popcorn-alarm.service")
    service = unit["Service"]
    assert service["User"] == "popcorn"
    # cua-driver is in the release folder, as door.sh sets it up.
    text = (HERE / "popcorn-alarm.service").read_text()
    (release,) = re.findall(r"^Environment=RELEASE=(.+)$", text, re.M)
    assert f"Environment=PATH={release}/bin:" in text
    assert (HERE.parent / "bin" / "cua-driver").is_file()
    assert service["ExecStart"].endswith("/opt/popcorn-watch/dot_alarm.py")
    assert int(service["TimeoutStartSec"]) > alarm.DELIVER_WAIT + alarm.CHECK_WAIT
    # The shared lock refuses some umasks: the unit's own must work.
    old = os.umask(int(service["UMask"], 8))
    try:
        with dot_lock(tmp_path / "lock") as fd:
            assert fd is not None
    finally:
        os.umask(old)
