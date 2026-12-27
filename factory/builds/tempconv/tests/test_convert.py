import unittest

from tempconv.convert import c_to_f, f_to_c


class ConvertTest(unittest.TestCase):
    def test_conversions_and_invalid_values(self):
        examples = (
            (c_to_f, ((0, 32.0), (12.5, 54.5), (-40, -40.0))),
            (f_to_c, ((0, -17.77777777777778),
                      (12.5, -10.833333333333334), (-40, -40.0))),
        )
        invalid = ("0", None, True, float("nan"), float("inf"), float("-inf"), 10 ** 400)
        for convert, pairs in examples:
            for value, expected in pairs:
                with self.subTest(function=convert.__name__, value=value):
                    actual = convert(value)
                    self.assertIsInstance(actual, float)
                    self.assertAlmostEqual(actual, expected)
            bad_values = (*invalid, 1e308) if convert is c_to_f else invalid
            for value in bad_values:
                with self.subTest(function=convert.__name__, value=value):
                    with self.assertRaises(ValueError) as error:
                        convert(value)
                    self.assertEqual(str(error.exception), "expected a finite number")
