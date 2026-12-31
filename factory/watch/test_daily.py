import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import daily

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)


def event(project: str, key: str) -> dict:
    return {
        "time": NOW.isoformat(),
        "project": project,
        "part": "abc",
        "commit": key,
        "verdict": "REFUSED",
        "limit_hit": False,
        "seconds_testing": 5,
    }


def test_daily_limit(tmp_path: Path) -> None:
    rows = [event(p, k) for p in ("popcorn", "sample") for k in ("a", "b")]
    daily.report(tmp_path, NOW, rows)
    daily.report(tmp_path, NOW, rows[::-1])
    orders = list((tmp_path / "repairs").glob("*.json"))
    assert len(orders) == 1
    assert json.loads(orders[0].read_text())["key"] == "refused|abc"
    daily.report(tmp_path, NOW + timedelta(days=1), rows)
    daily.report(tmp_path, NOW + timedelta(days=2), rows)
    assert len(list((tmp_path / "repairs").glob("*.json"))) == 2
    assert json.loads((tmp_path / "report.json").read_text())["refused"] == 4


def test_prefer_real_log(tmp_path: Path) -> None:
    row = event("sample", "a")
    raw = dict(row, seconds_testing=255)
    (tmp_path / "log").mkdir()
    (tmp_path / "log/2026-12-31.jsonl").write_text(json.dumps(raw) + "\n")
    rows = daily.combine(tmp_path, NOW, [row, event("sample", "b")])
    daily.report(tmp_path, NOW, rows)
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["judged"] == 2 and report["slowest"][0]["seconds"] == 255


def test_damaged_history_stops_order(tmp_path: Path) -> None:
    folder = tmp_path / "repairs"
    folder.mkdir()
    (folder / "2026-12-30.json").write_text("bad")
    with pytest.raises(ValueError):
        daily.report(tmp_path, NOW, [event("popcorn", "a"), event("popcorn", "b")])
    assert not (folder / "2026-12-31.json").exists()


def test_no_work(tmp_path: Path) -> None:
    daily.report(tmp_path, NOW, [])
    assert not list((tmp_path / "repairs").glob("*.json"))
    assert json.loads((tmp_path / "report.json").read_text())["judged"] == 0


def test_read_published_verdicts(
    verdict_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = daily.git(verdict_repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(daily, "refs", lambda _: (head, {}))
    rows = list(daily.published("popcorn", verdict_repo, NOW))
    assert [(row["part"], row["verdict"]) for row in rows] == [("sample-part", "PASSED")]
