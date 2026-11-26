Add a small duration utility to this Python workspace.

Create duration_utils.py with parse_duration(text) and format_duration(seconds).
Use Python and its standard library. Keep the existing clamp code and tests intact.

parse_duration accepts one or more whole-number tokens with units h, m, or s.
Tokens must be separated by whitespace. Units ignore letter case. Outer whitespace is allowed.
Tokens can be in any order and a unit can occur more than once. Add all token values.
For example, "2h 3m 4s" returns 7384 and "1m 30s 1m" returns 150.
Reject an empty string, a negative value, a decimal value, a missing unit, an unknown unit,
or text between tokens with ValueError. Reject non-string input with TypeError.

format_duration accepts a nonnegative integer. Reject bool and non-integer input with TypeError.
Reject negative integers with ValueError. Return h, m, and s in that order, with one space
between tokens and no zero-valued token. Return "0s" for zero.
For example, 7384 returns "2h 3m 4s", 3600 returns "1h", and 65 returns "1m 5s".

Add unittest coverage for the normal cases, repeated units, whitespace, each rejection case,
and parse_duration(format_duration(n)) == n for a useful range of values.
Add duration_usage.md with short examples. Get independent checks of the input cases and
the finished implementation. Run the full workspace unittest suite, publish the exact
test result and review findings in shared context, and report the changed files and evidence.
