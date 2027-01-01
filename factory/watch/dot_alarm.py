"""Type one fixed sentence to Dot, once per outage, when the tester has stopped answering.

A separate unit: it only reads what the watch wrote, so it cannot stop or change the watch.
"""

import fcntl
import json
import os
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

from popcorn_settings import SETTINGS_ENV, dot_lock, load_settings

STATE = Path("/var/lib/popcorn-watch")
SWITCH = Path("/opt/popcorn-watch/dot-alarm.on")  # no file, no alarm
BROWSER = Path("/var/lib/popcorn-chrome")
WINDOW = BROWSER / "release/helper/slack_window.py"
SETTINGS = BROWSER / "state/helper-settings.json"
LINE = "tester-now.txt"
QUIET_TESTER = "BROKEN The tester has been quiet for "
# A curly apostrophe: the sender refuses a straight one.
TEXT = "Popcorn\u2019s tester has stopped answering. Please reply here so I see it."
MARKER = "tester has stopped answering"
DELIVER_WAIT, CHECK_WAIT = 360, 150
NOT_PRESSED = (1, 3, 7)  # slack_window.py: refused, box busy, signed out. UNSEEN is 6.


def run(root: Path, window: Path, settings: Path, switch: Path) -> None:
    # One alarm run at a time: everything below is read inside this lock.
    with open(root / "dot-alarm.lock", "w") as own:
        try:
            fcntl.flock(own, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        _look(root, window, settings, switch)


def _look(root: Path, window: Path, settings: Path, switch: Path) -> None:
    if not switch.exists():
        return
    line = (root / LINE).read_text()
    record = root / "dot-alarm.json"
    if line.startswith(("QUIET", "WORKING")):
        record.unlink(missing_ok=True)
        return
    last = json.loads(record.read_text()) if record.exists() else {}

    def save(entry: dict) -> None:
        tmp = record.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry))
        os.replace(tmp, record)

    if not line.startswith(QUIET_TESTER):
        if last:
            save({**last, "quiet": 0})
        return
    # Two quiet looks in a row. A look is one line: it carries its own time.
    if line != last.get("line"):
        last.update(line=line, quiet=min(last.get("quiet", 0) + 1, 2))
        save(last)
    if last["quiet"] < 2 or last.get("sent"):
        return
    file, values = load_settings(settings)
    message = root / "dot-alarm.txt"
    with dot_lock(Path(values["lock_dir"])) as fd:
        if fd is None:
            return  # a job is using the chat: a later run

        def call(wait: int, *words: str) -> subprocess.CompletedProcess:
            # Output is captured and never printed: it can hold chat text.
            return subprocess.run(
                [sys.executable, str(window), *words],
                env={**os.environ, SETTINGS_ENV: str(file)},
                capture_output=True,
                text=True,
                timeout=wait,
                pass_fds=(fd,),
            )

        if "at" in last:  # unsure whether it went: only look, never type again
            looked = call(
                CHECK_WAIT,
                "last-reply",
                "--after",
                last["at"],
                "--message",
                str(message),
            )
            if looked.returncode == 0:
                save({**last, "sent": True})
            print("dot alarm: checked the chat, exit", looked.returncode)
            return
        message.write_text(TEXT + "\n")
        at = time.time()
        save({**last, "at": str(at)})  # before the press: a crash must never lead to a resend
        done = call(DELIVER_WAIT, "deliver", str(message), MARKER)
        if done.returncode == 0:
            save({**last, "sent": True})
        elif done.returncode in NOT_PRESSED:
            save(last)
        elif done.returncode == 6:
            with suppress(ValueError, KeyError, TypeError):
                unseen = float(json.loads(done.stdout)["unseen_at"])
                save({**last, "at": str(unseen)})
        print("dot alarm: send, exit", done.returncode)


if __name__ == "__main__":
    run(STATE, WINDOW, SETTINGS, SWITCH)
