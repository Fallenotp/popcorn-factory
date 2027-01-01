"""Read the two Popcorn verdict lines and, when connected, the tester snapshot."""

import json
import os
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import alive_words
import keeper
from read_alive import read_alive

STATE = Path("/var/lib/popcorn-watch")
def parse_projects(text: str) -> dict[str, Path] | None:
    """Read "name=/folder ..." pairs; None means the setting is wrong."""
    pairs = [part.partition("=") for part in text.split()]
    repos = {name: Path(folder) for name, _, folder in pairs}
    good = all(name and folder.startswith("/") for name, _, folder in pairs)
    return repos if pairs and good and len(repos) == len(pairs) else None


# Set in a systemd drop-in, see projects.conf.example.
REPOS = parse_projects(
    os.environ.get(
        "POPCORN_PROJECTS",
        "popcorn=/var/lib/popcorn/projects/popcorn sample=/var/lib/popcorn/projects/sample",
    )
)
LINE = "refs/heads/factory/popcorn-line"
PREFIX = "refs/heads/dot/"


def write(path: Path, text: str) -> None:
    stage = path.with_suffix(path.suffix + ".next")
    stage.write_text(text + "\n", encoding="utf-8")
    stage.replace(path)


def git(repo: Path, *args: str, batch: str | None = None) -> str:
    return subprocess.run(
        ["git", "-C", repo, *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=35,
        input=batch,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1"),
    ).stdout


def refs(repo: Path) -> tuple[str, dict[str, str]]:
    rows = git(repo, "ls-remote", "--refs", "origin", LINE, PREFIX + "*")
    tips = {ref: sha for sha, ref in (r.split("\t") for r in rows.splitlines())}
    head = tips.pop(LINE)
    if not keeper.SHA.fullmatch(head):
        raise ValueError("bad line")
    try:
        git(repo, "cat-file", "-e", head + "^{commit}")
    except subprocess.CalledProcessError:
        git(
            repo,
            "fetch",
            "--no-write-fetch-head",
            "--no-tags",
            "--refmap=",
            "--no-auto-maintenance",
            "origin",
            LINE,
        )
        git(repo, "cat-file", "-e", head + "^{commit}")
    return head, {ref.removeprefix(PREFIX): sha for ref, sha in tips.items()}


def pending(name: str, tip: str, row: dict | None) -> bool:
    if row is None:
        return True
    try:
        verdict = keeper._verdict(json.dumps(row), "verdict", name)
    except keeper.BadFacts as exc:
        raise ValueError("invalid verdict") from exc
    return (
        verdict["verdict"] != "PARKED"
        and verdict["commit"] != tip
        and tip not in verdict["refused_after_pass"]
    )


def unjudged(repo: Path) -> dict[str, str]:
    head, tips = refs(repo)
    git(repo, "cat-file", "-e", f"{head}:factory/tasks.json")
    parts = [n for n in tips if keeper.judged_name(n) and n != "_assembly"]
    queries = "".join(f"{head}:factory/verdicts/{name}.json\n" for name in parts)
    data = git(repo, "cat-file", "--batch", batch=queries).encode()
    waiting = {}
    for name in parts:
        header, _, data = data.partition(b"\n")
        row = None
        if not header.endswith(b" missing"):
            oid, kind, size = header.split()
            length = int(size)
            if kind != b"blob" or data[length : length + 1] != b"\n":
                raise ValueError("invalid verdict object")
            row = json.loads(data[:length])
            data = data[length + 1 :]
        if pending(name, tips[name], row):
            waiting[name] = tips[name]
    return waiting


def describe(
    alive: Path | None, waiting: dict[str, str], seen: dict[str, str], now: datetime
) -> str:
    keys = {f"{name}@{tip}": name for name, tip in waiting.items()}
    source = "GitHub verdicts only, tester heartbeat unavailable"
    if alive is not None:
        words, error = alive_words.describe(alive, now)
        if error:
            return "BROKEN " + words
        projects = read_alive(alive)["projects"]
        if set(projects) != set(REPOS):
            return "BROKEN Tester project list changed"
        for name, row in projects.items():
            if row["last_good_look"] > now + timedelta(minutes=1):
                return f"BROKEN {name} look is in the future"
            if row["waiting_parts"] and not any(k.startswith(name + "/") for k in keys):
                keys[name] = name + " (tester busy, part unnamed)"
        source = "Tester answered, all projects checked"
    for key in seen.keys() - keys.keys():
        del seen[key]
    for key in keys:
        seen.setdefault(key, now.isoformat())
    if not keys:
        return f"QUIET No parts waiting. {source}."
    oldest = min(keys, key=seen.__getitem__)
    since = datetime.fromisoformat(seen[oldest])
    age = (now - since).total_seconds()
    detail = f"{keys[oldest]} since {since.isoformat()}. {source}."
    if age < 0 or age > keeper.GATE_WAIT:
        return "BROKEN No timely verdict for " + detail
    return "WORKING Waiting for " + detail


@dataclass
class State:
    seen: dict[str, str] = field(default_factory=dict)
    failures: int = 0
    heartbeat: bool = False


def record(root: Path, now: datetime, line: str, state: State) -> None:
    previous = state.failures
    broken = line.startswith("BROKEN")
    failures = min(previous + 1, 2) if broken else 0
    line = " ".join(line.splitlines()) + " Checked " + now.isoformat()
    write(root / "tester-now.txt", line)
    if failures == 2 and previous == 1:
        event = {"at": now.isoformat(), "needs_a_person": [line]}
        write(root / "keeper-log.jsonl", json.dumps(event))
        if keeper.wait_for_person(root) != 3:
            raise RuntimeError("person alarm did not fire")
    elif previous == 2 and not broken:
        write(root / "keeper-log.jsonl", json.dumps({"at": now.isoformat()}))
        print("RECOVERED", line, flush=True)
    state.failures = failures
    write(root / "watch.json", json.dumps(asdict(state)))


def look(root: Path, now: datetime, repos: dict[str, Path] | None) -> None:
    path = root / "watch.json"
    try:
        state = State(**json.loads(path.read_text())) if path.exists() else State()
        if state.failures not in (0, 1, 2) or type(state.heartbeat) is not bool:
            raise ValueError("invalid state")
        if not isinstance(state.seen, dict) or any(
            datetime.fromisoformat(t).tzinfo is None for t in state.seen.values()
        ):
            raise ValueError("invalid waiting time")
    except (ValueError, TypeError):
        record(root, now, "BROKEN Watch history damaged", State())
        return
    if repos is None:
        record(root, now, "BROKEN The project setting is wrong", state)
        return
    alive = root / "alive.json"
    state.heartbeat |= os.path.lexists(alive)
    waiting = {}
    try:
        for name, repo in repos.items():
            for part, tip in unjudged(repo).items():
                waiting[f"{name}/{part}"] = tip
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        record(root, now, f"BROKEN Cannot read {name} verdict line", state)
        return
    try:
        line = describe(alive if state.heartbeat else None, waiting, state.seen, now)
    except (OSError, ValueError, OverflowError):
        line = "BROKEN Cannot read tester heartbeat"
    record(root, now, line, state)


if __name__ == "__main__":
    look(STATE, datetime.now(UTC), REPOS)
