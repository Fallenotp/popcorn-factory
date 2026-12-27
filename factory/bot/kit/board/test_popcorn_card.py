import fcntl
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CARD = Path(__file__).with_name("popcorn_card.py")
REAL_WATCH = CARD.parent / "in/job-watch/job_watch.py"

FAKE = """
import json, os, pathlib, subprocess, sys, time
here = pathlib.Path(__file__).parent
kind = pathlib.Path(__file__).stem
args = sys.argv[1:]
with (here / 'calls').open('a') as calls:
    print(json.dumps([kind, args, os.getenv('JOBCTL_JOB')]), file=calls)
rules = json.loads((here / 'rules').read_text())
code, delay, output = rules.get(kind + ':' + args[0], [int(args[0] == 'show'), 0, ''])
time.sleep(delay)
if kind == 'watch' and code == 0 and not output:
    output = (here / 'snapshot').read_text()
if kind == 'log' and args[0] == 'add' and not output:
    output = 'id-' + args[-1]
if kind == 'jobctl' and args[0] == 'check' and code == 0:
    import shlex
    code = subprocess.run(shlex.split(args[-1]), cwd=args[-3]).returncode
print(output)
sys.exit(code)
"""


class CardTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="popcorn home ; ")
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.board = self.home / "board"
        self.state = self.home / "state"
        self.state.mkdir()
        for name in ("watch", "jobctl", "log"):
            (self.home / f"{name}.py").write_text(FAKE)
        self.rules()
        self.snapshot()

    def args(self, watch=None):
        return ["--home", str(self.home),
                "--watch", str(watch or self.home / "watch.py"),
                "--jobctl", str(self.home / "jobctl.py"),
                "--log", str(self.home / "log.py")]

    def rules(self, **rules):
        (self.home / "rules").write_text(json.dumps(rules))

    def record(self, name, **data):
        job = self.state / name
        job.mkdir(exist_ok=True)
        (job / "job.json").write_text(json.dumps(data))

    def snapshot(self, *jobs, line=None):
        entries = []
        for name, state in jobs:
            if not (self.state / name).exists():
                self.record(name, runs=[{}])
            entries.append(dict(job=name, state=state, tasks=None,
                                quiet_minutes=None, blockers=[dict(cause="gate late", count=2)]))
        if line is None:
            line = f"Popcorn: {jobs[0][0]} is {jobs[0][1]}." if jobs else "Popcorn: nothing running"
        (self.home / "snapshot").write_text(json.dumps(dict(jobs=entries, line=line)))

    def run_card(self, code=0, words="", *, watch=None):
        result = subprocess.run([sys.executable, "-B", str(CARD), *self.args(watch)],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual((result.returncode, result.stderr), (code, words))
        self.assertEqual(result.stdout, "")

    def interrupt_after(self, action):
        import popcorn_card

        program = popcorn_card.program

        def run(path, args, *options):
            result = program(path, args, *options)
            if path == str(self.home / "jobctl.py") and args[0] == action:
                self.assertEqual(result.returncode, 0)
                raise RuntimeError("helper succeeded before receipt was saved")
            return result

        with patch.object(sys, "argv", [str(CARD), *self.args()]), \
                patch.object(popcorn_card, "program", side_effect=run), \
                patch("sys.stderr", new_callable=io.StringIO), \
                self.assertRaisesRegex(RuntimeError, "before receipt was saved"):
            popcorn_card.main()

    def calls(self, kind):
        return [(args, env) for key, args, env in
                map(json.loads, (self.home / "calls").read_text().splitlines())
                if key == kind]

    def test_card_colors_and_precedence(self):
        for state in ("DONE", "STOPPED", "NOT STARTED"):
            self.snapshot(("alpha", state))
            self.run_card()
        for state in ("BUILDING", "WAITING FOR DOT", "STALLED", "NEEDS A PERSON"):
            with self.subTest(state=state):
                self.snapshot(("alpha", state), ("beta", "BUILDING"),
                              line=f"Popcorn: alpha is {state}.\n")
                stuck = state in ("STALLED", "NEEDS A PERSON")
                self.run_card(int(stuck), ("" if stuck else "WARN ") +
                              f"Popcorn: alpha is {state}.\n")
        self.snapshot(("damaged", "CANNOT TELL"), ("beta", "BUILDING"))
        self.run_card(1, "Popcorn: cannot tell how damaged is doing.\n")
        self.assertEqual(self.calls("watch")[0][0], [str(self.state)])

    def test_watch_failure_and_invalid_json(self):
        self.rules(**{f"watch:{self.state}": [2, 0, "first\nsecond"]})
        self.run_card(1, "Popcorn: job_watch failed (exit 2).\n")
        self.rules(**{f"watch:{self.state}": [0, 0, "not JSON"]})
        self.run_card(1, "Popcorn: invalid job_watch output.\n")
        self.assertFalse(self.board.exists())

    def test_timeouts_and_words_before_side_effects(self):
        import popcorn_card

        with patch.object(sys, "argv", [str(CARD), *self.args()]), \
                patch.object(popcorn_card, "WATCH_SECONDS", 0.6), \
                patch.object(popcorn_card, "TOTAL_SECONDS", 1.4), \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.rules(**{f"watch:{self.state}": [0, 3, ""]})
            self.assertEqual(popcorn_card.main(), 1)
            self.assertEqual(stderr.getvalue(), "Popcorn: job_watch timed out.\n")
            stderr.seek(0)
            stderr.truncate()
            self.snapshot(("alpha", "NEEDS A PERSON"))
            self.rules(**{"log:add": [0, 3, ""]})
            actual = popcorn_card.subprocess.run

            def run(argv, **kwargs):
                if argv[2] == str(self.home / "log.py"):
                    self.assertEqual(stderr.getvalue(), "Popcorn: alpha is NEEDS A PERSON.\n")
                    self.assertLess(kwargs["timeout"], 1.4)
                return actual(argv, **kwargs)

            with patch.object(popcorn_card.subprocess, "run", side_effect=run):
                self.assertEqual(popcorn_card.main(), 1)
            self.assertEqual(stderr.getvalue(), "Popcorn: alpha is NEEDS A PERSON.\n")
            self.assertEqual(self.calls("jobctl"), [])
        self.rules()
        self.snapshot(("alpha", "DONE"))
        self.run_card()
        self.assertEqual([args[0] for args, _ in self.calls("log")], ["add", "add", "state"])
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")], ["new", "event", "check"])

    def test_stalled_record_without_runs_uses_run_zero(self):
        self.record("alpha")
        self.snapshot(("alpha", "STALLED"))
        self.run_card(1, "Popcorn: alpha is STALLED.\n")
        self.assertEqual(self.calls("log")[0][0][-1], "popcorn-alpha-0-STALLED")

    def test_log_once_per_run_and_state_closes_on_done_or_newer_healthy_run(self):
        self.snapshot(("alpha", "STALLED"), ("beta", "NEEDS A PERSON"),
                      line="Popcorn: beta is NEEDS A PERSON.")
        self.rules(**{"log:add": [3, 0, ""]})
        for _ in range(2):
            self.run_card(1, "Popcorn: beta is NEEDS A PERSON.\n")
        expected = ["add", "--kind", "failure", "--what", "Popcorn job alpha: STALLED",
                    "--where", "popcorn", "--error", "Popcorn: alpha is STALLED. (gate late: 2)",
                    "--job", "popcorn", "--key", "popcorn-alpha-1-STALLED"]
        self.assertEqual([args[-1] for args, _ in self.calls("log")],
                         ["popcorn-alpha-1-STALLED", "popcorn-beta-1-NEEDS A PERSON"])
        self.assertEqual(self.calls("log")[0][0], expected)
        self.rules()
        self.snapshot(("alpha", "BUILDING"), ("beta", "DONE"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.record("alpha", runs=[{}, {}])
        for _ in range(2):
            self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual([args[1:] for args, _ in self.calls("log")[2:]],
                         [["id-popcorn-beta-1-NEEDS A PERSON", "closed job went on"],
                          ["id-popcorn-alpha-1-STALLED", "closed job went on"]])
        self.snapshot(("alpha", "STALLED"))
        self.run_card(1, "Popcorn: alpha is STALLED.\n")
        self.assertEqual(self.calls("log")[-1][0][-1], "popcorn-alpha-2-STALLED")

    def test_tracker_lifecycle_exact_argv_and_refresh(self):
        name = "alpha-test"
        jid = "popcorn-built-alpha-test"
        folder = self.board / name
        result = folder / "result.txt"
        check = shlex.join(["/usr/bin/grep", "-qx", "DONE", str(result)])
        self.snapshot((name, "WAITING FOR DOT"), ("unseen", "DONE"))
        self.run_card(0, f"WARN Popcorn: {name} is WAITING FOR DOT.\n")
        self.assertEqual(result.read_text(), "WAITING FOR DOT\n")
        self.assertEqual(self.calls("jobctl"), [
            (["new", "--job-id", jid, "--source", "popcorn-bot", "--owner", "popcorn-dot",
              "--worker", "Dot", "--worker-provider", "openai", "--kind", "code",
              "--task", "Popcorn Factory build: alpha test", "--watch", f"agent:{result}",
              "--require-file", str(result), "--check", check, "--checkout", str(folder)], jid),
            (["event", "--job-id", jid, "--event-id", jid + "-working",
              "--status", "WORKING", "--note", "Dot is building"], jid),
        ])
        self.snapshot((name, "BUILDING"))
        self.run_card(0, f"WARN Popcorn: {name} is BUILDING.\n")
        self.assertEqual(result.read_text(), "BUILDING\n")
        inode = result.stat().st_ino
        self.run_card(0, f"WARN Popcorn: {name} is BUILDING.\n")
        self.assertNotEqual(result.stat().st_ino, inode)
        self.snapshot((name, "DONE"))
        for _ in range(2):
            self.run_card()
        self.assertEqual(result.read_text(), "DONE\n")
        self.assertEqual(self.calls("jobctl")[2:],
                         [(["check", "--job-id", jid, "--dir", str(folder), "--cmd", check], jid)])
        self.assertFalse((self.board / "unseen").exists())

    def test_done_entry_gets_a_new_folder_on_each_restart(self):
        finished = []
        for suffix in ("", "-again-2", "-again-3"):
            with self.subTest(suffix=suffix):
                folder = self.board / f"alpha{suffix}"
                result = folder / "result.txt"
                self.snapshot(("alpha", "BUILDING"))
                self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
                self.assertTrue(result.exists(), f"missing tracker folder alpha{suffix}")
                self.assertEqual(result.read_text(), "BUILDING\n")
                self.snapshot(("alpha", "DONE"))
                self.run_card()
                self.assertEqual(result.read_text(), "DONE\n")
                finished.append((result, result.stat().st_mtime_ns))
        for result, mtime in finished:
            self.assertEqual(result.stat().st_mtime_ns, mtime)
        self.assertEqual([(args[0], jid) for args, jid in self.calls("jobctl")],
                         [(action, f"popcorn-built-alpha{suffix}")
                          for suffix in ("", "-again-2", "-again-3")
                          for action in ("new", "event", "check")])

    def test_stopped_waits_for_its_repair(self):
        self.snapshot(("alpha", "BUILDING"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.record("repair", published={"repair": {"base": "alpha"}})
        self.snapshot(("alpha", "STOPPED"), ("unrelated", "DONE"), ("repair", "NOT STARTED"))
        self.run_card()
        self.assertEqual(len(self.calls("jobctl")), 2)
        result = self.board / "alpha/result.txt"
        self.snapshot(("alpha", "WAITING FOR DOT"), ("repair", "DONE"))
        self.run_card(0, "WARN Popcorn: alpha is WAITING FOR DOT.\n")
        self.snapshot(("alpha", "STOPPED"), ("repair", "DONE"))
        for _ in range(2):
            self.run_card()
        jid = "popcorn-built-alpha"
        self.assertEqual(self.calls("jobctl")[2:],
                         [(["event", "--job-id", jid, "--event-id", jid + "-replaced",
                            "--status", "CANCELLED", "--note", "replaced by its repair"], jid)])
        self.snapshot(("alpha", "BUILDING"), ("repair", "DONE"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual(result.read_text(), "WAITING FOR DOT\n")
        self.assertEqual((self.board / "alpha-again-2/result.txt").read_text(), "BUILDING\n")
        self.assertEqual([(args[0], jid) for args, jid in self.calls("jobctl")[3:]],
                         [("new", jid + "-again-2"), ("event", jid + "-again-2")])

    def test_restart_uses_show_after_new_already_succeeded(self):
        self.snapshot(("alpha", "BUILDING"))
        self.interrupt_after("new")
        self.rules(**{"jobctl:new": [1, 0, ""], "jobctl:show": [0, 0, ""]})
        for _ in range(2):
            self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")],
                         ["new", "new", "show", "event"])
        jid = "popcorn-built-alpha"
        self.assertEqual(self.calls("jobctl")[2], (["show", "--job-id", jid], jid))

    def test_restart_uses_show_after_working_already_succeeded(self):
        self.snapshot(("alpha", "BUILDING"))
        self.interrupt_after("event")
        self.rules(**{"jobctl:event": [1, 0, ""],
                      "jobctl:show": [0, 0, '{"job": {"status": "WORKING"}}']})
        for _ in range(2):
            self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")],
                         ["new", "event", "event", "show"])

    def test_restart_uses_show_after_done_already_succeeded(self):
        self.snapshot(("alpha", "BUILDING"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.snapshot(("alpha", "DONE"))
        self.interrupt_after("check")
        self.rules(**{"jobctl:check": [1, 0, ""],
                      "jobctl:show": [0, 0, '{"job": {"status": "DONE"}}']})
        result = self.board / "alpha/result.txt"
        with result.open() as finished:
            for _ in range(2):
                self.run_card()
            self.assertEqual(result.stat().st_ino, os.fstat(finished.fileno()).st_ino)
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")],
                         ["new", "event", "check", "check", "show"])

    def test_restart_uses_show_after_cancel_already_succeeded(self):
        self.snapshot(("alpha", "BUILDING"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.record("repair", published={"repair": {"base": "alpha"}})
        self.snapshot(("alpha", "STOPPED"), ("repair", "DONE"))
        self.interrupt_after("event")
        self.rules(**{"jobctl:event": [1, 0, ""],
                      "jobctl:show": [0, 0, '{"job": {"status": "CANCELLED"}}']})
        for _ in range(2):
            self.run_card()
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")],
                         ["new", "event", "event", "event", "show"])

    def test_restart_reopens_entry_when_work_resumes_before_done_is_saved(self):
        self.snapshot(("alpha", "BUILDING"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.snapshot(("alpha", "DONE"))
        self.interrupt_after("check")
        self.rules(**{"jobctl:check": [1, 0, ""],
                      "jobctl:show": [0, 0, '{"job": {"status": "DONE"}}']})
        self.snapshot(("alpha", "BUILDING"))
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual((self.board / "alpha/result.txt").read_text(), "DONE\n")
        self.assertEqual((self.board / "alpha-again-2/result.txt").read_text(), "BUILDING\n")

    def test_retries_failed_steps_and_preserves_card(self):
        self.snapshot(("alpha", "STALLED"))
        self.rules(**{"log:add": [2, 0, ""], "jobctl:new": [1, 0, ""]})
        self.run_card(1, "Popcorn: alpha is STALLED.\n")
        self.snapshot(("alpha", "DONE"))
        self.rules(**{"jobctl:event": [1, 0, ""], "log:state": [1, 0, ""],
                      "jobctl:show": [0, 0, '{"job": {"status": "NEW"}}']})
        self.run_card()
        self.rules(**{"jobctl:check": [1, 0, ""], "jobctl:show": [0, 0, "bad JSON"]})
        self.run_card()
        self.rules()
        self.run_card()
        self.run_card()
        self.assertEqual([args[0] for args, _ in self.calls("jobctl")],
                         ["new", "show", "new", "event", "show", "event", "check", "show", "check"])
        self.assertEqual([args[0] for args, _ in self.calls("log")],
                         ["add", "add", "state", "state"])

    def test_overlap_reports_only_and_state_is_replaced(self):
        self.snapshot(("alpha", "BUILDING"))
        fd = os.open(self.home, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertFalse(self.board.exists())
        self.assertEqual(self.calls("jobctl"), [])
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        receipt = self.board / "card-state.json"
        with receipt.open() as before:
            self.snapshot(("alpha", "DONE"))
            self.run_card()
            self.assertNotEqual(os.fstat(before.fileno()).st_ino, receipt.stat().st_ino)
            self.assertNotEqual(json.load(before), json.loads(receipt.read_text()))

    def test_board_links_are_not_followed(self):
        out = self.home / "outside"
        out.mkdir()
        victim = out / "victim"
        victim.write_text("keep")
        self.snapshot(("alpha", "BUILDING"))
        self.board.symlink_to(out, target_is_directory=True)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual(list(out.iterdir()), [victim])
        self.board.unlink()
        self.board.mkdir()
        (self.board / "alpha").symlink_to(out, target_is_directory=True)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual(list(out.iterdir()), [victim])
        (self.board / "alpha").unlink()
        (self.board / "alpha").mkdir()
        (self.board / "alpha/result.txt").symlink_to(victim)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(self.calls("jobctl"), [])
        receipt = self.board / "card-state.json"
        receipt.unlink(missing_ok=True)
        receipt.symlink_to(victim)
        self.run_card(0, "WARN Popcorn: alpha is BUILDING.\n")
        self.assertEqual(victim.read_text(), "keep")

    def test_real_watcher_on_made_up_records(self):
        self.record("alpha", runs=[{"go": "sent"}], published={"ids": ["part"]})
        self.record("stopped", runs=[{"stopped": True}])
        self.run_card(1, "Popcorn: alpha is STALLED, 0 of 1 parts passed.\n", watch=REAL_WATCH)
        self.record("alpha", last="DONE")
        self.run_card(watch=REAL_WATCH)
        self.assertEqual((self.board / "alpha/result.txt").read_text(), "DONE\n")


if __name__ == "__main__":
    unittest.main()
