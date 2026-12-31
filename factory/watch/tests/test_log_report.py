import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROGRAM = Path(__file__).resolve().parents[1] / "log_report.py"
KEYS = ["days", "judged", "passed", "refused", "parked", "half_waited", "slowest", "skipped", "look_at"]
NOTHING = {"days": 0, "judged": 0, "passed": 0, "refused": 0, "parked": 0, "half_waited": None, "slowest": [],
           "skipped": 0, "look_at": []}
EXAMPLE = (b'{"time":"2026-01-05T05:21:14.841273+00:00","project":"one","part":"good",'
           b'"commit":"example-commit","verdict":"PASSED","seconds_waited":3.2,'
           b'"seconds_testing":1.038,"limit_hit":false,"error":null}')


def record(**changes):
    return {"time": "2026-01-05T05:21:14+00:00", "project": "one", "part": "good", "commit": "c1", "verdict": "PASSED",
            "seconds_waited": None, "seconds_testing": None, "limit_hit": False, "error": None, **changes}


def line(**changes):
    return json.dumps(record(**changes)).encode()


def failure(error="made-up failure", **changes):
    return line(**{"verdict": None, "part": None, "commit": None, "error": error, **changes})


def without(key):
    item = record()
    del item[key]
    return json.dumps(item).encode()


def raw_number(key, text):
    return line(**{key: "NUMBER"}).replace(b'"NUMBER"', text)


