import json
import runpy
import shutil
import subprocess
import sys
from configparser import ConfigParser
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import daily
import tester_watch as watch

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
TIP = "a" * 40


def snapshot(path: Path, *, age: int = 0, error: str | None = None) -> Path:
    stamp = (NOW - timedelta(seconds=age)).isoformat()
    row = {"last_good_look": stamp, "waiting_parts": 0, "last_error": error}
    path.write_text(
        json.dumps({"time": stamp, "projects": dict.fromkeys(watch.REPOS, row)})
    )
    return path


def test_states(tmp_path: Path) -> None:
    alive = snapshot(tmp_path / "alive.json")
    seen = {}
    quiet = watch.describe(alive, {}, seen, NOW)
    assert quiet.startswith("QUIET")
    waiting = {"sample/sample-foundation": TIP}
    working = watch.describe(alive, waiting, seen, NOW)
    assert working.startswith("WORKING") and "sample-foundation" in working
    assert NOW.isoformat() in working
    late = watch.describe(None, waiting, seen, NOW + timedelta(minutes=13))
    assert late.startswith("BROKEN") and "sample-foundation" in late
    fallback = watch.describe(None, {}, seen, NOW)
    assert fallback.startswith("QUIET No parts waiting.")
    assert "heartbeat unavailable" in fallback
    assert not seen
    print(quiet, working, late, sep="\n")


@pytest.mark.parametrize("age,error", [(181, None), (-61, None), (0, "failed")])
def test_bad_heartbeat(tmp_path: Path, age: int, error: str | None) -> None:
    alive = snapshot(tmp_path / "alive.json", age=age, error=error)
    assert watch.describe(alive, {}, {}, NOW).startswith("BROKEN")


def test_missing_project_or_bad_file(tmp_path: Path) -> None:
    alive = snapshot(tmp_path / "alive.json")
    data = json.loads(alive.read_text())
    del data["projects"]["sample"]
    alive.write_text(json.dumps(data))
    assert watch.describe(alive, {}, {}, NOW).startswith("BROKEN")
    alive.write_text("not json")
    assert watch.describe(alive, {}, {}, NOW).startswith("BROKEN")


def test_no_answer_and_alarm(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    repo = tmp_path / "wrong-address"
    for bad in (True, False, True, True, True, False, False):
        if bad:
            watch.look(tmp_path, NOW, {"popcorn": repo})
        else:
            watch.look(tmp_path, NOW, {})
        line = (tmp_path / "tester-now.txt").read_text()
        assert len(line.splitlines()) == 1
        assert line.startswith("BROKEN" if bad else "QUIET")
    events = capsys.readouterr().out
    assert events.count("needs a person:") == 1
    assert events.count("RECOVERED") == 1
    print(events)


def test_matching_verdict() -> None:
    row = {
        "task": "abc",
        "commit": TIP,
        "verdict": "PASSED",
        "judged_at": NOW.isoformat(),
    }
    assert not watch.pending("abc", TIP, row)
    assert watch.pending("abc", "b" * 40, row)
    assert watch.pending("abc", TIP, None)
    row["refused_after_pass"] = ["b" * 40]
    assert not watch.pending("abc", "b" * 40, row)
    row["verdict"] = "PARKED"
    assert not watch.pending("abc", "c" * 40, row)
    with pytest.raises(ValueError):
        watch.pending("abc", TIP, {"commit": TIP})


def test_lost_heartbeat_is_not_a_mode_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "unjudged", lambda repo: {})
    alive = snapshot(tmp_path / "alive.json")
    watch.look(tmp_path, NOW, watch.REPOS)
    alive.unlink()
    watch.look(tmp_path, NOW + timedelta(minutes=5), watch.REPOS)
    assert (tmp_path / "tester-now.txt").read_text().startswith("BROKEN")


def test_wrong_address(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    address = (tmp_path / "unavailable.git").as_uri()
    subprocess.run(
        ["git", "-C", tmp_path, "remote", "add", "origin", address], check=True
    )
    watch.look(tmp_path, NOW, {"popcorn": tmp_path})
    line = (tmp_path / "tester-now.txt").read_text()
    assert line.startswith("BROKEN")
    print(line.strip())


def test_malformed_state_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "watch.json").write_text("damaged")
    watch.look(tmp_path, NOW, {})
    assert (tmp_path / "tester-now.txt").read_text().startswith("BROKEN")


