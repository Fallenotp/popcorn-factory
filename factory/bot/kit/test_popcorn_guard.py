import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
GUARD = HERE / "popcorn_guard.py"
HOOK_PYTHON = sys.executable


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="popcorn-guard-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "bot"
        (self.home / "plans").mkdir(parents=True)
        (self.home / "memory").mkdir()
        (self.home / "popcorn.json").write_text(json.dumps({"python": HOOK_PYTHON}))
        kit = self.home / "kit"
        kit.mkdir()
        self.guard = kit / GUARD.name
        shutil.copyfile(GUARD, self.guard)
        self.reference = HERE.parent / "in" / "bot_guard.py"
        (kit / "kit.json").write_text(json.dumps({"bot_guard": str(self.reference)}))

    def call(self, payload, mode="pre", script=None):
        env = {**os.environ, "POPCORN_PLANNING": getattr(self, "planning", "")}
        return subprocess.run([HOOK_PYTHON, "-I", "-B", str(script or self.guard),
                               mode, "--home", str(self.home)],
                              input=payload if isinstance(payload, str) else json.dumps(payload),
                              capture_output=True, text=True, timeout=15, env=env)

    def test_a_planning_turn_is_held_to_its_own_files_and_to_looking(self):
        door = f"{HOOK_PYTHON} {self.guard.with_name('popcorn_door.py')} --home {self.home}"
        self.rule(2, "WebSearch", query="x")
        self.rule(0, "Write", file_path=str(self.home / "plans/other-job/SPEC.md"), content="x")
        self.planning = "plans/MAP.json plans/app-notes/**"
        self.rule(0, "WebSearch", query="x")
        for name in ("plans/MAP.json", "plans/app-notes/SPEC.md", "plans/app-notes/tests/test_a.py"):
            self.rule(0, "Write", file_path=str(self.home / name), content="x")
        for name in ("plans/QUEUE.txt", "plans/other-job/SPEC.md", "plans/app-notes/../QUEUE.txt", "plans/app-notes",
                     "plans/app-notes-two/SPEC.md", "MEMORY.md", "memory/a.md", "popcorn.json"):
            with self.subTest(name):
                self.refused("Write", file_path=str(self.home / name), content="x")
        (self.home / "plans/app-notes").mkdir()
        (self.home / "plans/app-notes/way-out").symlink_to(self.home)
        self.refused("Write", file_path=str(self.home / "plans/app-notes/way-out/popcorn.json"), content="x")
        self.rule(0, "Bash", command=f"{door} check --job app-notes")
        for verb in ("publish", "ask", "go", "result", "review", "stop"):
            with self.subTest(verb):
                self.refused("Bash", command=f"{door} {verb} --job app-notes")

    def refused(self, tool, **inputs):
        run = self.call({"tool_name": tool, "tool_input": inputs})
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("planning turn may only", run.stderr)

    def rule(self, code, tool, **inputs):
        run = self.call({"tool_name": tool, "tool_input": inputs})
        self.assertEqual(run.returncode, code, run.stderr)
        if code:
            self.assertIn("Popcorn door", run.stderr)
            self.assertNotIn("Noodle", run.stderr)

    def test_write_notes_and_plans_only(self):
        (self.home / "plans/out").symlink_to(self.home)
        (self.home / "plans/leak").symlink_to(self.home / "state")
        for tool in ("Write", "Edit"):
            for file in ("plans/new-job/SPEC.md", "MEMORY.md", "memory/entry", "goals/new-job"):
                self.rule(0, tool, file_path=str(self.home / file))
            for file in ("popcorn.json", "state/x", "SOUL.md", "CLAUDE.md", ".claude/x",
                         "plans/out/CLAUDE.md", "plans/leak/x", "plans/../SOUL.md", "plans-other/x"):
                self.rule(2, tool, file_path=str(self.home / file))

    def test_only_door_shell_for_own_home(self):
        command = shlex.join([HOOK_PYTHON, str(self.guard.with_name("popcorn_door.py")),
                              "--home", str(self.home), "status"])
        self.rule(0, "Bash", command=command)
        self.rule(2, "Bash", command=command.replace(shlex.quote(HOOK_PYTHON), "/other/python", 1))
        self.rule(2, "Bash", command=command.replace(shlex.quote(str(self.home)), "/other/home", 1))
        for tail in ("; true", " && true", " --home /tmp", " --ho /tmp", " `id`", " \"$(id)\""):
            self.rule(2, "Bash", command=command + tail)
        self.rule(2, "Bash", command="git status")
        self.rule(0, "Read", file_path=str(self.home / "SPEC.md"))
        self.rule(2, "Agent", prompt="x")

    def test_skill_is_refused(self):
        self.rule(2, "Skill", skill="going-to-bed")

    def test_wait_command_and_rejected_variants(self):
        command = shlex.join([HOOK_PYTHON, str(self.guard.with_name("popcorn_door.py")),
                              "--home", str(self.home), "wait", "--job", "hello-world"])
        self.rule(0, "Bash", command=command)
        self.rule(0, "Bash", command=command + " --minutes 240")
        for tail in (" --minutes 0", " --minutes 241", " --minutes", " --other",
                     " --job other-job", " --home /tmp", "; git status"):
            self.rule(2, "Bash", command=command + tail)

    def test_video_and_resume_commands(self):
        command = shlex.join([HOOK_PYTHON, str(self.guard.with_name("popcorn_door.py")),
                              "--home", str(self.home)])
        for args in ("video --job hello-world", "resume"):
            self.rule(0, "Bash", command=f"{command} {args}")
        for args in ("video", "video --job ../other", "video --job hello-world --minutes 1",
                     "video --job hello-world; true", "resume --job hello-world", "resume --home /tmp"):
            self.rule(2, "Bash", command=f"{command} {args}")

    def test_bad_input_and_missing_guard_fail_closed(self):
        self.assertEqual(self.call("not json").returncode, 2)
        other = self.home / "popcorn_guard.py"
        shutil.copyfile(GUARD, other)
        (self.home / "kit.json").write_text('{"bot_guard": "./missing.py"}')
        self.assertEqual(self.call({"tool_name": "Read", "tool_input": {}}, script=other).returncode, 2)

    def test_stop_and_selftest(self):
        run = self.call({"last_assistant_message": "May I restart it?", "session_id": "x"}, "stop")
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("Popcorn door", run.stderr)
        self.assertNotIn("Noodle", run.stderr)
        self.assertEqual(self.call({"last_assistant_message": "Checked the plan."}, "stop").returncode, 0)
        test = self.call("", "selftest")
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)
        self.assertIn("self-test passed", test.stdout)

    def test_stop_uses_local_rules_when_mac_checks_are_absent(self):
        spec = importlib.util.spec_from_file_location("bot_guard", self.reference)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        checks = [(str(self.home / "absent.py"), "OWNER_WAIT")]
        with patch.object(guard, "ASK_CHECKS", checks):
            self.assertIsNotNone(guard.asks_owner(self.home, "Waiting on you."))
            self.assertIsNone(guard.asks_owner(self.home, "Checked the plan."))
        self.assertFalse((self.home / "failures.jsonl").exists())
