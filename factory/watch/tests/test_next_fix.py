import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROGRAM = Path(__file__).resolve().parents[1] / "next_fix.py"
KEYS = ["key", "again", "sentence", "order", "left", "unknown"]
SAMPLE = (b'{"days": 1, "judged": 71, "passed": 54, "refused": 17, "parked": 0, "half_waited": 5.2, "slowest": [], '
          b'"skipped": 0, "look_at": ["one: part faker hit a limit 3 times", "two: part hog hit a limit 1 time", '
          b'"one: part faker was refused 3 times", "one: the same failure came 10 times: Gate poll failed closed", '
          b'"one: the same failure came 6 times: Git could not read remote tips", '
          b'"main: part _assembly took 303 seconds to test, close to the limit of 300"]}')
NOW = "2026-01-13T05:21:14+00:00"
EIGHT_DAYS_AGO = "2026-01-05T05:21:14+00:00"
YESTERDAY = "2026-01-12T05:21:14+00:00"
AGAIN = "This was tried before and came back. Find out why the last repair did not hold."
WORDS = {
    "failure": "Find the first cause of this failure and mend it there. A test must show the failure before the repair "
               "and pass after it.",
    "limit": "Find out what this part uses too much of. Mend the part. Do not raise the limit.",
    "slow": "Make this test finish well under the limit. Do not drop or weaken a test and do not raise the limit.",
    "refused": "Read why it was refused each time. Mend the plan or the instructions if they misled the builder. "
               "Do not weaken a test.",
}


def failure(text, times=3):
    return f"one: the same failure came {times} times: {text}"


def limit(part, times=3):
    return f"one: part {part} hit a limit {times} times"


def slow(part, seconds=250):
    return f"one: part {part} took {seconds} seconds to test, close to the limit of 300"


def refused(part, times=3):
    return f"one: part {part} was refused {times} times"


def nothing(unknown=0):
    return {"key": None, "again": False, "sentence": None, "order": None, "left": 0, "unknown": unknown}


