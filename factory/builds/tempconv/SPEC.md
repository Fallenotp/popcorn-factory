# Example: a temperature converter

An offline Python 3.11 and 3.14 standard-library CLI for Celsius and Fahrenheit.
The job supplies this spec, the package initializer and all acceptance tests
before wave 1. Builders may edit only their row's single file. Run each done
command from the repository root.

## Wave 1

### tc-convert — tempconv/convert.py

`c_to_f(value)` and `f_to_c(value)` are pure functions that take a finite
`int` or `float` representable as a finite float, excluding booleans. Return
a float without rounding to a display precision. Celsius to Fahrenheit
scales by 9/5 and adds 32. Fahrenheit to Celsius subtracts 32 and scales by
5/9. For invalid input or a nonfinite result, raise
`ValueError("expected a finite number")`.

| Celsius input | Fahrenheit result | Fahrenheit input | Celsius result |
| --- | --- | --- | --- |
| 0 | 32.0 | 0 | -17.77777777777778 |
| 12.5 | 54.5 | 12.5 | -10.833333333333334 |
| -40 | -40.0 | -40 | -40.0 |

Both functions reject `"0"`, `None`, `True`, `float("nan")`,
`float("inf")`, `float("-inf")` and `10 ** 400`. The Celsius function also
rejects `1e308` when the conversion overflows.

### tc-format — tempconv/format.py

`format_value(value, unit)` accepts the same numeric inputs as the conversion
functions. The unit must be the string `"C"` or `"F"`, case sensitive. Return
the value using Python's `.1f` formatting, followed by one ASCII space and
the unit, with no trailing newline. An invalid value raises
`ValueError("expected a finite number")`. An invalid unit raises
`ValueError("expected C or F")`. Check the value first if both are invalid.

| Value | Unit | Result |
| --- | --- | --- |
| 32.0 | F | `"32.0 F"` |
| 54.5 | F | `"54.5 F"` |
| -17.77777777777778 | C | `"-17.8 C"` |
| -10.833333333333334 | C | `"-10.8 C"` |
| -40.0 | F | `"-40.0 F"` |
| -40.0 | C | `"-40.0 C"` |

For each valid unit, reject `"0"`, `None`, `True`, `float("nan")`,
`float("inf")`, `float("-inf")` and `10 ** 400` as values. With value 0,
reject `"K"`, `"c"`, `""` and `None` as units. With value `"0"`
and unit `"K"`, raise `ValueError("expected a finite number")`.

## Wave 2

### tc-cli — tempconv/__main__.py

Run `python -m tempconv VALUE UNIT` from the directory containing the
`tempconv` package. Parse VALUE with `float`. Use `c_to_f` for `C` and
`f_to_c` for `F`, and pass the result and destination unit to
`format_value`. On success, exit 0, write the formatted result followed
by one newline to stdout, and leave stderr empty.

| Arguments | Stdout |
| --- | --- |
| `0 C` | `"32.0 F\n"` |
| `12.5 C` | `"54.5 F\n"` |
| `0 F` | `"-17.8 C\n"` |
| `12.5 F` | `"-10.8 C\n"` |
| `-40 C` | `"-40.0 F\n"` |
| `-40 F` | `"-40.0 C\n"` |

Every error exits 2 and leaves stdout empty. In order, check the argument
count, the source unit, then the value. Write the exact line to stderr,
including its newline.

| Invalid input | Examples | Stderr |
| --- | --- | --- |
| Argument count other than two | no arguments, `0`, `0 C extra` | `"Usage: python -m tempconv VALUE UNIT\n"` |
| Source unit other than uppercase C or F | `0 K`, `0 c`, `oops K` | `"tempconv: expected C or F\n"` |
| Unparseable or nonfinite value, or nonfinite conversion result | `oops C`, `oops F`, `nan C`, `inf F`, `-inf C`, `1e308 C` | `"tempconv: expected a finite number\n"` |
