# Diplomacy

Preserve existing saves. Each town now has a numeric kingdom. If absent, use zero.
State now has treasury (coins), tariff (percent from 0 to 100), embargo (ordered pairs of kingdoms) and allies (ordered pairs). Default missing numbers to zero and missing lists to empty. Always emit the normalized fields, including on zero days.

Domestic shipments are exempt. For international sales, an embargo from source to destination forbids delivery. Otherwise a directional alliance halves the tariff percentage, rounded down. The merchant owes floor(destination price × effective percentage / 100) coins to the treasury at payment. Subtract this fee when comparing margins and enforcing positive profit. Preserve total coins including treasury.
