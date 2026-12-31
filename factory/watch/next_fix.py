"""Choose one repair from a tester report without changing the inputs."""

import json
import os
import re
import stat
import sys
import unicodedata
from datetime import datetime, timedelta


MAX_BYTES = 1_000_000
COOLDOWN = timedelta(days=8)
NUMBER = r"[1-9][0-9]{0,8}"
FORMS = (
    ("failure", rf"the same failure came ({NUMBER}) times: (.+)", 1, 2,
     "Find the first cause of this failure and mend it there. "
     "A test must show the failure before the repair and pass after it."),
    ("limit", rf"part (.+) hit a limit ({NUMBER}(?= times$)|1(?= time$)) times?", 2, 1,
     "Find out what this part uses too much of. Mend the part. Do not raise the limit."),
    ("slow", rf"part (.+) took ({NUMBER}) seconds to test, close to the limit of 300", 2, 1,
     "Make this test finish well under the limit. Do not drop or weaken a test and do not raise the limit."),
    ("refused", rf"part (.+) was refused ({NUMBER}) times", 2, 1,
     "Read why it was refused each time. Mend the plan or the instructions if they misled the builder. "
     "Do not weaken a test."),
)


def read_text(path, *, missing_ok=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if missing_ok:
            return ""
        raise
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("invalid input file")
        data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("input file too large")
    return data.decode("utf-8")


def reject_constant(_value):
    raise ValueError("invalid JSON constant")


def read_json(text):
    return json.loads(text, parse_constant=reject_constant)


def zoned_time(text):
    if not isinstance(text, str):
        raise ValueError("invalid time")
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise ValueError("missing time zone")
    return value


def history(text, now):
    seen, blocked = set(), set()
    for line in text.split("\n"):
        if not line.strip(" \t\r"):
            continue
        row = read_json(line)
        if not isinstance(row, dict) or not isinstance(row.get("key"), str):
            raise ValueError("invalid history record")
        when = zoned_time(row.get("time"))
        key = row["key"]
        seen.add(key)
        if now - when < COOLDOWN:
            blocked.add(key)
    return seen, blocked


def pick(sentences, project, seen, blocked):
    best = None
    waiting = unknown = 0
    for index, sentence in enumerate(sentences):
        if not isinstance(sentence, str):
            unknown += 1
            continue
        owner, separator, body = sentence.partition(": ")
        if not separator:
            unknown += 1
            continue
        if owner != project:
            continue
        for priority, (kind, pattern, number, subject, advice) in enumerate(FORMS):
            match = re.fullmatch(pattern, body, re.DOTALL)
            if match is None:
                continue
            key = kind + "|" + match[subject]
            if key not in blocked:
                waiting += 1
                rank = priority, -int(match[number]), key, index
                if best is None or rank < best[0]:
                    best = rank, sentence, advice
            break
        else:
            unknown += 1

    if best is None:
        return dict(key=None, again=False, sentence=None, order=None, left=0, unknown=unknown)
    (_, _, key, _), sentence, advice = best
    sentence = "".join(" " if unicodedata.category(char) == "Cc" else char for char in sentence)
    again = key in seen
    lines = [f"Repair wanted: {sentence}."]
    if again:
        lines.append("This was tried before and came back. Find out why the last repair did not hold.")
    lines.append(advice)
    return dict(key=key, again=again, sentence=sentence, order="\n".join(lines), left=waiting - 1, unknown=unknown)


def main(args):
    try:
        if len(args) != 4 or not all(args):
            raise ValueError("expected four nonempty arguments")
        report_path, done_path, project, now_text = args
        now = zoned_time(now_text)
        report = read_json(read_text(report_path))
        if not isinstance(report, dict) or not isinstance(report.get("look_at"), list):
            raise ValueError("invalid report")
        seen, blocked = history(read_text(done_path, missing_ok=True), now)
        result = pick(report["look_at"], project, seen, blocked)
    except (OSError, ValueError, RecursionError):
        print("Cannot choose a repair: invalid arguments or input file.", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
