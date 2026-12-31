import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from read_alive import read_alive  # noqa: E402

TIME = "2026-01-05T05:21:14+00:00"
LOOK = "2026-01-05T05:21:10+00:00"
EXAMPLE = (b'{"time":"2026-01-05T05:21:14+00:00","version":"ab12","projects":{"one":{"last_good_look":'
           b'"2026-01-05T05:21:10+00:00","waiting_parts":2,"last_error":null}}}')
NOT_JSON = "it is not JSON"
NO_TIME = "its time is missing or has no zone"
NO_PROJECTS = "its projects are not an object"
NO_LOOK = "a last good look is not a time with a zone"
NO_NUMBER = "a waiting parts number is not a whole number of 0 or more"
NO_ERROR = "a last error is not a text"
BAD_TIMES = (5, True, "", "yesterday", "2026-01-05", "2026-01-05T05:21:14", [], {})


def project(**changes):
    return {"last_good_look": LOOK, "waiting_parts": 0, "last_error": None, **changes}


def alive(*, leave_out=None, **changes):
    item = {"time": TIME, "projects": {"one": project()}, **changes}
    item.pop(leave_out, None)
    return json.dumps(item).encode()


def one(**changes):
    return alive(projects={"fine": project(), "one": project(**changes)})


def one_without(key):
    item = project()
    del item[key]
    return alive(projects={"one": item})


class ReadAlive(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.file = self.root / "alive.json"

    def read(self, data):
        self.file.write_bytes(data)
        return read_alive(self.file)

    def assert_reason(self, reason, path=None):
        with self.assertRaises(ValueError) as caught:
            read_alive(path or self.file)
        self.assertEqual(str(caught.exception), reason)

    def assert_refused(self, reason, *contents):
        for data in contents:
            with self.subTest(data=data[:200]):
                self.file.write_bytes(data)
                self.assert_reason(reason)

    def test_the_example(self):
        expected = {"time": datetime.fromisoformat(TIME), "projects": {
            "one": {"last_good_look": datetime.fromisoformat(LOOK), "waiting_parts": 2, "last_error": None}}}
        self.assertEqual(self.read(EXAMPLE), expected)
        self.assertEqual(read_alive(str(self.file)), expected)

    def test_other_good_values(self):
        found = self.read(alive(time="2026-01-05T05:21:14.5-07:00", more=[1], projects={
            "two": project(last_good_look=None, last_error="made-up", more={"a": 1}),
            "a\tb": project(last_good_look="0001-01-01T00:00:00Z", last_error="", waiting_parts=10 ** 30)}))
        self.assertEqual(found, {"time": datetime.fromisoformat("2026-01-05T05:21:14.5-07:00"), "projects": {
            "two": {"last_good_look": None, "waiting_parts": 0, "last_error": "made-up"},
            "a\tb": {"last_good_look": datetime.fromisoformat("0001-01-01T00:00:00+00:00"),
                     "waiting_parts": 10 ** 30, "last_error": ""}}})
        self.assertEqual(list(found["projects"]), ["two", "a\tb"])

    def test_no_projects_is_fine(self):
        self.assertEqual(self.read(alive(projects={}))["projects"], {})

    def test_not_json(self):
        self.assert_refused(NOT_JSON, b"", b"not json", EXAMPLE[:-1], EXAMPLE + b"x", alive(more="\u00e9").replace(b"\\u00e9", b"\xff"),
                            b"[" * 100_000,alive(more=float("nan")), alive(more=[float("inf")]),
                            alive(more=float("-inf")), alive(more="BIG").replace(b'"BIG"', b"9" * 20000))

    def test_not_an_object(self):
        self.assert_refused("it is not a JSON object", b"[]", b"null", b"5", b'"text"', b"true", b"[" + EXAMPLE + b"]")

    def test_a_wrong_time(self):
        self.assert_refused(NO_TIME, alive(leave_out="time"), alive(time=None), *[alive(time=value) for value in BAD_TIMES])

    def test_wrong_projects(self):
        self.assert_refused(NO_PROJECTS, alive(leave_out="projects"),
                            *[alive(projects=value) for value in (None, [], [project()], "one", 5, False)])
        self.assert_refused("a project is not an object",
                            *[alive(projects={"fine": project(), "one": value}) for value in (None, [], "one", 5, True)])

    def test_a_wrong_last_good_look(self):
        self.assert_refused(NO_LOOK, one_without("last_good_look"), *[one(last_good_look=value) for value in BAD_TIMES])

    def test_a_wrong_number_of_waiting_parts(self):
        self.assert_refused(NO_NUMBER, one_without("waiting_parts"),
                            *[one(waiting_parts=value) for value in (None, True, False, -1, 2.0, 0.5, "2", "", [], {})],
                            one(waiting_parts="BIG").replace(b'"BIG"', b"1e999"))

    def test_a_wrong_last_error(self):
        self.assert_refused(NO_ERROR, one_without("last_error"), *[one(last_error=value) for value in (5, 0, True, False, [], {})])

    def test_the_largest_size(self):
        self.assertEqual(self.read(EXAMPLE.ljust(100_000))["projects"]["one"]["waiting_parts"], 2)
        self.assert_refused("it is over 100,000 bytes", EXAMPLE.ljust(100_001), b"x" * 300_000)

    def test_a_missing_file(self):
        self.assert_reason("it is missing")

    def test_what_is_not_a_regular_file(self):
        self.file.write_bytes(EXAMPLE)
        link, broken, pipe = self.root / "link", self.root / "broken", self.root / "pipe"
        link.symlink_to(self.file)
        broken.symlink_to(self.root / "nothing")
        os.mkfifo(pipe)
        for path in (link, broken, pipe, self.root):
            with self.subTest(path=path.name):
                self.assert_reason("it is not a regular file", path)

    def test_a_link_higher_up_is_fine(self):
        self.file.write_bytes(EXAMPLE)
        (self.root / "up").symlink_to(self.root)
        self.assertEqual(read_alive(self.root / "up" / "alive.json"), read_alive(self.file))

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_a_file_that_may_not_be_read(self):
        self.file.write_bytes(EXAMPLE)
        self.file.chmod(0)
        self.addCleanup(self.file.chmod, 0o600)
        self.assert_reason("it cannot be opened")

    def test_it_changes_nothing(self):
        self.file.write_bytes(EXAMPLE)
        before = (os.listdir(self.root), self.file.stat().st_mtime_ns, self.root.stat().st_mtime_ns)
        read_alive(self.file)
        self.assertEqual((os.listdir(self.root), self.file.stat().st_mtime_ns, self.root.stat().st_mtime_ns), before)
        self.assertEqual(self.file.read_bytes(), EXAMPLE)


if __name__ == "__main__":
    unittest.main()
