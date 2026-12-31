"""Check the door's signers setting without launching any workers."""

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


class SignersTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=HERE)))
        self.repo = self.home / "repo"
        self.state = self.home / "state"
        self.signers = self.home / "allowed signers"
        self.signers.touch()
        self.cfg = {
            key: str(self.home / key)
            for key in "gate keeper line_guard slack settings approved grokctl jobctl".split()
        }
        self.cfg.update(clone=str(self.repo), remote=str(self.repo),
                        gate_checkout=str(self.repo), line="factory/test-line", python=sys.executable)

    def write_config(self, **optional):
        (self.home / "popcorn.json").write_text(json.dumps({**self.cfg, **optional}), encoding="utf-8")

    def test_invalid_values_get_one_plain_refusal_before_startup(self):
        argv = [str(HERE / "popcorn_door.py"), "--home", str(self.home), "go", "--job", "test-build"]
        invalid = (None, True, 1, [], {}, "", os.path.relpath(self.signers),
                   str(self.home), str(self.home / "missing"))
        for value in invalid:
            with self.subTest(value=value):
                self.write_config(signers=value)
                error = io.StringIO()
                with patch.object(sys, "argv", argv), patch.object(door.Door, "go") as go, \
                     redirect_stderr(error), redirect_stdout(io.StringIO()):
                    self.assertEqual(door.main(), 2)
                go.assert_not_called()
                lines = error.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].isprintable())
                self.assertIn("signers", lines[0])

    def test_start_programs_preserves_commands_and_passes_configured_signers(self):
        cfg = self.cfg
        commit = "a" * 40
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

        signers = str(self.signers)
        cases = (({}, []), ({"signers": signers}, ["--signers", signers]))
        for optional, suffix in cases:
            with self.subTest(config=optional):
                self.write_config(**optional)
                app = door.Door(self.home, self.state, door.configuration(self.home), job)
                slot = {"number": 1, "programs": {}}
                with patch.object(door, "start", side_effect=fake_start) as start, \
                     patch.object(door, "alive", return_value=True), patch.object(door.time, "sleep"), \
                     patch.object(app, "fetch", return_value=commit), \
                     patch.object(app, "unchanged", return_value=True), patch.object(app, "progress_at", return_value={}):
                    app.start_programs({"commit": commit}, slot)
                self.assertEqual([call.args[0] for call in start.call_args_list],
                                 [keeper, person, line_guard + suffix])


if __name__ == "__main__":
    unittest.main()