def test_real_verdict_tree(
    verdict_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = watch.git(verdict_repo, "rev-parse", "HEAD").strip()
    tips = {"sample-part": "b" * 40}
    monkeypatch.setattr(watch, "refs", lambda _: (head, tips))
    assert watch.unjudged(verdict_repo) == {}
    tips["sample-part"] = TIP
    assert watch.unjudged(verdict_repo) == {"sample-part": TIP}


def test_project_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    here = Path(watch.__file__).parent
    two = set(watch.REPOS)
    conf = ConfigParser(interpolation=None)
    conf.read(here / "projects.conf.example")
    name, value = conf["Service"]["Environment"].strip('"').split("=", 1)
    monkeypatch.setenv(name, value)
    repos = runpy.run_path(watch.__file__)["REPOS"]
    assert repos == dict(
        (pair.split("=")[0], Path(pair.split("=")[1]))
        for pair in value.split()
    )
    assert set(repos) == two | {"third"}
    for unit in ("watch", "daily"):
        base = ConfigParser(interpolation=None)
        base.read(here / f"popcorn-{unit}.service")
        writable = base["Service"]["ReadWritePaths"].split()
        writable += conf["Service"]["ReadWritePaths"].split()
        assert {f"{p}/.git/objects" for p in repos.values()} == set(writable)
    alive = snapshot(tmp_path / "alive.json")
    monkeypatch.setattr(watch, "REPOS", repos)
    assert watch.describe(alive, {}, {}, NOW) == (
        "BROKEN Tester project list changed"
    )
    alive = snapshot(alive)
    waiting = {repos["third"]: {"part": TIP}}
    monkeypatch.setattr(watch, "unjudged", lambda repo: waiting.get(repo, {}))
    watch.look(tmp_path, NOW, repos)
    line = (tmp_path / "tester-now.txt").read_text()
    assert line.startswith("WORKING") and "third/part" in line
    monkeypatch.setattr(watch, "REPOS", {k: repos[k] for k in two})
    assert watch.describe(alive, {}, {}, NOW) == "BROKEN Tester project list changed"


BAD = ["", "  ", "a", "a=", "a=rel/path", "=/x", "a=/x a=/y", "a=/x b"]


@pytest.mark.parametrize("value", BAD)
def test_bad_project_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    value: str,
) -> None:
    monkeypatch.setenv("POPCORN_PROJECTS", value)
    repos = runpy.run_path(watch.__file__)["REPOS"]
    assert repos is None
    for _ in range(2):
        watch.look(tmp_path, NOW, repos)
    line = (tmp_path / "tester-now.txt").read_text()
    assert line == f"BROKEN The project setting is wrong Checked {NOW.isoformat()}\n"
    assert capsys.readouterr().out.count("needs a person:") == 1
    monkeypatch.setattr(daily, "REPOS", repos)
    daily.report(tmp_path, NOW, [])
    said = json.loads((tmp_path / "report.json").read_text())
    assert said["error"] == "BROKEN The project setting is wrong"


def test_real_scripts_use_the_setting(tmp_path: Path) -> None:
    here = Path(watch.__file__).parent
    run = tmp_path / "opt"
    run.mkdir()
    for folder in (here.parent / "helper", *(here.parent / "builds").glob("tester-*"), here):
        for source in folder.glob("*.py"):
            shutil.copy(source, run)
    # Only the state folder changes; the code has no option for it.
    code = (run / "tester_watch.py").read_text()
    state = tmp_path / "state"
    state.mkdir()
    code = code.replace('Path("/var/lib/popcorn-watch")', f'Path("{state}")')
    (run / "tester_watch.py").write_text(code)
    log = tmp_path / "folders"
    fake = tmp_path / "git"
    fake.write_text(
        f'#!/bin/sh\necho "$2" >> "{log}"\n'
        f'[ "$3" != ls-remote ] || printf "{TIP}\\trefs/heads/factory/popcorn-line\\n"\n'
    )
    fake.chmod(0o755)
    folders = [str(tmp_path / name) for name in ("one", "two", "three")]
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "POPCORN_PROJECTS": " ".join(f"p{i}={f}" for i, f in enumerate(folders)),
    }
    for script in ("tester_watch.py", "daily.py"):
        log.write_text("")
        subprocess.run(
            [sys.executable, "-EB", run / script], env=env, check=True, timeout=30
        )
        assert set(log.read_text().split()) == set(folders)
    assert (state / "tester-now.txt").read_text().startswith("QUIET")
