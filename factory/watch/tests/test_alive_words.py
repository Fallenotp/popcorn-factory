import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BUILD = Path(__file__).resolve().parents[1]
NOW = "2026-01-05T05:22:00+00:00"
AWAKE = "The tester is awake and nothing waits."
CLOCK = "The tester's clock is wrong."


def ago(seconds):
    return (datetime.fromisoformat(NOW) - timedelta(seconds=seconds)).isoformat()


def project(waiting=0, look=5, error=None):
    return {"last_good_look": None if look is None else ago(look), "waiting_parts": waiting, "last_error": error}


class AliveWords(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.file = self.root / "alive.json"

    def start(self, *args, program=BUILD / "alive_words.py", flags=("-I", "-B")):
        return subprocess.run([sys.executable, *flags, str(program), *map(str, args)],
                              capture_output=True, timeout=60, cwd=self.root)

    def assert_says(self, sentence, code, run):
        self.assertEqual((run.stdout.decode("utf-8"), run.stderr, run.returncode), (sentence + "\n", b"", code))

    def assert_file(self, sentence, code, data, now=NOW):
        self.file.write_bytes(data)
        self.assert_says(sentence, code, self.start(self.file, now))

    def assert_alive(self, sentence, code, time=5, **projects):
        self.assert_file(sentence, code, json.dumps({"time": ago(time), "version": "ab12", "projects": projects}).encode())

    # Sentence 1

    def test_a_file_it_cannot_use(self):
        start = "The tester's sign of life cannot be read: "
        self.assert_says(start + "it is missing.", 1, self.start(self.file, NOW))
        self.assert_says(start + "it is not a regular file.", 1, self.start(self.root, NOW))
        self.assert_file(start + "it is not JSON.", 1, b"not json")
        self.assert_file(start + "its time is missing or has no zone.", 1, b"{}")
        self.assert_file(start + "its projects are not an object.", 1, json.dumps({"time": ago(9999)}).encode())

    # Sentences 2 and 3

    def test_a_quiet_tester(self):
        for seconds, minutes in ((180.5, 3), (181, 3), (239, 3), (240, 4), (7199, 119), (90000, 1500)):
            with self.subTest(seconds=seconds):
                self.assert_alive(f"The tester has been quiet for {minutes} minutes.", 1, time=seconds, one=project(look=1))
        self.assert_alive(AWAKE, 0, time=180, one=project())

    def test_a_wrong_clock(self):
        for seconds in (60.5, 61, 90000):
            with self.subTest(seconds=seconds):
                self.assert_alive(CLOCK, 1, time=-seconds, one=project())
        self.assert_alive(AWAKE, 0, time=-60, one=project())

    def test_other_zones(self):
        data = json.dumps({"time": "2026-01-04T22:22:00-07:00", "projects": {}}).encode()
        self.assert_file(AWAKE, 0, data)
        self.assert_file(AWAKE, 0, data, now="2026-01-05T05:22:00Z")
        self.assert_file("The tester has been quiet for 60 minutes.", 1, data, now="2026-01-05T05:22:00-01:00")

    def test_the_first_and_the_last_year(self):
        for time in ("0001-01-01T00:00:00+00:00", "9999-12-31T23:59:59+00:00"):
            with self.subTest(time=time):
                one = {"last_good_look": time, "waiting_parts": 0, "last_error": None}
                self.assert_file(AWAKE, 0, json.dumps({"time": time, "projects": {"one": one}}).encode(), now=time)

    # Sentence 4

    def test_what_is_trouble(self):
        for trouble in (project(error="made-up"), project(error=""), project(look=None), project(look=600.5),
                        project(look=90000)):
            with self.subTest(trouble=trouble):
                self.assert_alive("The tester has trouble with one.", 1, one=trouble, fine=project())
        self.assert_alive(AWAKE, 0, one=project(look=600), two=project(look=-90000))

    def test_more_than_one_name(self):
        bad = project(error="made-up")
        self.assert_alive("The tester has trouble with one and two.", 1, two=bad, one=bad, fine=project())
        self.assert_alive("The tester has trouble with B, a, three and two.", 1, two=bad, a=bad, three=bad, B=bad)

    def test_odd_names(self):
        bad = project(error="made-up")
        self.assert_alive("The tester has trouble with a b c  d e.", 1, **{"a\tb\u0085c\r\nd\x7fe": bad})
        self.assert_alive("The tester has trouble with \u00e9\u4e00\U0001f600.", 1, **{"\u00e9\u4e00\U0001f600": bad})
        self.assert_alive("The tester has trouble with a?b.", 1, **{"a\ud800b": bad})
        self.assert_alive("The tester has trouble with a c and a!.", 1, **{"a!": bad, "a\nc": bad})

    # Sentences 5 and 6

    def test_waiting_parts(self):
        self.assert_alive("The tester is working: 1 part waits.", 0, one=project(1), two=project())
        self.assert_alive("The tester is working: 2 parts wait.", 0, one=project(2))
        self.assert_alive("The tester is working: 12 parts wait.", 0, one=project(5), two=project(7))

    def test_nothing_waits(self):
        self.assert_alive(AWAKE, 0, one=project(), two=project())
        self.assert_alive(AWAKE, 0)

    def test_the_worst_news_comes_first(self):
        bad = project(waiting=3, error="made-up")
        self.assert_alive("The tester has been quiet for 5 minutes.", 1, time=300, one=bad)
        self.assert_alive(CLOCK, 1, time=-300, one=bad)
        self.assert_alive("The tester has trouble with one.", 1, one=bad, two=project(4))

    # How it is started

    def test_wrong_use(self):
        self.file.write_bytes(json.dumps({"time": ago(5), "projects": {}}).encode())
        wrong = [(), (self.file,), (self.file, NOW, NOW), ("--help",), (self.root / "missing", "now")]
        wrong += [(self.file, now) for now in ("", "now", "5", "2026-01-05", "2026-01-05T05:22:00", "two\nlines")]
        for args in wrong:
            with self.subTest(args=args):
                run = self.start(*args)
                self.assertEqual((run.returncode, run.stdout), (2, b""))
                self.assertEqual(len(run.stderr.splitlines()), 1, run.stderr[-500:])
                self.assertTrue(run.stderr.strip())
                self.assertNotIn(b"Traceback", run.stderr)

    def test_it_leaves_nothing_behind(self):
        copy = self.root / "copy"
        copy.mkdir()
        for name in ("alive_words.py", "read_alive.py"):
            shutil.copy(BUILD / name, copy / name)
        self.file.write_bytes(json.dumps({"time": ago(5), "projects": {}}).encode())
        before = {path: path.stat().st_mtime_ns for path in self.root.rglob("*")}
        self.assert_says(AWAKE, 0, self.start(self.file, NOW, program=copy / "alive_words.py", flags=("-I",)))
        self.assert_says(AWAKE, 0, self.start(self.file, NOW, program=copy / "alive_words.py", flags=()))
        self.assertEqual({path: path.stat().st_mtime_ns for path in self.root.rglob("*")}, before)


if __name__ == "__main__":
    unittest.main()
