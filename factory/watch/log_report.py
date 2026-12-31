"""Summarize recent tester logs without changing them."""

import json
import math
import os
import re
import stat
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from statistics import median


VERDICTS = ("PASSED", "REFUSED", "PARKED")


def nonempty_text(value):
    return value if isinstance(value, str) and value else None


def reject_constant(value):
    raise ValueError(value)


def parse(line):
    try:
        row = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
        if not isinstance(row, dict):
            return None
        stamp = nonempty_text(row.get("time"))
        project = nonempty_text(row.get("project"))
        if not stamp or datetime.fromisoformat(stamp).utcoffset() is None:
            return None
        if not project or not any(char.isalpha() for char in project):
            return None
        verdict = row.get("verdict")
        if verdict is not None and verdict not in VERDICTS:
            return None
        if type(row.get("limit_hit")) is not bool:
            return None
        part, commit, error = (nonempty_text(row.get(k)) for k in ("part", "commit", "error"))
        if not (error if verdict is None else part):
            return None
        waited, testing = (row.get(k) for k in ("seconds_waited", "seconds_testing"))
        for value in (waited, testing):
            if value is not None and (
                type(value) not in (int, float) or value < 0 or not math.isfinite(value)
            ):
                return None
    except (ValueError, OverflowError, RecursionError):
        return None
    return project, part, commit, verdict, waited, testing, row["limit_hit"], error


def day_files(folder, days):
    with os.scandir(folder) as entries:
        names = []
        for entry in entries:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl", entry.name):
                continue
            try:
                date.fromisoformat(entry.name[:-6])
            except ValueError:
                continue
            if entry.is_file(follow_symlinks=False):
                names.append(entry.name)
    return sorted(names, reverse=True)[:days]


def summarize(folder, days):
    names = day_files(folder, days)
    counts, limits, errors = Counter(), Counter(), Counter()
    refusals = defaultdict(set)
    longest = {}
    totals, durations = [], []
    skipped = 0
    for name in names:
        with open(os.path.join(folder, name), "rb") as day:
            for line in day:
                if not line.strip(b" \t\r\n"):
                    continue
                row = parse(line)
                if row is None:
                    skipped += 1
                    continue
                project, part, commit, verdict, waited, testing, limit_hit, error = row
                if verdict is not None:
                    counts[verdict] += 1
                    if waited is not None and testing is not None:
                        totals.append(waited + testing)
                if error is not None:
                    errors[project, error] += 1
                if part is None:
                    continue
                key = (project, part)
                if limit_hit:
                    limits[key] += 1
                if verdict == "REFUSED" and commit is not None:
                    refusals[key].add(commit)
                if testing is not None:
                    durations.append((-testing, project, part, commit is not None, commit or ""))
                    if testing >= 240:
                        longest[key] = max(testing, longest.get(key, 0))
    look_at = []
    for (project, part), count in sorted(limits.items()):
        times = "time" if count == 1 else "times"
        look_at.append(f"{project}: part {part} hit a limit {count} {times}")
    for (project, part), commits in sorted(refusals.items()):
        if len(commits) >= 2:
            look_at.append(f"{project}: part {part} was refused {len(commits)} times")
    for (project, error), count in sorted(errors.items()):
        if count >= 3:
            snippet = "".join(" " if unicodedata.category(c) == "Cc" else c for c in error[:120])
            look_at.append(f"{project}: the same failure came {count} times: {snippet}")
    for (project, part), seconds in sorted(longest.items()):
        look_at.append(f"{project}: part {part} took {round(seconds)} seconds to test, close to the limit of 300")
    return {
        "days": len(names),
        "judged": sum(counts.values()),
        "passed": counts["PASSED"],
        "refused": counts["REFUSED"],
        "parked": counts["PARKED"],
        "half_waited": round(median(totals), 1) if totals else None,
        "slowest": [
            {"project": project, "part": part, "seconds": round(-negative, 1)}
            for negative, project, part, _, _ in sorted(durations)[:3]
        ],
        "skipped": skipped,
        "look_at": look_at,
    }


def main(args):
    if len(args) != 2 or not re.fullmatch(r"[0-9]{1,2}", args[1]) or not 1 <= int(args[1]) <= 60:
        print("Usage: log_report.py LOG-FOLDER DAYS (1 to 60)", file=sys.stderr)
        return 2
    folder = args[0].rstrip("/") or ("/" if args[0] else "")
    try:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            raise NotADirectoryError
        report = summarize(folder, int(args[1]))
    except (OSError, ValueError):
        print("Cannot read tester logs.", file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
