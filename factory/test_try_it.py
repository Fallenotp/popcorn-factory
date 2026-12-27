import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TryItTest(unittest.TestCase):
    def git_status(self):
        return subprocess.check_output(
            ["git", "--no-optional-locks", "status", "--porcelain=v1",
             "--untracked-files=all"], cwd=ROOT,
        )

    def test_demo_runs_the_factory_and_cleans_up(self):
        before = self.git_status()
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                [sys.executable, str(ROOT / "factory/try_it.py")],
                cwd=ROOT, env={**os.environ, "TMPDIR": temp, "TMP": temp, "TEMP": temp},
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(list(Path(temp).iterdir()), [])
        self.assertEqual(self.git_status(), before)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        steps = [re.sub(r"(?<=REFUSED\.).*", "", line) for line in lines]
        self.assertEqual(steps, [
            "Building a small temperature converter in three parts.",
            "First we hand in each part unfinished, on purpose. The gate should refuse it.", "",
            "Part 1, unfinished: REFUSED.", "Part 1, finished: PASSED.",
            "Part 2, unfinished: REFUSED.", "Part 2, finished: PASSED.",
            "Part 3, unfinished: REFUSED.", "Part 3, finished: PASSED.",
            "Whole build: PASSED.", "", "The finished program works: 32 F is 0.0 C",
            "Your copy of the repo was not changed.", "Read next: START-HERE.md, step 2.",
        ])
        for line in lines[3:9:2]:
            self.assertRegex(line, r"REFUSED\. The test said: \w+Error: .+")


if __name__ == "__main__":
    unittest.main()
