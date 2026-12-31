"""Behaviour tests for the factory gate. Each test builds a throwaway GitHub stand-in
(a bare repo) and a clone, pushes a worker branch, and runs the real gate on it."""
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).with_name("gate.py")
LINE = "factory/popcorn-line"
TASKS = {
    "schema": 1,
    "line_branch": LINE,
    "tasks": [
        {"id": "hello", "files": ["app/hello.py", "app/tests/"], "needs": [],
         "done": "python3 -I app/tests/test_hello.py"},
        {"id": "second", "files": ["app/second.py"], "needs": ["hello"],
         "done": "python3 -I -c pass"},
    ],
}
GOOD_TEST = "import sys\nsys.path.insert(0, 'app')\nimport hello\nassert hello.hi() == 'hi'\n"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.origin, self.work = root / "origin.git", root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", LINE, str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.work)], check=True, capture_output=True)
        git(self.work, "config", "user.email", "gate@test")
        git(self.work, "config", "user.name", "gate test")
        git(self.work, "checkout", "-q", "-b", LINE)
        self.write("factory/tasks.json", json.dumps(TASKS))
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", "line start")
        git(self.work, "push", "-q", "origin", LINE)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = self.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def push_branch(self, name, files, base=None):
        git(self.work, "checkout", "-q", "-B", name, base or "origin/" + LINE)
        for rel, text in files.items():
            self.write(rel, text)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", name)
        git(self.work, "push", "-q", "-f", "origin", name)

    def gate(self):
        entry = [str(GATE)]
        if sys.platform.startswith("linux"):
            # Keep exercising the legacy execution path, including its host-side
            # fixtures. test_tester.py exercises the Linux poll with a fake wall.
            harness = (
                f"import sys; sys.path.insert(0, {str(GATE.parent)!r}); "
                "import gate; gate.LINUX = False; sys.exit(gate.main())"
            )
            entry = ["-c", harness]
        out = subprocess.run([sys.executable, "-B", *entry, "poll", "--repo", str(self.work), "--line", LINE],
                             capture_output=True, text=True)
        git(self.work, "fetch", "-q", "origin")
        return out

    def verdict(self, task):
        return json.loads(git(self.work, "show", f"origin/{LINE}:factory/verdicts/{task}.json"))

    def on_line(self, rel):
        return subprocess.run(["git", "-C", str(self.work), "cat-file", "-e", f"origin/{LINE}:{rel}"],
                              capture_output=True).returncode == 0

    def test_on_plan_work_passes_and_lands_on_the_line(self):
        self.push_branch("dot/hello", {"app/hello.py": "def hi():\n    return 'hi'\n", "app/tests/test_hello.py": GOOD_TEST})
        self.gate()
        self.assertEqual(self.verdict("hello")["verdict"], "PASSED")
        self.assertTrue(self.on_line("app/hello.py"))
        try:
            probe = subprocess.run(
                ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", "/usr/bin/true"],
                capture_output=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            probe = None
        if probe is not None and probe.returncode == 0:
            self.assertTrue(self.verdict("hello")["check_ran_without_network"])

    def assert_no_assembled_branch(self):
        for repo in (self.work, self.origin):
            result = subprocess.run(
                ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", "refs/heads/factory/assembled"]
            )
            self.assertEqual(result.returncode, 1)

    def test_no_assembly_without_passed_tasks(self):
        head = git(self.origin, "rev-parse", LINE)
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(git(self.origin, "rev-parse", LINE), head)
        self.assertFalse(self.on_line("factory/verdicts/_assembly.json"))
        self.assert_no_assembled_branch()

    def test_parking_without_passed_tasks_reports_waiting(self):
        for content in ("first", "second"):
            self.push_branch("dot/hello", {"app/extra.py": content})
            self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("hello")["verdict"], "PARKED")
        verdict = self.verdict("_assembly")
        self.assertEqual(verdict["status"], "WAITING")
        self.assertEqual(verdict["tasks"], [])
        self.assertEqual(verdict["blocked"], {"second": ["hello"]})
        self.assert_no_assembled_branch()

    def test_waiting_assembly_second_poll_is_idle(self):
        for content in ("first", "second"):
            self.push_branch("dot/hello", {"app/extra.py": content})
            self.assertEqual(self.gate().returncode, 0)
        head = git(self.origin, "rev-parse", LINE)
        self.assertEqual(self.verdict("_assembly")["status"], "WAITING")
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(git(self.origin, "rev-parse", LINE), head)
        self.assert_no_assembled_branch()

    def test_file_outside_the_task_is_refused_and_not_merged(self):
        self.push_branch("dot/hello", {"app/hello.py": "def hi():\n    return 'hi'\n",
                                       "app/tests/test_hello.py": GOOD_TEST, "app/extra.py": "x = 1\n"})
        self.gate()
        v = self.verdict("hello")
        self.assertEqual(v["verdict"], "REFUSED")
        self.assertIn("app/extra.py", " ".join(v["faults"]))
        self.assertFalse(self.on_line("app/hello.py"))

    def test_worker_cannot_change_its_own_rules(self):
        loose = json.loads(json.dumps(TASKS))
        loose["tasks"][0]["files"].append("factory/")
        self.push_branch("dot/hello", {"app/hello.py": "def hi():\n    return 'hi'\n",
                                       "app/tests/test_hello.py": GOOD_TEST, "factory/tasks.json": json.dumps(loose)})
        self.gate()
        self.assertEqual(self.verdict("hello")["verdict"], "REFUSED")

    def test_failing_done_check_is_refused(self):
        self.push_branch("dot/hello", {"app/hello.py": "def hi():\n    return 'no'\n", "app/tests/test_hello.py": GOOD_TEST})
        self.gate()
        self.assertEqual(self.verdict("hello")["verdict"], "REFUSED")
        self.assertFalse(self.on_line("app/hello.py"))

    def test_task_not_on_the_plan_is_refused(self):
        self.push_branch("dot/surprise", {"app/surprise.py": "x = 1\n"})
        self.gate()
        self.assertEqual(self.verdict("surprise")["verdict"], "REFUSED")
        self.assertFalse(self.on_line("app/surprise.py"))

    def test_task_waits_for_the_task_it_needs(self):
        self.push_branch("dot/second", {"app/second.py": "x = 1\n"})
        self.gate()
        self.assertEqual(self.verdict("second")["verdict"], "REFUSED")
        self.push_branch("dot/hello", {"app/hello.py": "def hi():\n    return 'hi'\n", "app/tests/test_hello.py": GOOD_TEST})
        self.gate()
        self.push_branch("dot/second", {"app/second.py": "x = 2\n"})
        self.gate()
        self.assertEqual(self.verdict("second")["verdict"], "PASSED")

    def test_passed_task_stays_passed_when_pushed_again(self):
        good = {"app/hello.py": "def hi():\n    return 'hi'\n", "app/tests/test_hello.py": GOOD_TEST}
        self.push_branch("dot/hello", good)
        self.gate()
        self.push_branch("dot/hello", {**good, "app/extra.py": "x = 1\n"})
        self.gate()
        v = self.verdict("hello")
        self.assertEqual(v["verdict"], "PASSED")
        self.assertEqual(len(v["refused_after_pass"]), 1)
        self.assertFalse(self.on_line("app/extra.py"))
        head = git(self.work, "rev-parse", "origin/" + LINE)
        self.gate()
        self.assertEqual(git(self.work, "rev-parse", "origin/" + LINE), head)

        self.push_branch("dot/hello", {**good, "app/extra.py": "x = 2\n"})
        second = git(self.work, "rev-parse", "HEAD")
        self.assertEqual(self.gate().returncode, 0)
        verdict = self.verdict("hello")
        self.assertEqual(verdict["verdict"], "PASSED")
        self.assertEqual(verdict["commit"], v["commit"])
        self.assertEqual(verdict["refused_after_pass"], [*v["refused_after_pass"], second])
        self.assertFalse(self.on_line("app/extra.py"))

    def test_same_push_is_judged_once(self):
        self.push_branch("dot/surprise", {"app/surprise.py": "x = 1\n"})
        self.gate()
        head = git(self.work, "rev-parse", "origin/" + LINE)
        self.gate()
        self.assertEqual(git(self.work, "rev-parse", "origin/" + LINE), head)

    def seed_assembly(self, first, second):
        """Record judged commits independently of the worker refs and the line tree."""
        tasks = [
            {"id": "second", "done": second[1]},
            {"id": "hello", "done": first[1]},
        ]
        files = {"factory/tasks.json": json.dumps({"tasks": tasks})}
        commits = {}
        for task, changes in (("hello", first[0]), ("second", second[0])):
            self.push_branch(task, changes)
            sha = git(self.work, "rev-parse", "HEAD")
            commits[task] = sha
            files[f"factory/verdicts/{task}.json"] = json.dumps(
                {"task": task, "verdict": "PASSED", "commit": sha}
            )
        self.push_branch(LINE, files)
        return commits

    def test_assembly_merges_judged_commits_in_plan_order_and_second_poll_is_idle(self):
        log = self.work.parent / "done.log"

        def done(task):
            entry = task + "\n"
            code = (
                "from pathlib import Path; "
                "assert Path('hello.txt').is_file() and Path('second.txt').is_file(); "
                f"open({str(log)!r}, 'a').write({entry!r})"
            )
            return "python3 -I -c " + shlex.quote(code)

        commits = self.seed_assembly(
            ({"hello.txt": "hello"}, done("hello")),
            ({"second.txt": "second"}, done("second")),
        )
        base = git(self.work, "rev-parse", "origin/" + LINE)
        git(self.work, "branch", "main", base)
        self.assertEqual(self.gate().returncode, 0)
        verdict = self.verdict("_assembly")
        self.assertEqual(verdict["status"], "PASSED")
        self.assertEqual(verdict["inputs"], commits)
        self.assertEqual(verdict["tasks"], ["second", "hello"])
        assembled = git(self.work, "rev-parse", "factory/assembled")
        self.assertEqual(verdict["commit"], assembled)
        self.assertEqual(git(self.work, "rev-parse", "factory/assembled^2"), commits["hello"])
        self.assertEqual(git(self.work, "rev-parse", "factory/assembled^^2"), commits["second"])
        self.assertEqual(git(self.work, "rev-parse", "factory/assembled^^"), base)
        self.assertEqual(git(self.work, "rev-parse", "main"), base)
        self.assertEqual(log.read_text().splitlines(), ["second", "hello"])
        head = git(self.work, "rev-parse", "origin/" + LINE)
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(log.read_text().splitlines(), ["second", "hello"])
        self.assertEqual(git(self.work, "rev-parse", "origin/" + LINE), head)
        self.assertEqual(git(self.work, "rev-parse", "factory/assembled"), assembled)

    def test_assembly_reports_merge_clash(self):
        self.seed_assembly(
            ({"shared.txt": "hello"}, "python3 -I -c pass"),
            ({"shared.txt": "second"}, "python3 -I -c pass"),
        )
        self.assertEqual(self.gate().returncode, 0)
        verdict = self.verdict("_assembly")
        self.assertEqual(verdict["status"], "REFUSED")
        self.assertEqual(verdict["clash"], {"tasks": ["second", "hello"], "files": ["shared.txt"]})
        self.assert_no_assembled_branch()

    def test_clash_includes_task_already_landed_on_line(self):
        start = git(self.work, "rev-parse", "HEAD")
        self.push_branch(LINE, {"factory/tasks.json": json.dumps({"tasks": [
            {"id": "hello", "files": ["shared.txt"], "done": "python3 -I -c pass"},
            {"id": "second", "done": "python3 -I -c pass"},
        ]})})
        self.push_branch("dot/hello", {"shared.txt": "hello"})
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("hello")["verdict"], "PASSED")
        assembled = git(self.work, "rev-parse", "factory/assembled")
        self.push_branch("second", {"shared.txt": "second"}, base=start)
        self.push_branch(LINE, {"factory/verdicts/second.json": json.dumps(
            {"verdict": "PASSED", "commit": git(self.work, "rev-parse", "HEAD")}
        )})
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("_assembly")["clash"],
                         {"tasks": ["hello", "second"], "files": ["shared.txt"]})
        for repo in (self.work, self.origin):
            self.assertEqual(git(repo, "rev-parse", "factory/assembled"), assembled)

    def test_clash_excludes_task_that_only_inherited_file(self):
        self.push_branch("hello", {"shared.txt": "hello"})
        self.push_branch("second", {"second.txt": "second"}, base="hello")
        self.push_branch("third", {"shared.txt": "third"})
        tasks = [
            {"id": "hello", "done": "python3 -I -c pass"},
            {"id": "second", "needs": ["hello"], "done": "python3 -I -c pass"},
            {"id": "third", "done": "python3 -I -c pass"},
        ]
        files = {"factory/tasks.json": json.dumps({"tasks": tasks})}
        for task in tasks:
            task_id = task["id"]
            files[f"factory/verdicts/{task_id}.json"] = json.dumps(
                {"verdict": "PASSED", "commit": git(self.work, "rev-parse", task_id)}
            )
        self.push_branch(LINE, files)
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("_assembly")["clash"],
                         {"tasks": ["hello", "third"], "files": ["shared.txt"]})

    def test_done_command_fails_only_on_combined_tree(self):
        done = """python3 -I -c "from pathlib import Path; assert not Path('hello.txt').exists(), 'combined failure'" """
        self.push_branch(LINE, {"factory/tasks.json": json.dumps({"tasks": [
            {"id": "second", "files": ["second.txt"], "done": done},
            {"id": "hello", "files": ["hello.txt"], "done": "python3 -I -c pass"},
        ]})})
        self.push_branch("dot/second", {"second.txt": "second"})
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("second")["verdict"], "PASSED")
        self.assertEqual(self.verdict("_assembly")["status"], "PASSED")
        assembled = git(self.work, "rev-parse", "factory/assembled")
        self.push_branch("dot/hello", {"hello.txt": "hello"})
        self.assertEqual(self.gate().returncode, 0)
        verdict = self.verdict("_assembly")
        self.assertEqual(verdict["status"], "REFUSED")
        self.assertIn("combined failure", verdict["failures"]["second"])
        for repo in (self.work, self.origin):
            self.assertEqual(git(repo, "rev-parse", "factory/assembled"), assembled)

    def test_parked_task_ignores_third_push_and_blocks_dependant(self):
        tasks = [*TASKS["tasks"],
                 {"id": "fourth", "needs": ["third"], "done": "python3 -I -c pass"},
                 {"id": "third", "needs": ["second"], "done": "python3 -I -c pass"},
                 {"id": "independent", "files": ["independent.txt"], "done": "python3 -I -c pass"}]
        self.push_branch(LINE, {"factory/tasks.json": json.dumps({"tasks": tasks})})
        self.push_branch("dot/independent", {"independent.txt": "independent"})
        self.assertEqual(self.gate().returncode, 0)
        self.push_branch("dot/hello", {"app/extra.py": "first"})
        first = git(self.work, "rev-parse", "HEAD")
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("hello")["verdict"], "REFUSED")
        self.push_branch("dot/hello", {"app/extra.py": "second"})
        second = git(self.work, "rev-parse", "HEAD")
        self.assertEqual(self.gate().returncode, 0)
        parked = self.verdict("hello")
        self.assertEqual(parked["verdict"], "PARKED")
        self.assertEqual(parked["refused_commits"], [first, second])
        self.assertTrue(parked["reason"])
        blocked = self.verdict("_assembly")["blocked"]
        self.assertEqual({"second": blocked["second"]}, {"second": ["hello"]})
        self.assertEqual(blocked, {"second": ["hello"], "third": ["hello"], "fourth": ["hello"]})
        head = git(self.work, "rev-parse", "origin/" + LINE)
        self.push_branch("dot/hello", {"app/hello.py": "def hi(): return 'hi'\n",
                                       "app/tests/test_hello.py": GOOD_TEST})
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("hello"), parked)
        self.assertEqual(git(self.work, "rev-parse", "origin/" + LINE), head)


    def test_deleting_parked_verdict_reopens_task(self):
        for content in ("first", "second"):
            self.push_branch("dot/hello", {"app/extra.py": content})
            self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.verdict("hello")["verdict"], "PARKED")
        git(self.work, "checkout", "-q", "-B", LINE, "origin/" + LINE)
        git(self.work, "rm", "factory/verdicts/hello.json")
        git(self.work, "commit", "-q", "-m", "reopen hello")
        git(self.work, "push", "-q", "origin", LINE)
        self.push_branch("dot/hello", {"app/hello.py": "def hi(): return 'hi'\n",
                                       "app/tests/test_hello.py": GOOD_TEST})
        self.assertEqual(self.gate().returncode, 0)
        self.assertTrue(self.on_line("app/hello.py"))
        self.assertEqual(self.verdict("hello")["verdict"], "PASSED")


if __name__ == "__main__":
    unittest.main()
