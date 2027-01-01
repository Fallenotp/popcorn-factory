"""Collect the last 24 hours and queue at most one repair per UTC day."""

import json
import tempfile
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import keeper
import log_report
import next_fix
from tester_watch import REPOS, STATE, git, refs, write

DAY = timedelta(days=1)


def published(project: str, repo: Path, now: datetime) -> Iterator[dict]:
    head, _ = refs(repo)
    changes = git(
        repo,
        "log",
        "--first-parent",
        "--format=@%H %cI",
        "--name-only",
        "--since=" + (now - DAY).isoformat(),
        head,
        "--",
        "factory/verdicts/",
    )
    for line in changes.splitlines():
        if line.startswith("@"):
            sha, stamp = line[1:].split()
        elif line.startswith("factory/verdicts/") and line.endswith(".json"):
            part = Path(line).stem
            if not keeper.judged_name(part):
                continue
            raw = git(repo, "show", f"{sha}:{line}")
            if part == "_assembly":
                row = json.loads(raw)
                if row["status"] not in log_report.VERDICTS:
                    continue
                word, commit = row["status"], row.get("commit")
            else:
                row = keeper._verdict(raw, line, part)
                word, commit = row["verdict"], row["commit"]
                if row["refused_after_pass"]:
                    word, commit = "REFUSED", row["refused_after_pass"][-1]
            yield {
                "time": stamp,
                "project": project,
                "part": part,
                "commit": commit,
                "verdict": word,
                "limit_hit": False,
                "source": "published verdict",
            }


def combine(root: Path, now: datetime, history: Iterable[dict]) -> list[dict]:
    def identity(row: dict) -> tuple:
        return tuple(row.get(k) for k in ("project", "part", "commit", "verdict"))

    rows = []
    for day in (now - DAY, now):
        path = root / "log" / f"{day.date()}.jsonl"
        if path.exists():
            for raw in path.read_bytes().splitlines():
                if not log_report.parse(raw):
                    raise ValueError("invalid tester log row")
                row = json.loads(raw)
                if now - DAY < datetime.fromisoformat(row["time"]) <= now:
                    rows.append(row)
    logged = {identity(r) for r in rows}
    rows.extend(
        row
        for row in history
        if identity(row) not in logged
        and now - DAY < datetime.fromisoformat(row["time"]) <= now
    )
    return rows


def report(root: Path, now: datetime, rows: list[dict]) -> None:
    if REPOS is None:
        said = {"error": "BROKEN The project setting is wrong"}
        write(root / "report.json", json.dumps(said | {"until": now.isoformat()}))
        return
    lines = "\n".join(json.dumps(r) for r in rows)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        write(Path(directory) / f"{now.date()}.jsonl", lines)
        summary = log_report.summarize(directory, 1)
    if summary["skipped"]:
        raise ValueError("incomplete daily log")
    summary["until"] = now.isoformat()
    summary["published_rows"] = sum("source" in row for row in rows)
    write(root / "daily.jsonl", lines)
    write(root / "report.json", json.dumps(summary))
    orders = root / "repairs"
    orders.mkdir(exist_ok=True)
    today = orders / f"{now.date()}.json"
    if today.exists():
        return
    history = [json.loads(path.read_text()) for path in orders.glob("*.json")]
    for project in REPOS:
        done = "\n".join(json.dumps(r) for r in history if r["project"] == project)
        seen, blocked = next_fix.history(done, now)
        choice = next_fix.pick(summary["look_at"], project, seen, blocked)
        if choice["key"]:
            choice.update(project=project, time=now.isoformat())
            with today.open("x") as output:
                print(json.dumps(choice), file=output)
            return


if __name__ == "__main__":
    now = datetime.now(UTC)
    history = (
        row for name, repo in (REPOS or {}).items() for row in published(name, repo, now)
    )
    report(STATE, now, combine(STATE, now, history))
