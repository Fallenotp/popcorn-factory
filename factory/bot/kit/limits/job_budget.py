"""Report whether any job budget limit has been exceeded."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import math
import os
import stat
import sys
import time


LIMITS = {"minutes": (1, 1440), "refusals": (0, 100), "reminders": (0, 100)}


@contextmanager
def regular_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Input must be a regular file.")
        yield stream


def read_budget(path):
    with regular_file(path) as stream:
        budget = json.loads(stream.read().decode("utf-8"))
    if not isinstance(budget, dict) or budget.keys() != LIMITS.keys():
        raise ValueError("Invalid budget.")
    for key, (low, high) in LIMITS.items():
        if type(budget[key]) is not int or not low <= budget[key] <= high:
            raise ValueError("Invalid budget limit.")
    return budget


def count_log(stream, now):
    first = None
    previous = refusals = reminders = 0
    for raw in stream:
        try:
            line = raw.decode("utf-8")
            if not line.strip():
                continue
            record = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if not raw.endswith(b"\n"):
                break
            raise
        if not isinstance(record, dict) or not isinstance(record.get("at"), str):
            raise ValueError("Invalid log record.")
        stamp = datetime.fromisoformat(record["at"])
        if stamp.utcoffset() is None:
            raise ValueError("Log time needs a zone.")
        if first is None:
            first = stamp.timestamp()
        if "refused" in record:
            count = record["refused"]
            if type(count) is not int or count < 0:
                raise ValueError("Invalid refusal count.")
            refusals += count > previous
            previous = count
        reminders += "rule" in record
    minutes = 0 if first is None else int(max(0, now - first) / 60)
    return {"minutes": minutes, "refusals": refusals, "reminders": reminders}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments.\n")


def main():
    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("budget")
    parser.add_argument("log")
    parser.add_argument("--now", type=float)
    args = parser.parse_args()
    now = time.time() if args.now is None else args.now
    try:
        if not math.isfinite(now):
            raise ValueError("Time must be finite.")
        budget = read_budget(args.budget)
        try:
            with regular_file(args.log) as stream:
                used = count_log(stream, now)
        except FileNotFoundError:
            used = dict.fromkeys(LIMITS, 0)
    except (OSError, ValueError, OverflowError, RecursionError):
        print("Invalid budget, log, or time.", file=sys.stderr)
        return 2
    why = [
        f"{key.capitalize()} used is {used[key]}, more than the limit of {budget[key]}."
        for key in LIMITS if used[key] > budget[key]
    ]
    print(json.dumps({"spent": bool(why), "why": why, "used": used}))
    return 3 if why else 0


if __name__ == "__main__":
    sys.exit(main())