class NextFix(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.report = self.root / "report.json"
        self.done = self.root / "done.jsonl"
        self.report.write_bytes(SAMPLE)

    def say(self, *look_at):
        self.report.write_text(json.dumps({"look_at": list(look_at)}), encoding="utf-8")

    def ordered(self, *pairs):
        self.done.write_text("".join(json.dumps({"key": key, "time": time}) + "\n" for key, time in pairs),
                             encoding="utf-8")

    def start(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(PROGRAM), *map(str, args)],
                              capture_output=True, text=True, timeout=60, cwd=self.root)

    def pick(self, project="one", now=NOW, report=None, done=None):
        run = self.start(report or self.report, done or self.done, project, now)
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertTrue(run.stdout.endswith("\n"))
        self.assertEqual(len(run.stdout.splitlines()), 1)
        self.assertTrue(run.stdout.isascii())
        found = json.loads(run.stdout)
        self.assertEqual(list(found), KEYS)
        self.assertEqual(run.stdout, json.dumps(found) + "\n")
        return found

    def assert_stops(self, *args):
        run = self.start(*(args or (self.report, self.done, "one", NOW)))
        self.assertEqual((run.returncode, run.stdout), (2, ""))
        self.assertNotIn("Traceback", run.stderr)
        self.assertTrue(run.stderr.strip())
        self.assertTrue(run.stderr.endswith("\n"))
        self.assertEqual(len(run.stderr.splitlines()), 1)

    def assert_unknown(self, *entries):
        for entry in entries:
            with self.subTest(entry=entry):
                self.say(entry)
                self.assertEqual(self.pick(), nothing(unknown=1))

    # The sample

    def test_the_sample_for_each_project(self):
        sentence = "one: the same failure came 10 times: Gate poll failed closed"
        self.assertEqual(self.pick(), {
            "key": "failure|Gate poll failed closed", "again": False, "sentence": sentence,
            "order": f"Repair wanted: {sentence}.\n{WORDS['failure']}", "left": 3, "unknown": 0})
        sentence = "two: part hog hit a limit 1 time"
        self.assertEqual(self.pick("two"), {
            "key": "limit|hog", "again": False, "sentence": sentence,
            "order": f"Repair wanted: {sentence}.\n{WORDS['limit']}", "left": 0, "unknown": 0})
        sentence = "main: part _assembly took 303 seconds to test, close to the limit of 300"
        self.assertEqual(self.pick("main"), {
            "key": "slow|_assembly", "again": False, "sentence": sentence,
            "order": f"Repair wanted: {sentence}.\n{WORDS['slow']}", "left": 0, "unknown": 0})
        self.assertEqual(self.pick("three"), nothing())

    def test_the_sample_one_order_after_another(self):
        keys = ["failure|Gate poll failed closed", "failure|Git could not read remote tips", "limit|faker",
                "refused|faker"]
        for number, key in enumerate(keys):
            self.ordered(*((earlier, YESTERDAY) for earlier in keys[:number]))
            found = self.pick()
            self.assertEqual((found["key"], found["again"], found["left"]), (key, False, 3 - number))
        self.ordered(*((key, YESTERDAY) for key in keys))
        self.assertEqual(self.pick(), nothing())

    def test_a_repair_that_came_back(self):
        for sentence, key in ((failure("bad"), "failure|bad"), (limit("p"), "limit|p"), (slow("p"), "slow|p"),
                              (refused("p"), "refused|p")):
            with self.subTest(key=key):
                self.say(sentence)
                self.ordered((key, EIGHT_DAYS_AGO))
                self.assertEqual(self.pick(), {
                    "key": key, "again": True, "sentence": sentence,
                    "order": f"Repair wanted: {sentence}.\n{AGAIN}\n{WORDS[key.split('|')[0]]}",
                    "left": 0, "unknown": 0})

    # Which one it picks

    def test_the_kind_comes_first(self):
        self.say(refused("a", 900), slow("a", 299), limit("a", 50), failure("a", 3))
        for key in ("failure|a", "limit|a", "slow|a", "refused|a"):
            self.assertEqual(self.pick()["key"], key)
            with self.done.open("a", encoding="utf-8") as file:
                file.write(json.dumps({"key": key, "time": YESTERDAY}) + "\n")
        self.assertEqual(self.pick(), nothing())

    def test_then_the_largest_number(self):
        self.say(limit("a", 9), limit("b", 10), limit("c", 2))
        self.assertEqual(self.pick()["key"], "limit|b")

    def test_then_the_key_in_plain_text_order(self):
        self.say(limit("b"), limit("\u00e9"), limit("a"), limit("B"))
        self.assertEqual(self.pick()["key"], "limit|B")

    def test_two_sentences_with_one_key(self):
        self.say(limit("a", 2), limit("a", 5))
        found = self.pick()
        self.assertEqual((found["sentence"], found["left"]), (limit("a", 5), 1))
        self.say("one: part a hit a limit 1 times", "one: part a hit a limit 1 time")
        self.assertEqual(self.pick()["sentence"], "one: part a hit a limit 1 times")
        self.say("one: part a hit a limit 1 time", "one: part a hit a limit 1 times")
        self.assertEqual(self.pick()["sentence"], "one: part a hit a limit 1 time")
        self.ordered(("limit|a", YESTERDAY))
        self.assertEqual(self.pick(), nothing())

    def test_eight_days(self):
        self.say(limit("a"))
        for time, waiting in ((EIGHT_DAYS_AGO, True), ("2026-01-05T05:21:14.000001+00:00", False),
                              ("2026-01-05T05:21:13.999999+00:00", True), (YESTERDAY, False), (NOW, False),
                              ("2026-01-13T05:21:15+00:00", False), ("2030-01-01T00:00:00+00:00", False),
                              ("2026-01-05T07:21:14+02:00", True), ("2026-01-05T05:21:14-02:00", False),
                              ("2026-01-05T05:21:14Z", True), ("2020-01-01T00:00:00+00:00", True)):
            with self.subTest(time=time):
                self.ordered(("limit|a", time))
                found = self.pick()
                self.assertEqual((found["key"], found["again"]), ("limit|a", True) if waiting else (None, False))

    def test_the_first_and_last_years(self):
        self.say(limit("a"))
        early, late = "0001-01-02T00:00:00+00:00", "9999-12-31T23:59:59+00:00"
        for now, time, key in ((early, early, None), (late, early, "limit|a"), (early, late, None),
                               (late, "9999-12-30T00:00:00-23:00", None),
                               ("0001-01-01T00:00:00+23:00", "0001-01-01T00:00:00+23:00", None)):
            with self.subTest(now=now, time=time):
                self.ordered(("limit|a", time))
                self.assertEqual(self.pick(now=now)["key"], key)

    def test_one_late_order_is_enough_to_leave_it_out(self):
        self.say(limit("a"), refused("b"))
        for times in ((EIGHT_DAYS_AGO, YESTERDAY), (YESTERDAY, EIGHT_DAYS_AGO)):
            self.ordered(*(("limit|a", time) for time in times))
            found = self.pick()
            self.assertEqual((found["key"], found["left"]), ("refused|b", 0))

    def test_only_the_same_key_counts(self):
        self.say(limit("a", 7))
        self.ordered(("limit|A", YESTERDAY), ("slow|a", YESTERDAY), ("a", YESTERDAY), ("", YESTERDAY),
                     (limit("a", 7), YESTERDAY))
        found = self.pick()
        self.assertEqual((found["key"], found["again"]), ("limit|a", False))

    # The sentences

    def test_only_the_exact_project(self):
        self.say("One: part a hit a limit 3 times", "one : part a hit a limit 3 times", " one: part a hit a limit 3 times",
                 "one:part a hit: a limit 3 times", "two: one: part a hit a limit 3 times", "two: rubbish")
        self.assertEqual(self.pick(), nothing())
        self.say("a: b: part a hit a limit 3 times")
        self.assertEqual(self.pick("a: b"), nothing())
        self.assertEqual(self.pick("a"), nothing(unknown=1))
        for name in ("--help", "-h", "two words", "\u00e9"):
            with self.subTest(name=name):
                self.say(f"{name}: part a hit a limit 3 times")
                self.assertEqual(self.pick(name)["key"], "limit|a")

    def test_names_and_texts_can_hold_anything(self):
        for sentence, key in ((limit("a b  c"), "limit|a b  c"), (limit("a: b|c"), "limit|a: b|c"),
                              (limit("a hit a limit 2 times", 5), "limit|a hit a limit 2 times"),
                              (refused("a hit a limit 2 times"), "refused|a hit a limit 2 times"),
                              (failure("one: part a hit a limit 3 times"), "failure|one: part a hit a limit 3 times"),
                              (failure(" ends with a stop. "), "failure| ends with a stop. "),
                              (failure("\u00e9\u2028\ud800"), "failure|\u00e9\u2028\ud800")):
            with self.subTest(key=key):
                self.say(sentence)
                found = self.pick()
                self.assertEqual((found["key"], found["sentence"]), (key, sentence))
                self.assertTrue(found["order"].startswith(f"Repair wanted: {sentence}.\n"))

    def test_control_characters(self):
        self.say(failure("a\nb\r\n\tc\x00d\x7fe\u0085f\u2028g\n"))
        found = self.pick()
        shown = failure("a b   c d e f\u2028g ")
        self.assertEqual(found["key"], "failure|a\nb\r\n\tc\x00d\x7fe\u0085f\u2028g\n")
        self.assertEqual(found["sentence"], shown)
        self.assertEqual(found["order"], f"Repair wanted: {shown}.\n{WORDS['failure']}")
        self.ordered((found["key"], YESTERDAY))
        self.assertEqual(self.pick(), nothing())
        self.say(slow("a\nb"))
        found = self.pick()
        self.assertEqual((found["key"], found["sentence"]), ("slow|a\nb", slow("a b")))

    def test_numbers(self):
        self.say(limit("a", 999999999), limit("b", 1))
        self.assertEqual(self.pick()["left"], 1)
        for number in ("0", "03", "-1", "+3", "1.5", "1,000", "", " 3", "three", "\u0663", "1234567890", "9" * 5000):
            self.assert_unknown(failure("a", number), limit("a", number), slow("a", number), refused("a", number))

    def test_sentences_in_none_of_the_forms(self):
        self.assert_unknown("one: ", "one: rubbish", "one: part a", limit(""), slow(""), refused(""), failure(""),
                            "one: part a hit a limit 2 time", "one: part a was refused 1 time",
                            "one: the same failure came 1 time: a", "one: Part a hit a limit 3 times",
                            "one: part a took 250 seconds to test, close to the limit of 200",
                            limit("a") + ".", limit("a") + "\n", refused("a") + "\n", slow("a") + "\n",
                            "one:  part a hit a limit 3 times")

    def test_entries_that_are_no_sentence(self):
        self.assert_unknown("", "one", "one:", "one:part a hit a limit 3 times", None, True, 5, 1.5, [], [limit("a")], {},
                            {"one": limit("a")})

    def test_unknown_is_counted_beside_the_pick(self):
        self.say("one: rubbish", limit("a"), 5, "no project", "two: rubbish", refused("b"), "one: rubbish")
        found = self.pick()
        self.assertEqual((found["key"], found["left"], found["unknown"]), ("limit|a", 1, 4))

    # The files

    def test_an_empty_report_list(self):
        self.say()
        self.assertEqual(self.pick(), nothing())

    def test_a_wrong_report(self):
        good = b'{"look_at": []}'
        for bad in (b"", b"{", b"[]", b"null", b'"look_at"', b"{}", b'{"look_at": null}', b'{"look_at": {}}',
                    b'{"look_at": "one"}', b'{"Look_at": []}', good + good, good + b"x", b"\xef\xbb\xbf" + good,
                    good.decode().encode("utf-16"), good.decode().encode("utf-16-le"), b'{"look_at": ["\xff"]}',
                    b'{"look_at": [NaN]}', b'{"look_at": [], "x": {"y": Infinity}}', b'{"look_at": [], "x": -Infinity}',
                    b'{"look_at": [], "x": ' + b"9" * 5000 + b"}",
                    b'{"look_at": [], "x": ' + b"[" * 400000 + b"]" * 400000 + b"}"):
            with self.subTest(bad=bad[:40]):
                self.report.write_bytes(bad)
                self.assert_stops()

    def test_done_lines_that_are_fine(self):
        line = json.dumps({"key": "limit|a", "time": YESTERDAY, "more": {"a": [1, None]}}).encode()
        other = json.dumps({"key": "x\u2028y", "time": YESTERDAY}, ensure_ascii=False).encode()
        self.say(limit("a"))
        for lines in (line, line + b"\n", b"\n \t\r\n\n" + line + b"\r\n\n", other + b"\n" + line, line + b"\n" + other):
            with self.subTest(lines=lines):
                self.done.write_bytes(lines)
                self.assertEqual(self.pick(), nothing())
        for lines in (b"", b"\n", b" \t\r\n\n"):
            with self.subTest(lines=lines):
                self.done.write_bytes(lines)
                self.assertEqual(self.pick()["again"], False)

    def test_one_wrong_done_line_stops_it(self):
        good = json.dumps({"key": "x", "time": YESTERDAY}).encode()
        bad = [b"x", good[:-1], good + good, b"[" + good + b"]", b"null", b'"x"', b"5", b"{}", b"\xff",
               b"\xef\xbb\xbf" + good, good.replace(b'"x"', b'"\xff"'), good[:-1] + b', "n": NaN}',
               good[:-1] + b', "n": [-Infinity]}', good[:-1] + b', "n": ' + b"9" * 5000 + b"}",
               good[:-1] + b', "n": ' + b"[" * 400000 + b"]" * 400000 + b"}", b"\x0b", b"\xc2\xa0"]
        for item in ({"key": "x"}, {"time": YESTERDAY}, {"key": None, "time": YESTERDAY}, {"key": 5, "time": YESTERDAY},
                     {"key": ["x"], "time": YESTERDAY}, {"key": "x", "time": None}, {"key": "x", "time": 1767590474},
                     {"key": "x", "time": ""}, {"key": "x", "time": "yesterday"}, {"key": "x", "time": "\ud800"},
                     {"key": "x", "time": "2026-01-05"}, {"key": "x", "time": "2026-01-05T05:21:14"},
                     {"key": "x", "time": "2026-13-05T05:21:14+00:00"}):
            bad.append(json.dumps(item).encode())
        for line in bad:
            with self.subTest(line=line[:60]):
                self.done.write_bytes(good + b"\n" + line + b"\n" + good + b"\n")
                self.assert_stops()

    def test_a_wrong_done_file_stops_it_also_with_nothing_to_order(self):
        self.say()
        self.done.write_bytes(b"x\n")
        self.assert_stops()

    def test_the_largest_size(self):
        self.report.write_bytes(SAMPLE.ljust(1000000))
        self.done.write_bytes(b"\n" * 1000000)
        self.assertEqual(self.pick()["left"], 3)
        self.done.write_bytes(b"\n" * 1000001)
        self.assert_stops()
        self.done.unlink()
        self.report.write_bytes(SAMPLE.ljust(1000001))
        self.assert_stops()

    def test_a_missing_report_stops_it(self):
        for name in ("missing", "two\nlines", "missing/report.json"):
            with self.subTest(name=name):
                self.assert_stops(self.root / name, self.done, "one", NOW)

    def test_a_missing_done_file_is_fine(self):
        for name in ("missing", "two\nlines"):
            with self.subTest(name=name):
                self.assertEqual(self.pick(done=self.root / name)["left"], 3)

    def test_only_regular_files_and_no_link(self):
        self.ordered(("x", YESTERDAY))
        folder, pipe, nowhere = self.root / "folder", self.root / "pipe", self.root / "nowhere"
        folder.mkdir()
        os.mkfifo(pipe)
        nowhere.symlink_to(self.root / "missing")
        to_report, to_done = self.root / "to-report", self.root / "to-done"
        to_report.symlink_to(self.report)
        to_done.symlink_to(self.done)
        for wrong in (folder, pipe, nowhere, to_report):
            with self.subTest(report=wrong.name):
                self.assert_stops(wrong, self.done, "one", NOW)
        for wrong in (folder, pipe, nowhere, to_done):
            with self.subTest(done=wrong.name):
                self.assert_stops(self.report, wrong, "one", NOW)

    def test_a_link_higher_up_is_fine(self):
        self.ordered(("failure|Gate poll failed closed", YESTERDAY))
        up = self.root / "up"
        up.symlink_to(self.root)
        self.assertEqual(self.pick(report=up / "report.json", done=up / "done.jsonl")["left"], 2)

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_a_file_it_cannot_read_stops_it(self):
        self.ordered(("x", YESTERDAY))
        for closed in (self.report, self.done):
            with self.subTest(closed=closed.name):
                closed.chmod(0)
                self.assert_stops()
                closed.chmod(0o600)

    def test_it_only_reads(self):
        self.ordered(("limit|faker", EIGHT_DAYS_AGO))

        def look():
            return sorted((path.name, path.read_bytes(), path.stat().st_mtime_ns) for path in self.root.iterdir())

        before = look()
        self.pick()
        self.pick("two")
        self.assertEqual(look(), before)

    # The arguments

    def test_wrong_arguments(self):
        good = (self.report, self.done, "one", NOW)
        for args in (("--help",), ("-h",), good[:3], (*good, "more"), ("", *good[1:]), (good[0], "", *good[2:]),
                     (*good[:2], "", NOW)):
            with self.subTest(args=args):
                self.assert_stops(*args)
        run = self.start()
        self.assertEqual((run.returncode, run.stdout, len(run.stderr.splitlines())), (2, "", 1))

    def test_a_wrong_now(self):
        for now in ("", "now", "2026-01-13", "2026-01-13T05:21:14", "2026-02-30T00:00:00+00:00", "1767590474", "two\nlines"):
            with self.subTest(now=now):
                self.assert_stops(self.report, self.done, "one", now)


if __name__ == "__main__":
    unittest.main()
