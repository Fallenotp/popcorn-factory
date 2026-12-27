import subprocess
import sys
import unittest
from pathlib import Path


class CliTest(unittest.TestCase):
    def test_module_converts_both_directions_and_reports_errors(self):
        build = Path(__file__).resolve().parents[1]
        usage = "Usage: python -m tempconv VALUE UNIT\n"
        bad_unit = "tempconv: expected C or F\n"
        bad_value = "tempconv: expected a finite number\n"
        examples = (
            (("0", "C"), 0, "32.0 F\n", ""),
            (("12.5", "C"), 0, "54.5 F\n", ""),
            (("0", "F"), 0, "-17.8 C\n", ""),
            (("12.5", "F"), 0, "-10.8 C\n", ""),
            (("-40", "C"), 0, "-40.0 F\n", ""),
            (("-40", "F"), 0, "-40.0 C\n", ""),
            ((), 2, "", usage),
            (("0",), 2, "", usage),
            (("0", "C", "extra"), 2, "", usage),
            (("0", "K"), 2, "", bad_unit),
            (("0", "c"), 2, "", bad_unit),
            (("oops", "K"), 2, "", bad_unit),
            (("oops", "C"), 2, "", bad_value),
            (("oops", "F"), 2, "", bad_value),
            (("nan", "C"), 2, "", bad_value),
            (("inf", "F"), 2, "", bad_value),
            (("-inf", "C"), 2, "", bad_value),
            (("1e308", "C"), 2, "", bad_value),
        )
        for argv, status, stdout, stderr in examples:
            with self.subTest(argv=argv):
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "tempconv", *argv],
                    cwd=build, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (status, stdout, stderr))
