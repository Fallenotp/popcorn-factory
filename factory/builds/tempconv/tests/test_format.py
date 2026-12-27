import unittest

from tempconv.format import format_value


class FormatTest(unittest.TestCase):
    def test_formats_values_and_units_and_rejects_invalid_arguments(self):
        examples = (
            (32.0, "F", "32.0 F"),
            (54.5, "F", "54.5 F"),
            (-17.77777777777778, "C", "-17.8 C"),
            (-10.833333333333334, "C", "-10.8 C"),
            (-40.0, "F", "-40.0 F"),
            (-40.0, "C", "-40.0 C"),
        )
        for value, unit, expected in examples:
            with self.subTest(value=value, unit=unit):
                self.assertEqual(format_value(value, unit), expected)

        invalid = ("0", None, True, float("nan"), float("inf"), float("-inf"), 10 ** 400)
        for unit in ("C", "F"):
            for value in invalid:
                with self.subTest(value=value, unit=unit):
                    with self.assertRaises(ValueError) as error:
                        format_value(value, unit)
                    self.assertEqual(str(error.exception), "expected a finite number")
        for unit in ("K", "c", "", None):
            with self.subTest(unit=unit):
                with self.assertRaises(ValueError) as error:
                    format_value(0, unit)
                self.assertEqual(str(error.exception), "expected C or F")
        with self.assertRaises(ValueError) as error:
            format_value("0", "K")
        self.assertEqual(str(error.exception), "expected a finite number")
