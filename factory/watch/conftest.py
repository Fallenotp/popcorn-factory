"""Build a local verdict history without contacting a remote."""

import json
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def verdict_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    factory = tmp_path / "factory"
    (factory / "verdicts").mkdir(parents=True)
    (factory / "tasks.json").write_text('{"tasks": [{"id": "sample-part"}]}')
    stamp = "2026-12-31T11:00:00+00:00"
    row = {
        "task": "sample-part",
        "commit": "b" * 40,
        "verdict": "PASSED",
        "judged_at": stamp,
    }
    (factory / "verdicts/sample-part.json").write_text(json.dumps(row))
    monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
    monkeypatch.setenv("GIT_COMMITTER_DATE", stamp)
    git = ["git", "-c", "user.name=Tester", "-c", "user.email=tester@example.org"]
    subprocess.run([*git, "init", "-q", "-b", "fixture"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "factory"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "Record a verdict"], cwd=tmp_path, check=True)
    return tmp_path
