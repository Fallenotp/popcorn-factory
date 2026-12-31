"""Describe the tester's sign of life without changing it."""

import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_alive import read_alive  # noqa: E402


def display_name(name):
    return "".join(
        " " if unicodedata.category(char) == "Cc"
        else "?" if unicodedata.category(char) == "Cs"
        else char
        for char in name
    )


def describe(path, now):
    try:
        alive = read_alive(path)
    except ValueError as error:
        return f"The tester's sign of life cannot be read: {error}.", 1

    age = now - alive["time"]
    if age > timedelta(seconds=180):
        return f"The tester has been quiet for {age // timedelta(minutes=1)} minutes.", 1
    if age < timedelta(seconds=-60):
        return "The tester's clock is wrong.", 1

    projects = alive["projects"]
    trouble = [
        display_name(name)
        for name, project in sorted(projects.items())
        if project["last_error"] is not None
        or project["last_good_look"] is None
        or now - project["last_good_look"] > timedelta(seconds=600)
    ]
    if trouble:
        names = trouble[0] if len(trouble) == 1 else ", ".join(trouble[:-1]) + " and " + trouble[-1]
        return f"The tester has trouble with {names}.", 1

    waiting = sum(project["waiting_parts"] for project in projects.values())
    if waiting == 1:
        return "The tester is working: 1 part waits.", 0
    if waiting:
        return f"The tester is working: {waiting} parts wait.", 0
    return "The tester is awake and nothing waits.", 0


def main(args):
    try:
        path, timestamp = args
        now = datetime.fromisoformat(timestamp)
        if now.utcoffset() is None:
            raise ValueError
    except ValueError:
        print("Usage: alive_words.py ALIVE-FILE NOW (with a time zone)", file=sys.stderr)
        return 2

    sentence, code = describe(path, now)
    sys.stdout.buffer.write((sentence + "\n").encode("utf-8"))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