class LogReport(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()

    def start(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(PROGRAM), *map(str, args)],
                              capture_output=True, text=True, timeout=60, cwd=self.root)

    def report(self, days=60, folder=None):
        run = self.start(folder or self.logs, days)
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertTrue(run.stdout.endswith("\n"))
        self.assertEqual(len(run.stdout.splitlines()), 1)
        self.assertTrue(run.stdout.isascii())
        found = json.loads(run.stdout)
        self.assertEqual(list(found), KEYS)
        return found

    def save(self, *lines, day="2026-01-05"):
        (self.logs / f"{day}.jsonl").write_bytes(b"".join(item + b"\n" for item in lines))

    def of(self, *lines):
        self.save(*lines)
        return self.report()

    def assert_stops(self, *args):
        run = self.start(*args)
        self.assertEqual((run.returncode, run.stdout), (2, ""), args)
        self.assertEqual(len(run.stderr.splitlines()), 1, run.stderr[-500:])
        self.assertTrue(run.stderr.strip())
        self.assertNotIn("Traceback", run.stderr)

    # Counts

    def test_the_example_line(self):
        self.assertEqual(self.of(EXAMPLE), {
            **NOTHING, "days": 1, "judged": 1, "passed": 1, "half_waited": 4.2,
            "slowest": [{"project": "one", "part": "good", "seconds": 1.0}]})

    def test_an_empty_folder(self):
        self.assertEqual(self.report(), NOTHING)

    def test_an_empty_day_file_is_a_day(self):
        self.assertEqual(self.of(), {**NOTHING, "days": 1})

    def test_each_verdict_is_counted(self):
        found = self.of(line(), line(), line(), line(verdict="REFUSED"), line(verdict="REFUSED"),
                        line(verdict="PARKED"), failure())
        self.assertEqual([found[key] for key in KEYS[1:5]], [6, 3, 2, 1])
        self.assertEqual((found["half_waited"], found["slowest"], found["skipped"]), (None, [], 0))

    def test_empty_lines_are_not_counted_and_the_last_line_end_may_lack(self):
        (self.logs / "2026-01-05.jsonl").write_bytes(b"\n  \t\r\n" + line() + b"\r\n\n" + line())
        found = self.report()
        self.assertEqual((found["judged"], found["skipped"]), (2, 0))

    # Times

    def test_the_middle_wait(self):
        waits = [line(seconds_waited=8, seconds_testing=2.0), line(seconds_waited=0, seconds_testing=1),
                 line(seconds_waited=1.5, seconds_testing=0.5)]
        aside = [line(seconds_waited=90), line(seconds_testing=90), failure(seconds_waited=90, seconds_testing=90)]
        self.assertEqual(self.of(*waits, *aside)["half_waited"], 2.0)
        self.assertEqual(self.of(*waits, *aside, line(seconds_waited=3, seconds_testing=1))["half_waited"], 3.0)
        self.assertEqual(self.of(*aside)["half_waited"], None)

    def test_the_slowest_three(self):
        found = self.of(line(project="z", part="p", seconds_testing=5.04), line(project="a", part="p", seconds_testing=5.01),
                        line(project="a", part="q", seconds_testing=4), failure(part="late", seconds_testing=9.26),
                        failure(seconds_testing=99), line(part="none"))
        self.assertEqual(found["slowest"], [{"project": "one", "part": "late", "seconds": 9.3},
                                            {"project": "z", "part": "p", "seconds": 5.0},
                                            {"project": "a", "part": "p", "seconds": 5.0}])

    def test_ties_in_the_slowest(self):
        found = self.of(line(project="b", part="a", seconds_testing=5), line(project="a", part="c", seconds_testing=5),
                        line(project="a", part="b", seconds_testing=5, commit="c2"),
                        line(project="a", part="b", seconds_testing=5, commit=None))
        self.assertEqual([(item["project"], item["part"]) for item in found["slowest"]],
                         [("a", "b"), ("a", "b"), ("a", "c")])

    # Lines it cannot use

    def test_lines_it_cannot_use(self):
        bad = [b"not json", b"\xff\xfe", b"[" * 200000 + b"]" * 200000, b"[]", b'"text"', b"5", b"null", b"{}",
               line(more=float("nan")), line(more=[float("inf")]),
               without("time"), line(time=None), line(time=5), line(time=""), line(time="yesterday"),
               line(time="2026-01-05T05:21:14"), line(time="2026-01-05"),
               without("project"), line(project=None), line(project=5), line(project=""), line(project=" "),
               line(project="12-3"), line(project=["one"]),
               line(verdict="passed"), line(verdict=""), line(verdict=False), line(verdict=0), line(verdict=[]),
               line(verdict={"a": 1}),
               without("limit_hit"), line(limit_hit=None), line(limit_hit=0), line(limit_hit="true"),
               without("verdict"), failure(error=None), failure(error=""), failure(error=5),
               without("part"), line(part=None), line(part=""), line(part=5), line(verdict="PARKED", part=["good"])]
        for key in ("seconds_waited", "seconds_testing"):
            bad += [line(**{key: value}) for value in (-1, -0.5, True, False, "3", [], float("nan"), 10 ** 400)]
            bad += [raw_number(key, b"1e999"), failure(**{key: -1})]
        for item in bad:
            with self.subTest(item=item[:200]):
                self.assertEqual(self.of(item), {**NOTHING, "days": 1, "skipped": 1})
        found = self.of(*bad, line())
        self.assertEqual((found["judged"], found["skipped"]), (1, len(bad)))

    def test_lines_that_look_odd_but_are_fine(self):
        good = [line(time="2026-01-05T05:21:14Z"), line(time="2026-01-05T05:21:14-07:00"), line(project="7a"),
                line(project="é"), line(more={"a": [1]}), line(commit=None), line(commit=[]), line(error=5),
                line(error=[]), without("commit"), without("error"), without("seconds_waited"),
                line(seconds_waited=0, seconds_testing=0)]
        found = self.of(*good, failure(part=5, limit_hit=True), failure(part=[], commit={}))
        self.assertEqual((found["judged"], found["skipped"], found["look_at"]), (len(good), 0, []))

    def test_only_the_byte_n_ends_a_line(self):
        item = json.dumps(record(error="a\u2028b\u0085c"), ensure_ascii=False).encode()
        found = self.of(item, item)
        self.assertEqual((found["judged"], found["skipped"]), (2, 0))

    # Sentences

    def test_all_sentences_in_order(self):
        found = self.of(
            line(project="two", part="b", limit_hit=True), line(project="two", part="b", limit_hit=True),
            line(part="z", limit_hit=True), failure(part="a", limit_hit=True), failure(limit_hit=True, error="no part"),
            line(part="r", verdict="REFUSED", commit="c1"), line(part="r", verdict="REFUSED", commit="c1"),
            line(part="r", verdict="REFUSED", commit="c2"), line(part="r", verdict="PARKED", commit="c3"),
            line(part="s", verdict="REFUSED", commit="c1"), line(part="s", verdict="REFUSED", commit="c1"),
            line(part="t", verdict="REFUSED", commit="c1"), line(part="t", verdict="REFUSED", commit=None),
            line(project="two", part="t", verdict="REFUSED", commit="c2"),
            failure("net"), failure("net"), failure("net", project="two"),
            *[failure("disk full", project="two")] * 3, *[failure("late")] * 2, line(error="late"),
            *[failure("early")] * 4,
            line(project="two", part="a", seconds_testing=240), line(part="y", seconds_testing=239.9),
            line(part="x", seconds_testing=245), line(part="x", seconds_testing=251.7), failure(part="w", seconds_testing=299))
        self.assertEqual(found["skipped"], 0)
        self.assertEqual(found["look_at"], [
            "one: part a hit a limit 1 time",
            "one: part z hit a limit 1 time",
            "two: part b hit a limit 2 times",
            "one: part r was refused 2 times",
            "one: the same failure came 4 times: early",
            "one: the same failure came 3 times: late",
            "two: the same failure came 3 times: disk full",
            "one: part w took 299 seconds to test, close to the limit of 300",
            "one: part x took 252 seconds to test, close to the limit of 300",
            "two: part a took 240 seconds to test, close to the limit of 300"])

    def test_the_failure_text_is_cut_after_counting(self):
        start = "x" * 119 + "\n"
        found = self.of(*[failure(start + "y")] * 3, *[failure(start + "z")] * 4, *[failure(start + "w")] * 2)
        self.assertEqual(found["look_at"], [f"one: the same failure came {n} times: " + "x" * 119 + " " for n in (3, 4)])

    def test_control_characters_become_spaces(self):
        found = self.of(*[failure("a\tb\u0085c\x1bd\x7fe\r\nf é")] * 3)
        self.assertEqual(found["look_at"], ["one: the same failure came 3 times: a b c d e  f é"])

    def test_half_a_character_does_not_break_it(self):
        found = self.of(*[failure("bad \ud800")] * 3)
        self.assertEqual(found["look_at"], ["one: the same failure came 3 times: bad \ud800"])

    def test_counts_go_across_days(self):
        for day in ("2026-01-05", "2026-01-06", "2026-01-07"):
            self.save(failure("net"), day=day)
        self.assertEqual(self.report(3)["look_at"], ["one: the same failure came 3 times: net"])
        self.assertEqual(self.report(2)["look_at"], [])

    # Files

    def test_the_newest_days_by_name(self):
        self.save(line(), day="2025-12-31")
        self.save(line(verdict="REFUSED"), day="2026-01-02")
        self.save(line(verdict="PARKED"), day="2026-01-10")
        for days, counts in ((1, [1, 1, 0, 0, 1]), (2, [2, 2, 0, 1, 1]), (3, [3, 3, 1, 1, 1]), (60, [3, 3, 1, 1, 1])):
            found = self.report(days)
            self.assertEqual([found[key] for key in KEYS[:5]], counts)

    def test_everything_else_is_passed_over(self):
        self.save(line())
        for name in ("2026-02-30.jsonl", "2026-13-01.jsonl", "0000-01-01.jsonl", "2026-2-03.jsonl", "2026-02-04.JSONL",
                     "2026-02-05.jsonl.gz", "x2026-02-06.jsonl", "2026-02-07.json", "20260208.jsonl", "notes.jsonl",
                     "\uff12\uff10\uff12\uff16-02-09.jsonl"):
            (self.logs / name).write_bytes(line() + b"\n")
        outside = self.root / "outside.jsonl"
        outside.write_bytes(line() + b"\n")
        (self.logs / "2026-03-01.jsonl").symlink_to(outside)
        (self.logs / "2026-03-02.jsonl").symlink_to(self.root / "missing")
        (self.logs / "2026-03-03.jsonl").mkdir()
        os.mkfifo(self.logs / "2026-03-04.jsonl")
        for days in (1, 60):
            found = self.report(days)
            self.assertEqual((found["days"], found["judged"], found["skipped"]), (1, 1, 0))

    def test_it_changes_nothing(self):
        self.save(line(), b"not json")

        def look():
            return {str(path.relative_to(self.root)): (path.lstat().st_mode, path.lstat().st_mtime_ns,
                                                       path.read_bytes() if path.is_file() else None)
                    for path in self.root.rglob("*")}
        before = look()
        self.report()
        self.assertEqual(look(), before)

    # When it stops

    def test_wrong_arguments(self):
        self.save(line())
        for args in ((), (self.logs,), (self.logs, 1, 1), ("--help",), ("-h", 1), (1, self.logs)):
            self.assert_stops(*args)

    def test_a_wrong_days(self):
        self.save(line())
        for days in ("0", "61", "-1", "+5", "1.5", "five", "", " 5", "5\n", "1_0", "\uff15", "9" * 5000):
            with self.subTest(days=days[:20]):
                self.assert_stops(self.logs, days)

    def test_a_wrong_folder(self):
        self.save(line())
        link = self.root / "link"
        link.symlink_to(self.logs)
        for folder in (self.root / "missing", self.root / "two\nlines", self.logs / "2026-01-05.jsonl", link, f"{link}/"):
            with self.subTest(folder=str(folder)):
                self.assert_stops(folder, 5)
        self.assertEqual(self.report(folder=f"{self.logs}/")["judged"], 1)

    def test_a_link_higher_up_is_fine(self):
        self.save(line())
        (self.root / "up").symlink_to(self.root)
        self.assertEqual(self.report(folder=self.root / "up" / "logs")["judged"], 1)

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_a_day_file_it_cannot_read_stops_it(self):
        self.save(line())
        self.save(line(), day="2026-01-06")
        closed = self.logs / "2026-01-06.jsonl"
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o600)
        self.assert_stops(self.logs, 5)


if __name__ == "__main__":
    unittest.main()
