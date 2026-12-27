import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

LINE = "factory/popcorn-line"
REF = f"refs/heads/{LINE}"
TRACKING = f"refs/remotes/origin/{LINE}"
SCRIPT = Path(__file__).with_name("line_guard.py").resolve()


class LineGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="line-guard-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ALLOW_PROTOCOL="file",
            GIT_AUTHOR_NAME="Gate",
            GIT_AUTHOR_EMAIL="gate@example.invalid",
            GIT_COMMITTER_NAME="Gate",
            GIT_COMMITTER_EMAIL="gate@example.invalid",
        )
        self.remote = self.root / "origin.git"
        self.gate = self.root / "gate"
        self.actor = self.root / "actor"
        self.approved = self.root / "approved"
        self.approved.touch()
        self.git(self.root, "init", "--bare", str(self.remote))
        self.git(self.root, "clone", str(self.remote), str(self.gate))
        self.git(self.gate, "switch", "-c", LINE)
        self.since = self.commit(self.gate, "baseline")
        self.push(self.gate)
        self.git(self.root, "clone", "-b", LINE, str(self.remote), str(self.actor))

    def git(self, repo, *args):
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, repo, title, name="change.txt", contents=None, author=None):
        path = repo / name
        with path.open("a") as file:
            file.write(contents if contents is not None else title + "\n")
        self.git(repo, "add", "--", name)
        args = ["commit", "-m", title]
        if author:
            args.extend(("--author", author))
        self.git(repo, *args)
        return self.git(repo, "rev-parse", "HEAD")

    def push(self, repo, rewrite=False):
        refspec = ("+" if rewrite else "") + f"HEAD:{REF}"
        self.git(repo, "push", "origin", refspec)

    def observe(self):
        self.git(self.gate, "fetch", "origin")

    def approve(self, *ids):
        return self.run_guard(["approve", "--approved", str(self.approved), *ids])

    def run_guard(self, args, **env):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=self.root, env={**self.env, **env},
            capture_output=True, text=True, timeout=15,
        )

    def check_args(self, since=None, checkout=None):
        return [
            "check", "--checkout", str(checkout or self.gate),
            "--approved", str(self.approved), "--since", since or self.since,
        ]

    def assert_clean(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout + result.stderr, "")

    def assert_alarm(self, result, *ids):
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(ids), result.stdout)
        for line, oid in zip(lines, ids):
            self.assertRegex(line, r"\b" + oid[:7] + "[a-f0-9]*" + r"\b")
            self.assertLessEqual(len(line), 200)
            self.assertTrue(line.isprintable())
        return lines

    def assert_unknown(self, result):
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(len((result.stdout + result.stderr).splitlines()), 1)

    def test_gate_push_passes_without_checkout_changes(self):
        self.commit(self.gate, "gate first", "first.txt")
        self.commit(self.gate, "gate second", "second.txt")
        self.push(self.gate)
        before = {path.relative_to(self.gate): path.read_bytes()
                  for path in self.gate.rglob("*") if path.is_file()}
        self.assert_clean(self.run_guard(self.check_args()))
        after = {path.relative_to(self.gate): path.read_bytes()
                 for path in self.gate.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

        self.git(self.actor, "pull", "--ff-only")
        stray = self.commit(self.actor, "stray after gate push")
        self.push(self.actor)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), stray)

    def test_approved_planner_push_passes_and_deduplicates(self):
        first = self.commit(self.actor, "planner first")
        second = self.commit(self.actor, "planner second")
        self.assert_clean(self.approve(first, first, second))
        self.assert_clean(self.approve(second, first))
        self.assertEqual(self.approved.read_text().splitlines(), [first, second])
        self.push(self.actor)
        self.observe()
        self.assert_clean(self.run_guard(self.check_args()))

    def test_approval_creates_file_and_requires_full_ids(self):
        self.approved.unlink()
        self.assert_clean(self.approve(self.since))
        self.approved.write_text(self.since)
        another = self.commit(self.actor, "another")
        self.assert_unknown(self.approve(another, self.since[:8]))
        self.assertEqual(self.approved.read_text(), self.since)
        self.assert_clean(self.approve(another))
        self.assertEqual(self.approved.read_text().splitlines(), [self.since, another])

    def test_direct_push_alarms(self):
        stray = self.commit(self.actor, "direct change",
                            author="Contributor <contributor@example.invalid>")
        self.push(self.actor)
        self.observe()
        (line,) = self.assert_alarm(self.run_guard(self.check_args()), stray)
        timestamp = self.git(self.actor, "show", "-s", "--format=%cI", stray)
        for value in (timestamp, "direct change", "change.txt"):
            self.assertIn(value, line)

    def test_inherited_git_environment_cannot_hide_stray(self):
        stray = self.commit(self.actor, "direct change")
        self.push(self.actor)
        self.observe()
        self.assertEqual(
            self.git(self.actor, "reflog", "show", "-1", "--format=%gs", TRACKING),
            "update by push",
        )
        for overrides in (
            {"GIT_DIR": str(self.actor / ".git")},
            {"GIT_COMMON_DIR": str(self.actor / ".git")},
            {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.abbrev",
             "GIT_CONFIG_VALUE_0": "invalid"},
        ):
            with self.subTest(variable=next(iter(overrides))):
                self.assert_alarm(self.run_guard(self.check_args(), **overrides), stray)

    def test_forged_gate_author_alarms(self):
        stray = self.commit(self.actor, "looks like the gate",
                            author="Gate <gate@example.invalid>")
        self.push(self.actor)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), stray)

    def test_forged_passed_verdict_alarms(self):
        stray = self.commit(self.actor, "Gate verdict PASSED", "verdict.txt", "PASSED")
        self.push(self.actor)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), stray)

    def test_approved_tip_does_not_cover_parent(self):
        stray = self.commit(self.actor, "unapproved parent")
        approved_tip = self.commit(self.actor, "approved tip")
        self.assert_clean(self.approve(approved_tip))
        self.push(self.actor)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), stray)

    def test_report_one_line_per_stray_with_safe_display(self):
        first = self.commit(self.actor, "escape\x1b[31m", "with\nnewline.txt")
        second = self.commit(self.actor, "long " * 80, "second.txt")
        self.push(self.actor)
        self.observe()
        lines = self.assert_alarm(self.run_guard(self.check_args()), first, second)
        self.assertIn("withnewline.txt", lines[0])
        self.assertIn("second.txt", lines[1])

    def test_force_push_alarms_even_when_approved(self):
        self.commit(self.gate, "trusted before rewrite")
        self.push(self.gate)
        rewritten = self.commit(self.actor, "approved rewrite")
        self.assert_clean(self.approve(rewritten))
        self.push(self.actor, rewrite=True)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), rewritten)

    def test_force_push_back_to_baseline_alarms(self):
        self.commit(self.gate, "trusted before rollback")
        self.push(self.gate)
        self.push(self.actor, rewrite=True)
        self.observe()
        self.assert_alarm(self.run_guard(self.check_args()), self.since)

    def test_gate_push_after_stray_still_alarms(self):
        stray = self.commit(self.actor, "before gate")
        self.push(self.actor)
        self.observe()
        self.git(self.gate, "merge", "--ff-only", TRACKING)
        self.commit(self.gate, "gate above stray")
        self.push(self.gate)
        self.assert_alarm(self.run_guard(self.check_args()), stray)

    def test_no_reflog(self):
        (self.gate / ".git" / "logs" / TRACKING).unlink()
        self.assert_unknown(self.run_guard(self.check_args()))

    def test_since_not_found(self):
        unused = self.commit(self.gate, "unpushed")
        self.assert_unknown(self.run_guard(self.check_args(since=unused)))

    def test_since_cannot_follow_moving_ref(self):
        stray = self.commit(self.actor, "direct change")
        self.push(self.actor)
        self.observe()
        self.assertEqual(self.git(self.gate, "rev-parse", TRACKING), stray)
        self.assert_unknown(self.run_guard(self.check_args(since=TRACKING)))

    def test_gap_in_reflog(self):
        self.commit(self.actor, "missing update")
        self.push(self.actor)
        self.observe()
        self.commit(self.actor, "next update")
        self.push(self.actor)
        self.observe()
        self.git(self.gate, "reflog", "delete", f"{TRACKING}@{{1}}")
        self.assert_unknown(self.run_guard(self.check_args()))

    def test_git_error(self):
        other = self.root / "not-a-checkout"
        other.mkdir()
        self.assert_unknown(self.run_guard(self.check_args(checkout=other)))

    def test_unreadable_approval_file(self):
        self.approved.unlink()
        self.assert_unknown(self.run_guard(self.check_args()))
        self.approved.mkdir()
        self.assert_unknown(self.run_guard(self.check_args()))

    def run_with_fetch_during_walk(self, *options):
        real_git = shlex.quote(shutil.which("git"))
        wrapper = self.root / "git"
        wrapper.write_text(
            "#!/bin/sh\n"
            'if [ "$3" = rev-list ]; then\n'
            f'    GIT_ALLOW_PROTOCOL=file {real_git} -C "$2" fetch origin || exit $?\n'
            "fi\n"
            f'exec {real_git} "$@"\n'
        )
        wrapper.chmod(0o755)
        return self.run_guard(
            [*self.check_args(), *options], PATH=f"{self.root}{os.pathsep}{os.defpath}"
        )

    def test_tip_moves_during_walk(self):
        approved_tip = self.commit(self.actor, "approved before check")
        self.assert_clean(self.approve(approved_tip))
        self.push(self.actor)
        self.observe()
        stray = self.commit(self.actor, "arrived during check")
        self.push(self.actor)
        self.assert_unknown(self.run_with_fetch_during_walk())
        self.assertEqual(self.git(self.gate, "rev-parse", TRACKING), stray)

    def test_loop_retries_when_tip_moves_during_walk(self):
        first = self.commit(self.actor, "stray before check")
        self.push(self.actor)
        self.observe()
        second = self.commit(self.actor, "stray during check")
        self.push(self.actor)
        result = self.run_with_fetch_during_walk("--loop", "0.01")
        self.assert_alarm(result, first, second)

    def test_loop_notices_later_push(self):
        args = [sys.executable, "-B", str(SCRIPT), *self.check_args(), "--loop", "0.05"]
        with subprocess.Popen(
            args, cwd=self.root, env=self.env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        ) as child:
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.communicate(timeout=0.5)
                stray = self.commit(self.actor, "appeared later")
                self.push(self.actor)
                self.observe()
                stdout, stderr = child.communicate(timeout=10)
                result = subprocess.CompletedProcess(args, child.returncode,
                                                     stdout, stderr)
                self.assert_alarm(result, stray)
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
