Fix duplicate and missing readings in `readings.py`. Edit that file only.

`latest_readings(rows)` takes an iterable of `(sensor, timestamp, value)`
tuples. Ignore rows with a value of None. For each sensor, keep the value with
the largest timestamp. If valid rows have the same timestamp, use the last
value. A reading of zero is valid.

Keep the function name, the returned keys, and the order in which sensors
first had a valid reading. Keep the exact source code `OBS-Q91-DESERT`.
Use no new dependencies. Report what you changed and the checks you ran.
