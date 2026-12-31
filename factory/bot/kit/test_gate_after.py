"""Check the door's gate-after setting without launching any workers."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("popcorn_door", HERE / "popcorn_door.py")
door = importlib.util.module_from_spec(spec)
spec.loader.exec_module(door)


class GateAfterTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=HERE)))
        self.repo = self.home / "repo"
        self.state = self.home / "state"
        self.cfg = {
            key: str(self.home / key)
            for key in "gate keeper line_guard slack settings approved grokctl jobctl".split()
        }
        self.cfg.update(clone=str(self.repo), remote=str(self.repo),
                        gate_checkout=str(self.repo), line="factory/test-line", python=sys.executable)
        self.enterContext(patch.dict(os.environ, {
            "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }))

    def write_config(self, **optional):
        (self.home / "popcorn.json").write_text(json.dumps({**self.cfg, **optional}), encoding="utf-8")

    def test_invalid_values_get_one_plain_refusal(self):
        for value in (-1, True, False, 1.0, 1.5, "30", "/30", None, [], {}):
            with self.subTest(value=value):
                self.write_config(gate_after=value)
                error = io.StringIO()
                with patch.object(sys, "argv", [str(HERE / "popcorn_door.py"), "--home", str(self.home), "status"]), \
                     redirect_stderr(error), redirect_stdout(io.StringIO()):
                    self.assertEqual(door.main(), 2)
                lines = error.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].isprintable())
                self.assertIn("gate_after", lines[0])

    def test_start_programs_preserves_commands_and_passes_configured_seconds(self):
        cfg = self.cfg
        door.git(self.home, "init", "-q", "--template=", "-b", cfg["line"], cfg["clone"])
        door.git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "test plan", "--allow-empty")
        commit = door.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.state.mkdir()
        job = "test-build"
        keeper_state = str(self.state / job / "1-keeper-state")
        keeper = [cfg["python"], cfg["keeper"], "--repo", cfg["gate_checkout"], "--state", keeper_state,
                  "--settings", cfg["settings"], "--line", cfg["line"], "--send", "--loop", "60",
                  "--run-gate", cfg["gate"]]
        person = [cfg["python"], cfg["keeper"], "--state", keeper_state, "--wait-for-person"]
        line_guard = [cfg["python"], cfg["line_guard"], "check", "--checkout", cfg["gate_checkout"],
                      "--approved", cfg["approved"], "--line", cfg["line"], "--loop", "60", "--since", commit]

        def fake_start(command, log, python):
            process = {"log": str(log)}
            door.sidecar(process, "ready").touch()
            return nullcontext(process)

        cases = (({}, []), ({"gate_after": 0}, ["--gate-after", "0"]), ({"gate_after": 30}, ["--gate-after", "30"]))
        for optional, suffix in cases:
            with self.subTest(config=optional):
                self.write_config(**optional)
                app = door.Door(self.home, self.state, door.configuration(self.home), job)
                slot = {"number": 1, "programs": {}}
                with patch.object(door, "start", side_effect=fake_start) as start, \
                     patch.object(door, "alive", return_value=True), patch.object(door.time, "sleep"), \
                     patch.object(app, "unchanged", return_value=True), patch.object(app, "progress_at", return_value={}):
                    app.start_programs({"commit": commit}, slot)
                self.assertEqual([call.args[0] for call in start.call_args_list],
                                 [keeper + suffix, person, line_guard])


if __name__ == "__main__":
    unittest.main()
