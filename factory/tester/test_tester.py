"""Run the original gate tests and exercise the Linux path with local Git and a fake wall."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import gate
import in_wall
import test_gate
import wall_tools

ROOT = Path(__file__).resolve().parent


def make_signing_key(path: Path) -> Path:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
                   check=True, capture_output=True)
    return path


class LinuxGateTest(unittest.TestCase):
    def setUp(self):
        self.repo = test_gate.GateTest()
        self.repo.setUp()
        self.addCleanup(self.repo.tearDown)
        linux = patch.object(gate, "LINUX", True, create=True)
        linux.start()
        self.addCleanup(linux.stop)
        self.key = make_signing_key(self.repo.work.parent / "signing-key")
        signing = patch.object(gate, "SIGNING_KEY", self.key, create=True)
        signing.start()
        self.addCleanup(signing.stop)
        self.line = test_gate.LINE
        passed = patch.object(gate, "PASSED", self.repo.work.parent / "passed", create=True)
        passed.start()
        self.addCleanup(passed.stop)
        self.repo.push_branch("dot/hello", {
            "app/hello.py": "def hi(): return 'hi'\n",
            "app/tests/test_hello.py": test_gate.GOOD_TEST,
        })

    def poll(self, maximum=None):
        return gate.poll(self.repo.work, self.line, maximum)

    def poll_report(self, maximum=1):
        output = io.StringIO()
        with redirect_stdout(output):
            code = gate.main(["poll", "--repo", str(self.repo.work), "--line", self.line,
                              "--max", str(maximum)])
        return code, json.loads(output.getvalue())

    def head(self):
        return test_gate.git(self.repo.origin, "rev-parse", self.line)

    def verdict(self):
        test_gate.git(self.repo.work, "fetch", "-q", "origin")
        return self.repo.verdict("hello")

    def verify_commits(self, key, *commits):
        allowed = self.repo.work.parent / "allowed_signers"
        allowed.write_text("popcorn-gate@localhost " + key.with_suffix(".pub").read_text())
        return gate.git(self.repo.origin, "-c", f"gpg.ssh.allowedSignersFile={allowed}",
                        "verify-commit", *commits, check=False)

    def test_linux_verdicts_verify_with_the_configured_key_only(self):
        with patch.object(gate, "run_wall", return_value=("success", None)):
            self.assertEqual(self.poll_report()[0], 0)
            part = self.head()
            self.assertEqual(self.poll_report()[0], 0)
        whole = self.head()
        self.assertNotEqual(part, whole)
        trusted = self.verify_commits(self.key, part, whole)
        self.assertEqual(trusted.returncode, 0, trusted.stderr)
        other = make_signing_key(self.repo.work.parent / "other-key")
        for commit in (part, whole):
            self.assertNotEqual(self.verify_commits(other, commit).returncode, 0)

    def test_missing_signing_setting_refuses_publication(self):
        with patch.object(gate, "SIGNING_KEY", None), self.assertRaises(gate.SignedCommitError):
            gate.commit_settings()

    def test_signing_failure_aborts_poll_without_pushing(self):
        old = self.head()
        self.repo.push_branch("dot/second", {"app/second.py": "answer = 2\n"})

        def wall(argv, tree):
            if (tree / "app/second.py").exists():
                gate.SIGNING_KEY = self.key.with_name("missing-key")
            return "success", None

        with patch.object(gate, "run_wall", side_effect=wall):
            code, report = self.poll_report(maximum=2)
        self.assertEqual((code, report["status"]), (1, "failed-closed"))
        self.assertIn("missing-key", report["reason"])
        self.assertEqual(self.head(), old)
        self.repo.assert_no_assembled_branch()

    def test_unavailable_wall_leaves_line_unchanged(self):
        old = self.head()
        with patch.object(gate, "run_wall", side_effect=RuntimeError("wall unavailable")):
            code, report = self.poll_report()
        self.assertEqual(code, 1)
        self.assertEqual(self.head(), old)
        self.assertEqual(report["judged"], [])
        self.assertEqual(report["raised"], [{"task": "hello", "reason": "judgment failed (RuntimeError)"}])
        self.assertEqual(report["waiting_parts"], 1)

    def test_exact_sample_retry_keeps_the_signed_refusal_in_history(self):
        work = self.repo.work
        self.repo.push_branch("dot/sample-foundation", {"app/foundation.py": "answer = 1\n"})
        sha = test_gate.git(work, "rev-parse", "HEAD")
        test_gate.git(work, "push", "-q", "origin", "--delete", "dot/hello")
        test_gate.git(work, "checkout", "-q", "-B", self.line, f"origin/{self.line}")
        self.repo.write("factory/tasks.json", json.dumps({"tasks": [
            {"id": "sample-foundation", "files": ["app/foundation.py"], "done": "python3 -B -m unittest"},
        ]}))
        path = "factory/verdicts/sample-foundation.json"
        refusal = {"task": "sample-foundation", "branch": "dot/sample-foundation", "commit": sha,
                   "verdict": "REFUSED", "faults": ["historical missing Cargo traceback"]}
        original = json.dumps(refusal)
        self.repo.write(path, original)
        test_gate.git(work, "add", "--all")
        gate.commit_verdict(work, "gate: historical refusal")
        test_gate.git(work, "push", "-q", "origin", self.line)
        before = self.head()
        origin = str(self.repo.origin)
        pair = wall_tools.Tools("a" * 64, "b" * 64)

        with patch.dict(os.environ, {"POPCORN_ORIGIN": origin}), \
                patch.object(wall_tools, "SAMPLE_ORIGIN", origin), \
                patch.object(wall_tools, "SAMPLE_CHECKOUT", work), \
                patch.object(gate, "SAMPLE_RETRY_SHA", sha, create=True), \
                patch.object(gate, "SAMPLE_RETRY_VERDICT_SHA256", hashlib.sha256(original.encode()).hexdigest(),
                             create=True), patch.object(gate, "run_wall", return_value=("success", None)) as wall:
            self.assertEqual(gate.poll(work, self.line, line_only_assembly=True), [])
            with patch.object(gate, "PROJECT_TOOLS", SimpleNamespace(get=lambda: pair)):
                with patch.object(gate, "SAMPLE_RETRY_VERDICT_SHA256", "f" * 64):
                    self.assertEqual(gate.poll(work, self.line, line_only_assembly=True), [])
                wall.assert_not_called()
                results = gate.poll(work, self.line, line_only_assembly=True)
        self.assertEqual([(r["commit"], r["verdict"]) for r in results], [(sha, "PASSED")])
        after = self.head()
        self.assertEqual(test_gate.git(self.repo.origin, "show", f"{before}:{path}"), original)
        self.assertEqual(test_gate.git(self.repo.origin, "rev-parse", f"{after}^1"), before)
        self.assertEqual(test_gate.git(self.repo.origin, "rev-parse", f"{after}^2"), sha)
        signed = self.verify_commits(self.key, before, after)
        self.assertEqual(signed.returncode, 0, signed.stderr)

    def test_raised_part_does_not_use_the_judgment_slot(self):
        self.repo.push_branch("dot/second", {"app/second.py": "answer = 2\n"})
        self.repo.push_branch("dot/third", {"app/third.py": "answer = 3\n"})
        with patch.object(gate, "run_wall", side_effect=RuntimeError("private diagnostic")):
            code, report = self.poll_report()
        self.assertEqual(code, 0)
        self.assertEqual([verdict["task"] for verdict in report["judged"]], ["second"])
        self.assertEqual(report["raised"], [{"task": "hello", "reason": "judgment failed (RuntimeError)"}])
        self.assertEqual(report["waiting_parts"], 2)
        test_gate.git(self.repo.work, "fetch", "-q", "origin")
        self.assertFalse(self.repo.on_line("factory/verdicts/hello.json"))
        self.assertTrue(self.repo.on_line("factory/verdicts/second.json"))
        self.assertFalse(self.repo.on_line("factory/verdicts/third.json"))

    def test_supervisor_signal_is_retried_and_cannot_pass(self):
        for retry in (("signal", None), ("success", None)):
            with self.subTest(retry=retry), patch.object(
                gate, "run_wall", side_effect=[("signal", None), retry],
            ) as wall:
                check = gate.run_done("true", self.repo.work)
                self.assertEqual(check.fault, "the test stopped its own test box")
                self.assertTrue(check.limit_hit)
                self.assertEqual(wall.call_count, 2)
        with patch.object(gate, "run_wall", return_value=("signal", None)):
            self.assertEqual(self.poll()[0]["verdict"], "REFUSED")
        self.assertEqual(self.verdict()["faults"], ["the test stopped its own test box"])

    def test_part_is_published_before_assembly_and_survives_assembly_error(self):
        with patch.object(gate, "run_wall", return_value=("success", None)) as wall:
            code, report = self.poll_report()
            self.assertEqual(code, 0)
            self.assertEqual([v["task"] for v in report["judged"]], ["hello"])
            self.assertEqual(wall.call_count, 1)
        self.assertEqual(self.verdict()["verdict"], "PASSED")
        self.assertFalse(self.repo.on_line("factory/verdicts/_assembly.json"))

        def unavailable(*args):
            self.assertEqual(self.verdict()["verdict"], "PASSED")
            raise gate.JudgmentError("wall unavailable")

        with patch.object(gate, "run_wall", side_effect=unavailable):
            code, report = self.poll_report()
        self.assertEqual((code, report["reason"]), (1, "wall unavailable"))
        self.assertEqual(self.verdict()["verdict"], "PASSED")
        self.assertFalse(self.repo.on_line("factory/verdicts/_assembly.json"))

    def test_second_limit_refuses_and_records_offline_check(self):
        with patch.object(gate, "run_wall", side_effect=[("oom-kill", None), ("timeout", None)]) as wall:
            results = self.poll()
        self.assertEqual(wall.call_count, 2)
        verdict = self.verdict()
        self.assertEqual(verdict["verdict"], "REFUSED")
        self.assertTrue(verdict["faults"][0].startswith("limit:"))
        self.assertTrue(verdict["check_ran_without_network"])
        self.assertTrue(results[0]["limit_hit"])

    def test_limit_then_pass_and_one_part_per_poll(self):
        self.repo.push_branch("dot/second", {"app/second.py": "answer = 2\n"})
        with patch.object(gate, "run_wall", side_effect=[
            ("timeout", None), ("success", None),
        ]) as wall:
            self.assertEqual([v["task"] for v in self.poll(1)], ["hello"])
        self.assertEqual(wall.call_count, 2)
        self.assertEqual(self.verdict()["verdict"], "PASSED")
        self.assertFalse(self.repo.on_line("app/second.py"))
        with patch.object(gate, "run_wall", return_value=("success", None)):
            self.assertEqual([v["task"] for v in self.poll(1)], ["second"])

    def test_assembly_yields_and_reuses_only_the_declared_snapshot(self):
        self.repo.seed_assembly(
            ({"factory/builds/hello/main.py": "hello", "notes.txt": "notes"}, "python3 hello.py"),
            ({"factory/builds/second/main.py": "second", "unrelated.txt": "outside"},
             "python3 ./factory/builds/second/main.py"),
        )
        test_gate.git(self.repo.work, "push", "-q", "origin", "--delete", "dot/hello")
        first = {"id": "second", "done": "python3 ./factory/builds/second/main.py",
                 "needs": ["middle"]}
        second = {"id": "hello", "files": ["factory/builds/hello/main.py"], "done": "python3 hello.py"}
        middle = {"id": "middle", "needs": ["hello"], "spec": "notes.txt", "done": "true"}
        self.repo.push_branch(self.line, {"factory/tasks.json": json.dumps({"tasks": [first, second, middle]})})
        original = self.head()
        seen = []

        def done(command, tree):
            seen.append((command, {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()}))
            return gate.Check(without_network=True, seconds=21)

        with patch.object(gate, "run_done", side_effect=done):
            code, report = self.poll_report()
            self.assertEqual((code, report.get("assembly_progress")), (0, "whole build: 1 of 2 checked"))
            self.assertEqual(self.head(), original)
            self.repo.assert_no_assembled_branch()
            self.assertEqual(seen, [(first["done"], {"factory/builds/hello/main.py",
                                                     "factory/builds/second/main.py", "notes.txt"})])
            code, report = self.poll_report()
        self.assertEqual((code, report.get("assembly", {}).get("verdict")), (0, "PASSED"))
        signed = self.verify_commits(self.key, "refs/heads/factory/assembled",
                                     "refs/heads/factory/assembled^1")
        self.assertEqual(signed.returncode, 0, signed.stderr)
        self.assertEqual(seen[-1], (second["done"], {"factory/builds/hello/main.py"}))
        self.assertEqual(len(seen), 2)
        markers = list(gate.PASSED.iterdir())
        self.assertEqual(len(markers), 2)
        for marker in markers:
            self.assertRegex(marker.name, r"^[a-f0-9]{64}$")
            self.assertEqual(marker.read_bytes(), b"")

    def test_two_checkouts_publish_only_one_answer(self):
        second = self.repo.work.parent / "second"
        test_gate.git(self.repo.work.parent, "clone", "-q", str(self.repo.origin), str(second))
        winner = []

        def wall(argv, tree):
            if not winner:
                with patch.object(gate, "run_wall", return_value=("exit-code", "done check failed (exit 1): ")):
                    winner.extend(gate.poll(second, self.line, 1))
            return ("success", None)

        with patch.object(gate, "run_wall", side_effect=wall, create=True):
            with self.assertRaisesRegex(RuntimeError, "push"):
                self.poll(1)
            self.assertEqual(self.poll(1), [])
        self.assertEqual(winner[0]["verdict"], "REFUSED")
        self.assertEqual(self.verdict()["verdict"], "REFUSED")
        history = test_gate.git(self.repo.origin, "log", "--format=%s", self.line)
        self.assertEqual(history.count("gate: REFUSED hello"), 1)
        self.assertNotIn("gate: PASSED hello", history)

    def test_assembly_fallback_and_cache_invalidation(self):
        tree = self.repo.work
        (tree / "check").write_text("check")
        (tree / "extra").write_text("needed")
        task = {"id": "part", "done": "./check"}

        def check():
            return gate.check_assembly_linux(tree, "base", tree, [task], {"part": "commit"}, {})

        def wall(argv, snapshot):
            if not (snapshot / "extra").exists():
                return "exit-code", "needs extra"
            return "success", None

        with patch.object(gate, "run_wall", side_effect=wall) as run:
            self.assertEqual(check()["failures"], {})
            self.assertEqual(run.call_count, 2)
            check()
            self.assertEqual(run.call_count, 2)
            (tree / "extra").write_text("changed")
            check()
            self.assertEqual(run.call_count, 4)
            for marker in gate.PASSED.iterdir():
                os.utime(marker, (0, 0))
            check()
            self.assertEqual(run.call_count, 6)
            self.assertEqual(len(list(gate.PASSED.iterdir())), 1)

        task["files"] = ["link"]
        link = tree / "link"
        link.symlink_to("check")
        with patch.object(gate, "run_wall", return_value=("success", None)) as run:
            check()
            (tree / "extra").write_text("unrelated")
            check()
            self.assertEqual(run.call_count, 1)
            (tree / "check").chmod(0o755)
            check()
            link.unlink()
            link.symlink_to("extra")
            check()
            (tree / "check").write_text("new")
            check()
            with patch.object(gate, "RELEASE", "another-release"):
                check()
            task["done"] += " arg"
            check()
            self.assertEqual(run.call_count, 6)

    def test_assembly_resumes_a_refusal_without_caching_it(self):
        tree = self.repo.work
        tasks = [{"id": "bad", "done": "false"}, {"id": "good", "done": "true"}]
        inputs = dict.fromkeys(("bad", "good"), "commit")
        refused = gate.Check(fault="failed", seconds=11)
        success = gate.Check(without_network=True, seconds=3)
        with patch.object(gate, "run_done", side_effect=[refused, refused, success]) as run:
            partial = gate.check_assembly_linux(tree, "base", tree, tasks, inputs, {})
            self.assertEqual(partial["progress"], "whole build: 1 of 2 checked")
            self.assertEqual(list(gate.PASSED.iterdir()), [])
            result = gate.check_assembly_linux(tree, "base", tree, tasks, inputs, partial["resume"])
            self.assertEqual(result, {"failures": {"bad": "failed"}, "seconds_testing": 25})
            self.assertEqual(run.call_count, 3)
            self.assertEqual(len(list(gate.PASSED.iterdir())), 1)

        with patch.object(gate, "run_done", return_value=gate.Check(limit_hit=True)) as run:
            gate.check_assembly_linux(tree, "new-base", tree, tasks, inputs, {})
            gate.check_assembly_linux(tree, "new-base", tree, tasks, inputs, {})
            self.assertEqual(run.call_count, 2)
            self.assertEqual(len(list(gate.PASSED.iterdir())), 1)

    def test_wall_receives_a_snapshot_and_systemd_status_is_checked(self):
        def systemctl(args, **kwargs):
            self.assertEqual(args[:4], ["systemctl", "start", "--wait", "--no-ask-password"])
            job_id = args[-1].removeprefix("popcorn-wall@").removesuffix(".service")
            job = jobs / job_id
            self.assertEqual(json.loads((job / "cmd.json").read_text()), ["python3", "test.py"])
            self.assertFalse((job / "src/.git").exists())
            (job / "src/test.py").write_text("modified")
            (wall / f"{job_id}.result").write_text("success exited 0\n")
            (wall / f"{job_id}.output").write_text('{"exit":42,"tail":"forged refusal"}')
            return SimpleNamespace(returncode=0)

        jobs = self.repo.work.parent / "jobs"
        jobs.mkdir()
        wall = self.repo.work.parent / "wall"
        wall.mkdir()
        (self.repo.work / "test.py").write_text("original")
        with patch.object(gate, "JOBS", jobs), patch.object(gate, "WALL", wall, create=True), patch.object(
            gate.subprocess, "run", side_effect=systemctl
        ):
            self.assertEqual(gate.run_wall(["python3", "test.py"], self.repo.work), ("success", None))
        self.assertEqual((self.repo.work / "test.py").read_text(), "original")
        self.assertEqual(list(jobs.iterdir()), [])

    def test_completed_launch_fault_cleans_snapshot_without_stopping_collected_unit(self):
        root = self.repo.work.parent
        jobs = root / "jobs"
        jobs.mkdir()
        job_id = "d" * 32

        def collected(argv, **kwargs):
            if argv[1] == "start":
                (root / f"{job_id}.result").write_text("exit-code exited 2\n")
            return SimpleNamespace(returncode=1)

        with patch.object(gate, "JOBS", jobs), patch.object(gate, "WALL", root), \
                patch.object(gate.uuid, "uuid4", return_value=SimpleNamespace(hex=job_id)), \
                patch.object(gate.subprocess, "run", side_effect=collected) as systemctl:
            with self.assertRaisesRegex(gate.JudgmentError, "done check could not start: command not found"):
                gate.run_done("true", self.repo.work)
        self.assertEqual([call.args[0][1] for call in systemctl.call_args_list], ["start"])
        self.assertEqual(list(jobs.iterdir()), [])

    def test_only_completed_wall_outcomes_are_judged(self):
        job_id = "a" * 32
        with tempfile.TemporaryDirectory() as tmp, patch.object(gate, "WALL", Path(tmp), create=True), patch.object(
            gate.subprocess, "run", return_value=SimpleNamespace(returncode=0),
        ):
            result = Path(tmp) / f"{job_id}.result"
            for outcome in (None, "", "success 0 0", "signal killed", "signal killed TERM extra",
                            "exit-code exited 0", "success exited 0 extra"):
                with self.subTest(outcome=outcome):
                    if outcome is not None:
                        result.write_text(outcome)
                    with self.assertRaises(RuntimeError):
                        gate.wall_result(job_id)
            result.write_text("exit-code exited 125\n")
            self.assertEqual(gate.wall_result(job_id), ("launch-fault", "wall preflight failed"))
            for outcome in ("oom-kill", "timeout"):
                result.write_text(f"{outcome} killed KILL\n")
                self.assertEqual(gate.wall_result(job_id), (outcome, None))
            for outcome in ("signal killed TERM", "core-dump dumped SEGV", "success killed TERM",
                            "watchdog killed ABRT"):
                result.write_text(outcome + "\n")
                self.assertEqual(gate.wall_result(job_id), ("signal", None))
            result.write_text("success exited 0\n")
            gate.subprocess.run.return_value = SimpleNamespace(returncode=-15)
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                gate.wall_result(job_id)

    def test_tester_stop_cannot_turn_a_timed_out_wait_into_a_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            wall = Path(tmp)
            jobs = wall / "jobs"
            jobs.mkdir()

            def systemctl(args, **kwargs):
                if args[1] == "start":
                    raise subprocess.TimeoutExpired(args, 350)
                self.assertEqual(args[1], "stop")
                job_id = args[-1].removeprefix("popcorn-wall@").removesuffix(".service")
                (wall / f"{job_id}.result").write_text("success exited 0\n")
                return SimpleNamespace(returncode=0)

            with patch.object(gate, "WALL", wall, create=True), patch.object(gate, "JOBS", jobs), patch.object(
                gate.subprocess, "run", side_effect=systemctl,
            ) as commands:
                with self.assertRaisesRegex(RuntimeError, "wall unavailable"):
                    gate.run_wall(["true"], self.repo.work)
                self.assertEqual([c.args[0][1] for c in commands.call_args_list], ["start", "stop"])

    def test_refusal_uses_real_exit_and_reports_missing_or_bad_output(self):
        def systemctl(args, **kwargs):
            self.assertEqual(args[1], "start")
            job_id = args[-1].removeprefix("popcorn-wall@").removesuffix(".service")
            (wall / f"{job_id}.result").write_text("exit-code exited 1\n")
            if report is not None:
                (wall / f"{job_id}.output").write_bytes(report)
            return SimpleNamespace(returncode=1)

        with tempfile.TemporaryDirectory() as tmp:
            wall = Path(tmp)
            jobs = wall / "jobs"
            jobs.mkdir()
            with patch.object(gate, "WALL", wall, create=True), patch.object(gate, "JOBS", jobs), patch.object(
                gate.subprocess, "run", side_effect=systemctl,
            ):
                for report, expected in (
                    (None, "output report is missing"),
                    (b"", "output report is invalid"),
                    (b'{"exit":0,"tail":"success exited 0"}', "output report is invalid"),
                    (b'{"exit":true,"tail":""}', "output report is invalid"),
                    (b'{"exit":42,"tail":"\\u001b[31m"}', "output report is invalid"),
                    (b'{"exit":42,"tail":"success exited 0"}', "done check failed (exit 42): success exited 0"),
                ):
                    with self.subTest(report=report):
                        self.assertIn(expected, gate.run_done("false", self.repo.work).fault)

    def test_wall_launch_failures_defer_while_copy_limit_is_refused(self):
        job_id = "a" * 32
        with tempfile.TemporaryDirectory() as tmp, patch.object(gate, "WALL", Path(tmp)), patch.object(
            gate.subprocess, "run", return_value=SimpleNamespace(returncode=1),
        ), patch.object(gate, "run_wall", side_effect=lambda *_: gate.wall_result(job_id)) as wall:
            for status in (errno.ENOENT, errno.EACCES, errno.ENOEXEC, 125):
                with self.subTest(status=status):
                    wall.reset_mock()
                    (Path(tmp) / f"{job_id}.result").write_text(f"exit-code exited {status}\n")
                    with self.assertRaisesRegex(gate.JudgmentError, "done check could not start"):
                        gate.run_done("true", self.repo.work)
                    self.assertEqual(wall.call_count, 1)
            wall.reset_mock()
            (Path(tmp) / f"{job_id}.result").write_text(f"exit-code exited {errno.ENOSPC}\n")
            check = gate.run_done("true", self.repo.work)
            self.assertEqual(check.fault, "limit: files too big for the test box")
            self.assertTrue(check.limit_hit)
            self.assertEqual(wall.call_count, 2)

    def test_direct_launch_fault_retries_same_tip_without_a_refusal(self):
        old = self.head()
        job_id = "b" * 32
        with tempfile.TemporaryDirectory() as tmp:
            wall = Path(tmp)
            (wall / f"{job_id}.result").write_text("exit-code exited 2\n")
            real_run = subprocess.run

            def command(argv, *args, **kwargs):
                return SimpleNamespace(returncode=1) if argv[0] == "systemctl" else real_run(argv, *args, **kwargs)

            with patch.object(gate, "WALL", wall), patch.object(gate.subprocess, "run", side_effect=command), \
                    patch.object(gate, "run_wall", side_effect=lambda *_: gate.wall_result(job_id)):
                code, report = self.poll_report()
        self.assertEqual((code, report["judged"]), (1, []))
        self.assertEqual(report["raised"], [{"task": "hello", "reason": "done check could not start: command not found"}])
        self.assertEqual(self.head(), old)
        with patch.object(gate, "run_wall", return_value=("success", None)):
            self.assertEqual(self.poll()[0]["verdict"], "PASSED")

    def test_old_worktree_cleanup_is_owned(self):
        from time import time

        with tempfile.TemporaryDirectory() as tmp, patch.object(gate.tempfile, "tempdir", tmp):
            owned = Path(tmp) / (gate.worktree_prefix(self.repo.work) + "old")
            other = Path(tmp) / "popcorn-gate-unrelated"
            for path in (owned, other):
                path.mkdir()
                os.utime(path, (time() - 7200, time() - 7200))
            with patch.object(gate, "run_wall", return_value=("exit-code", "done check failed (exit 1): ")):
                self.poll()
            self.assertFalse(owned.exists())
            self.assertTrue(other.is_dir())


class TesterTest(unittest.TestCase):
    def setUp(self):
        import tester
        self.tester = tester
        self.repo = test_gate.GateTest()
        self.repo.setUp()
        self.addCleanup(self.repo.tearDown)
        self.root = self.repo.work.parent / "state"
        projects = self.root / "projects"
        projects.mkdir(parents=True)
        self.repo.work = self.repo.work.rename(projects / self.repo.work.name)
        self.loop = tester.Tester(self.root, [{"name": "demo", "checkout": str(self.repo.work),
                                              "line": test_gate.LINE}])
        self.project = self.loop.projects[0]
        key = make_signing_key(self.root / "signing-key")
        self.fake_gate = self.repo.work.parent / "fake_gate.py"
        self.fake_gate.write_text(
            "import sys\nsys.path.insert(0, " + repr(str(ROOT)) + ")\n"
            "import gate\ngate.LINUX = True\ngate.run_wall = lambda *args: ('success', None)\n"
            f"gate.PASSED = gate.Path({str(self.root / 'passed')!r})\n"
            f"gate.SIGNING_KEY = gate.Path({str(key)!r})\n"
            "sys.exit(gate.main())\n"
        )
        child = patch.object(tester, "GATE", self.fake_gate)
        child.start()
        self.addCleanup(child.stop)

    def test_idle_then_one_part_per_turn_with_safe_logs(self):
        with patch.object(
            self.loop, "command", wraps=self.loop.command
        ) as commands:
            self.loop.tick()
            self.loop.tick()
            self.assertEqual(sum(str(self.fake_gate) in call.args[0] for call in commands.call_args_list), 1)
            self.repo.push_branch("dot/hello", {"app/hello.py": "one"})
            self.repo.push_branch("dot/second", {"app/second.py": "two"})
            self.loop.tick()
            self.assertEqual(self.project.waiting_parts, 1)
            self.loop.tick()
            self.assertEqual(self.project.waiting_parts, 0)
            self.loop.tick()
        logs = [json.loads(row) for file in (self.root / "log").iterdir()
                for row in file.read_text().splitlines()]
        self.assertEqual([row["part"] for row in logs], ["hello", "second", "_assembly"])
        self.assertTrue(all(row["commit"] and row["seconds_waited"] >= 0 for row in logs[:2]))
        self.assertEqual(logs[-1]["verdict"], "PASSED")
        self.assertTrue(all(row["seconds_testing"] >= 0 and row["error"] is None for row in logs))
        alive = json.loads((self.root / "alive.json").read_text())
        self.assertEqual(alive["projects"]["demo"]["waiting_parts"], 0)
        self.assertTrue(alive["version"])

    def test_assembly_progress_repolls_identical_tips_and_logs_completion(self):
        original = self.loop.command
        seen = 0

        def command(argv, timeout, **kwargs):
            nonlocal seen
            if str(self.fake_gate) not in argv:
                return original(argv, timeout, **kwargs)
            seen += 1
            report = {"status": "checked", "judged": [], "raised": [], "waiting_parts": 0,
                      "tips": {"refs/heads/" + self.project.line: test_gate.git(self.repo.origin, "rev-parse", self.project.line)}}
            if seen == 1:
                report.update(assembly_progress="whole build: 1 of 2 checked", assembly_pending=True)
            else:
                report["assembly"] = {"verdict": "PASSED", "seconds_testing": 27.5}
            return 0, json.dumps(report)

        with patch.object(self.loop, "command", side_effect=command):
            self.loop.tick()
            alive = json.loads((self.root / "alive.json").read_text())
            self.assertEqual(alive["projects"]["demo"].get("assembly_progress"), "whole build: 1 of 2 checked")
            self.assertEqual(list((self.root / "log").iterdir()), [])
            self.loop.tick()
            self.loop.tick()
        self.assertEqual(seen, 2)
        row = json.loads(next((self.root / "log").iterdir()).read_text())
        self.assertEqual((row["part"], row["verdict"], row["seconds_testing"]), ("_assembly", "PASSED", 27.5))

    def test_gate_reason_is_logged_on_failed_poll(self):
        original = self.loop.command

        def command(argv, timeout):
            if str(self.fake_gate) in argv:
                return 1, json.dumps({"status": "failed-closed", "reason": "wall outcome is unavailable"})
            return original(argv, timeout)

        with patch.object(self.loop, "command", side_effect=command):
            self.loop.tick()
        row = json.loads(next((self.root / "log").iterdir()).read_text())
        self.assertEqual(row["error"], "wall outcome is unavailable")

    def test_children_do_not_inherit_service_notification_environment(self):
        with patch.dict(os.environ, NOTIFY_SOCKET="/unused", WATCHDOG_PID="123", WATCHDOG_USEC="456"):
            _, stdout = self.loop.command([sys.executable, "-c", "import os, json; print(json.dumps(list(os.environ)))"], 2)
        self.assertFalse(any(k == "NOTIFY_SOCKET" or k.startswith("WATCHDOG_") for k in json.loads(stdout)))

    def test_broken_checkout_is_repaired_and_only_one_backup_is_kept(self):
        import shutil

        self.loop.look(self.project)
        for _ in range(2):
            shutil.rmtree(self.repo.work / ".git")
            self.loop.look(self.project)
            self.assertEqual(test_gate.git(self.repo.work, "rev-parse", "--is-inside-work-tree"), "true")
            self.assertEqual(len(list(self.repo.work.parent.glob("work.popcorn-old*"))), 1)

    def test_partial_poll_logs_the_raised_part_and_retries_it(self):
        self.repo.push_branch("dot/hello", {"app/hello.py": "one"})
        self.repo.push_branch("dot/second", {"app/second.py": "two"})
        source = self.fake_gate.read_text()
        self.fake_gate.write_text(source.replace("sys.exit(gate.main())", "def unavailable(*args):\n"
                                                 "    raise RuntimeError('private diagnostic')\n"
                                                 "gate.run_wall = unavailable\nsys.exit(gate.main())"))
        with patch.object(self.tester.time, "monotonic", return_value=0) as clock:
            self.loop.tick()
            self.assertEqual(self.project.waiting_parts, 1)
            self.assertEqual(self.project.retry_at, 0)
            self.assertEqual(self.project.failures, 0)
            self.assertTrue(self.project.last_good_look)
            self.assertEqual(self.project.last_error, "hello: judgment failed (RuntimeError)")
            self.loop.tick()
            self.assertEqual(self.project.retry_at, 5)
            for now in (5, 15, 35, 75, 135):
                clock.return_value = now
                self.loop.tick()
            self.assertEqual(self.project.retry_at, 195)
            alive = (self.root / "alive.json").read_text()
            self.assertEqual(json.loads(alive)["projects"]["demo"]["last_error"],
                             "hello: judgment failed (RuntimeError)")
            self.assertNotIn("private diagnostic", alive)
            self.fake_gate.write_text(source)
            clock.return_value = 195
            self.loop.tick()
        self.assertEqual(self.project.retry_at, 0)
        self.assertEqual(self.project.waiting_parts, 0)
        self.assertIsNone(self.project.last_error)
        log = next((self.root / "log").iterdir()).read_text()
        self.assertNotIn("private diagnostic", log)
        rows = [json.loads(row) for row in log.splitlines()]
        self.assertIn(("second", "REFUSED"), [(row["part"], row["verdict"]) for row in rows])
        self.assertIn(("hello", "judgment failed (RuntimeError)"),
                      [(row["part"], row["error"]) for row in rows])
        self.assertEqual(rows[-1]["verdict"], "PASSED")

    def test_failure_backoff_does_not_block_other_projects(self):
        self.loop.projects.append(self.tester.Project("other", self.repo.work, test_gate.LINE))
        other = self.loop.projects[1]

        def look(project):
            if project is self.project:
                raise self.tester.Problem("Git lookup failed")
            project.last_good_look = "looked"

        with patch.object(self.loop, "look", side_effect=look) as calls, patch.object(
            self.tester.time, "monotonic", return_value=0
        ) as clock:
            self.loop.tick()
            self.assertEqual(other.last_good_look, "looked")
            self.assertEqual(self.project.last_error, "Git lookup failed")
            self.loop.tick()
            self.assertEqual(calls.call_count, 3)
            for now in (5, 15, 35, 75, 135):
                clock.return_value = now
                self.loop.tick()
            self.assertEqual(self.project.retry_at, 195)

    def test_watchdog_is_from_the_wait_loop_and_child_has_a_timeout(self):
        with patch.object(self.loop, "heartbeat") as beat:
            self.loop.command([sys.executable, "-c", "import time; time.sleep(0.08)"], 2)
            self.assertTrue(beat.called)
            with self.assertRaisesRegex(self.tester.Problem, "timed out"):
                self.loop.command([sys.executable, "-c", "import time; time.sleep(10)"], 0.05)

    def test_checkout_outside_projects_is_reported_without_touching_it(self):
        projects = self.root / "projects"
        outside = self.root / "projects-other"
        outside.mkdir()
        link = projects / "link"
        link.symlink_to(outside, target_is_directory=True)
        configs = [{"name": name, "checkout": str(path), "line": test_gate.LINE}
                   for name, path in (("outside", outside), ("linked", link),
                                      ("root", projects), ("demo", self.repo.work))]
        loop = self.tester.Tester(self.root, configs)
        with patch.object(loop, "remember_origin", wraps=loop.remember_origin) as origin:
            loop.tick()
        origin.assert_called_once_with(loop.projects[-1])
        alive = json.loads((self.root / "alive.json").read_text())["projects"]
        for name in ("outside", "linked", "root"):
            self.assertIn("checkout must be under", alive[name]["last_error"])
        self.assertTrue(alive["demo"]["last_good_look"])
        self.assertIsNone(alive["demo"]["last_error"])

    def test_logs_are_bounded_and_orphan_jobs_are_pruned(self):
        log = self.root / "log"
        log.mkdir(exist_ok=True)
        old = log / "2000-01-01.jsonl"
        old.touch()
        jobs = self.root / "jobs"
        jobs.mkdir(exist_ok=True)
        stale = jobs / ("a" * 32)
        stale.mkdir()
        fresh = jobs / ("b" * 32)
        fresh.mkdir()
        os.utime(stale, (0, 0))
        self.loop.housekeeping()
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())
        self.assertFalse(old.exists())
        with patch.object(self.tester, "LOG_BYTES", 400):
            for _ in range(10):
                self.loop.record("demo", error="Git lookup failed")
        self.assertLessEqual(next(log.iterdir()).stat().st_size, 400)


class InstallFilesTest(unittest.TestCase):
    def test_wall_runner_reports_launch_errors_and_copy_saturation(self):
        for error, expected in (
            (None, errno.ENOENT),
            (None, errno.EACCES),
            (OSError(errno.ENOSPC, "No space left on device"), errno.ENOSPC),
            (OSError(errno.EIO, "I/O error"), 125),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                job = Path(tmp) / "job"
                (job / "src").mkdir(parents=True)
                (job / "src/command").write_text("echo hello\n")
                argv = ["./missing" if expected == errno.ENOENT else "./command"]
                (job / "cmd.json").write_text(json.dumps(argv))
                copy = patch.object(in_wall.shutil, "copyfile", side_effect=error) if error else nullcontext()
                with patch.object(in_wall, "JOB", job), patch.object(
                    in_wall.ctypes, "CDLL", return_value=SimpleNamespace(prctl=lambda *args: 0),
                ), patch.object(in_wall.tempfile, "mkdtemp", return_value=tmp), copy:
                    self.assertEqual(in_wall.run(), expected)

    def test_wall_receipts_are_owned_and_pruned_by_systemd(self):
        wall = (ROOT / "popcorn-wall@.service").read_text()
        self.assertRegex(wall, r"(?m)^ExecStartPre=\+.* --prune$")
        self.assertRegex(wall, r"(?m)^ExecStopPost=\+.* --outcome %i$")
        self.assertIn("StandardOutput=append:/var/lib/popcorn-wall/%i.output", wall)
        installer = (ROOT / "install.sh").read_text()
        self.assertIn("wall_state=/var/lib/popcorn-wall", installer)
        self.assertIn('install -d -o root -g root -m 0755 "$wall_state"', installer)
        self.assertIn('rm -rf -- "$base" "$config" "$wall_state"', installer)
        self.assertIn('"$state/projects"', installer)

    def test_wall_helper_writes_exact_outcome_and_prunes_only_old_records(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(in_wall, "WALL", Path(tmp), create=True):
            wall = Path(tmp)
            job_id = "a" * 32
            with patch.dict(os.environ, SERVICE_RESULT="success", EXIT_CODE="exited", EXIT_STATUS="0"):
                in_wall.write_outcome(job_id)
            result = wall / f"{job_id}.result"
            self.assertEqual(result.read_bytes(), b"success exited 0\n")
            self.assertEqual(result.stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(wall.iterdir()), [result])
            old = wall / f'{"b" * 32}.output'
            old.touch()
            os.utime(old, (0, 0))
            in_wall.prune_outcomes()
            self.assertFalse(old.exists())
            self.assertTrue(result.exists())

    def test_wall_runner_emits_one_small_json_with_clean_output_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job"
            (job / "src").mkdir(parents=True)
            code = (
                "import sys; sys.stdout.buffer.write(b'x' * 10000 + b'\\xff\\x00\\x1b\\n\\t' "
                "+ b'y' * 595 + b' ' * 10000); sys.exit(37)"
            )
            (job / "cmd.json").write_text(json.dumps([sys.executable, "-c", code]))
            report = io.StringIO()
            with patch.object(in_wall, "JOB", job, create=True), patch.object(
                in_wall.ctypes, "CDLL", return_value=SimpleNamespace(prctl=lambda *args: 0),
            ), patch.object(in_wall.tempfile, "mkdtemp", return_value=tmp), patch("sys.stdout", report):
                self.assertEqual(in_wall.run(), 1)
            self.assertEqual(len(report.getvalue().splitlines()), 1)
            self.assertEqual(json.loads(report.getvalue()), {"exit": 37, "tail": "xx�\n\t" + "y" * 595})

    def test_wall_masks_run_with_read_only_tmpfs(self):
        wall = (ROOT / "popcorn-wall@.service").read_text()
        self.assertRegex(wall, r"(?m)^TemporaryFileSystem=(?:\S+[ \t]+)*/run:ro(?:[ \t]|$)")
        self.assertNotRegex(wall, r"(?m)^InaccessiblePaths=(?:\S+[ \t]+)*[-+]?/run/?(?:[ \t]|$)")

    def probe_run(self, run, *, interface_names=("lo",), blocked_netlink=False,
                  scan_error=None, node_run=None):
        scandir, listdir = os.scandir, os.listdir

        def scan(path):
            if scan_error and path == str(run / "user"):
                raise scan_error
            return scandir(run if path == "/run" else path)

        files = {
            Path("/proc/net/dev"): ("Inter-| Receive | Transmit\n face |bytes |bytes\n"
                                    + "".join(f"  {name}: 0 0\n" for name in interface_names)),
            Path("/proc/self/status"): "NoNewPrivs:\t1\n",
        }
        output = io.StringIO()
        with patch.object(os, "geteuid", return_value=123), \
                patch.object(os, "readlink", return_value="private"), \
                patch("socket.if_nameindex", return_value=[(1, "lo")],
                      side_effect=OSError(97, "AF_NETLINK blocked") if blocked_netlink else None), \
                patch.object(os, "scandir", side_effect=scan), \
                patch.object(os, "listdir", side_effect=lambda path: listdir(run if path == "/run" else path)), \
                patch.object(in_wall, "open", side_effect=PermissionError(errno.EACCES, "denied"), create=True), \
                patch.object(Path, "open", side_effect=OSError(errno.EROFS, "read only")), \
                patch.object(Path, "read_text", autospec=True, side_effect=files.__getitem__), \
                patch.object(Path, "is_dir", return_value=True), patch.object(Path, "is_file", return_value=True), \
                patch.object(in_wall.shutil, "which", return_value=None), \
                patch.object(in_wall.subprocess, "run", side_effect=node_run,
                             return_value=SimpleNamespace(returncode=0)), \
                patch("sys.stdout", output):
            status = in_wall.probe("/other/job", "host")
        return status, output.getvalue()

    def test_wall_probe_names_node_failures_as_setup_faults(self):
        with tempfile.TemporaryDirectory() as tmp:
            for failed, label in ((1, "node fs.promises.readFile"), (2, "node --check")):
                with self.subTest(check=label):
                    commands = []

                    def node_run(argv, **kwargs):
                        if argv == ["node", "--version"]:
                            return SimpleNamespace(returncode=0)
                        commands.append(argv)
                        with open(argv[-1]) as script:
                            self.assertIn("readFile", script.read())
                        return SimpleNamespace(returncode=-31 if len(commands) == failed else 0)

                    self.assertEqual(self.probe_run(Path(tmp), node_run=node_run),
                                     (1, f"Wall probe failed: {label}\n"))
                    script = commands[0][-1]
                    self.assertEqual(commands, [["node", script], ["node", "--check", script]][:failed])

    def test_wall_probe_reads_interfaces_when_netlink_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self.assertEqual(self.probe_run(run, blocked_netlink=True), (0, ""))
            for names in ((), ("lo", "eth0")):
                with self.subTest(names=names):
                    self.assertEqual(self.probe_run(run, interface_names=names, blocked_netlink=True),
                                     (1, "Wall probe failed: network interfaces\n"))

    def test_wall_probe_accepts_run_directories_and_permission_denial(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "systemd/incoming").mkdir(parents=True)
            (run / "user").mkdir()
            self.assertEqual(self.probe_run(run), (0, ""))
            self.assertEqual(self.probe_run(run, scan_error=PermissionError(errno.EACCES, "denied")), (0, ""))
            self.assertEqual(self.probe_run(run, scan_error=OSError(errno.EIO, "I/O error")),
                             (1, "Wall probe failed: /run\n"))

    def test_wall_probe_rejects_nested_run_entries_other_than_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            incoming = run / "systemd/incoming"
            incoming.mkdir(parents=True)
            for kind in ("file", "pipe", "link"):
                with self.subTest(kind=kind):
                    entry = incoming / f".{kind}"
                    if kind == "file":
                        entry.touch()
                    elif kind == "pipe":
                        os.mkfifo(entry)
                    else:
                        entry.symlink_to(incoming)
                    try:
                        self.assertEqual(self.probe_run(run), (1, "Wall probe failed: /run\n"))
                    finally:
                        entry.unlink()

    def test_install_shows_wall_probe_failure_detail(self):
        installer = (ROOT / "install.sh").read_text()
        probe_wall = installer.split("probe_wall() {\n", 1)[1]
        script = probe_wall.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        fault = "done check failed (exit 1): Wall probe failed: /run"
        with patch.object(sys, "argv", ["-", str(ROOT), "/other/job", "host"]), \
                patch.object(sys, "path", sys.path.copy()), \
                patch.object(tempfile, "TemporaryDirectory", return_value=nullcontext(ROOT)), \
                patch.object(gate, "run_wall", return_value=("exit-code", fault)):
            with self.assertRaisesRegex(SystemExit, r"Wall isolation probe failed.*Wall probe failed: /run"):
                exec(script, {})

    def test_required_service_controls(self):
        wall = (ROOT / "popcorn-wall@.service").read_text()
        for setting in (
            "DynamicUser=yes", "PrivateNetwork=yes", "ProtectHome=tmpfs", "PrivateTmp=yes",
            "ProtectSystem=strict", "NoNewPrivileges=yes", "PrivateDevices=yes", "ProtectProc=invisible",
            "CapabilityBoundingSet=", "InaccessiblePaths=/var/lib/popcorn /etc/popcorn",
            "/var/lib/popcorn/jobs/%i:/opt/popcorn/job", "/opt/popcorn/nodejs:/usr/share/nodejs",
            "TemporaryFileSystem=/usr/share", "/usr/share/zoneinfo", "/usr/share/git-core",
            "MemoryMax=450M", "MemorySwapMax=0", "TasksMax=", "CPUWeight=", "Type=exec",
            "RuntimeMaxSec=300", "KillMode=control-group",
        ):
            self.assertIn(setting, wall)
        service = (ROOT / "popcorn-tester.service").read_text()
        for setting in (
            "User=popcorn", "After=network-online.target", "Restart=always", "StartLimitIntervalSec=0",
            "Type=notify", "NotifyAccess=main", "WatchdogSec=", "MemoryMax=", "NoNewPrivileges=yes",
            "ProtectSystem=strict", "ReadWritePaths=/var/lib/popcorn",
            "StrictHostKeyChecking=yes", "/etc/popcorn/known_hosts", "WantedBy=multi-user.target",
        ):
            self.assertIn(setting, service)
        rules = (ROOT / "50-popcorn.rules").read_text()
        for setting in ('subject.user === "popcorn"', "org.freedesktop.systemd1.manage-units",
                        'verb === "start"', 'verb === "stop"', r"^popcorn-wall@[a-f0-9]{32}\.service$"):
            self.assertIn(setting, rules)

    def test_only_io_uring_setup_returns_eperm(self):
        wall = (ROOT / "popcorn-wall@.service").read_text().splitlines()
        self.assertEqual([line for line in wall if line.startswith("SystemCallFilter=")], [
            "SystemCallFilter=~@mount @reboot @swap @raw-io @module @debug io_uring_setup:EPERM",
        ])
        self.assertFalse(any(line.startswith("SystemCallErrorNumber=") for line in wall))

    def test_install_checks_and_rollback_are_wired(self):
        installer = (ROOT / "install.sh").read_text()
        for setting in ("test_tester.py", "probe_wall", "alive.json", "switch_current",
                        "rollback", "sudoers", "--remove", "releases"):
            self.assertIn(setting, installer)
        subprocess.run(["sh", "-n", str(ROOT / "install.sh")], check=True, timeout=5)


def load_tests(loader, suite, pattern):
    suite.addTests(loader.loadTestsFromModule(test_gate))
    return suite


def run_all():
    # Keep the real Git fixtures isolated. The server has two cores.
    classes = (InstallFilesTest, LinuxGateTest, TesterTest, test_gate.GateTest)
    names = [f"{case.__name__}.{method}" if case.__module__ == "__main__"
             else f"{case.__module__}.{case.__name__}.{method}" for case in classes
             for method in unittest.defaultTestLoader.getTestCaseNames(case)]
    start = time.monotonic()

    def run_batch(batch):
        return subprocess.run([sys.executable, "-B", __file__, *batch],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    if sys.platform == "darwin":
        workers = min(10, os.cpu_count() or 1)
        batches = ([name] for name in reversed(names))
    else:
        workers = 2
        batches = (names[worker::workers] for worker in range(workers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run_batch, batches))
    if any(result.returncode for result in results):
        print("".join(result.stdout for result in results), end="")
        return 1
    print(f"Ran {len(names)} tests in {time.monotonic() - start:.3f}s\n\nOK")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.exit(run_all())
    unittest.main()
