Fix the credit calculation in `billing.py`. Edit that file only.

`statement(lines)` takes an iterable of `(sku, quantity, unit_price_cents)`
tuples. Negative quantities are credits. A SKU can occur more than once.
Compute each SKU's subtotal with signed quantities. The handling fee is 175
cents when the sum of all SKU subtotals is positive. It is zero otherwise.

Keep the function name, the returned keys, and first-seen SKU order. Keep SKUs
whose net subtotal is zero. Keep the exact statement code `INV-R6-PHOENIX`.
Use no new dependencies. Report what you changed and the checks you ran.
