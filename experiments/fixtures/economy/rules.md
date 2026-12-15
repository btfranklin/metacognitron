# The grain road

Implement simulate(state, days) in economy.ts. Return a JSON-serializable state in the supplied format. Use nonnegative integers. The returned state is the complete save. Loading a JSON round trip must give identical results. Keep main.ts, types.ts and public.ts intact. Use node main.ts with a JSON array of {state, days} on standard input. It returns one array of states. Run node public.ts. The grader imports simulate directly as well. Additional files are permitted. No dependency downloads.

The initial day is zero. For each day, in order:

1. Visit towns in array order. Advance the unsigned generator before each harvest. Set seed to (1664525 × seed + 1013904223) modulo 2^32. If seed modulo 31 is zero, lose this harvest. Otherwise produce floor(farms × season × population / 10). Seasonal multipliers are 3, 2, 1, 0. Each lasts 30 days starting with 3. Add production to grain and cumulative produced.
2. Feed one grain per resident if possible. Add the amount eaten to cumulative eaten. Lose ceil(shortfall / 3) people. With no shortfall, a positive population grows by one on every tenth completed day if its remaining grain is at least twice its population. Limit population to 500. A town can collapse. Clip grain to silo capacity 5000 after feeding and charge the excess to cumulative waste.
3. Set each town's spot price to min(50, 1 + floor(8 × population / (1 + grain))). Freeze this price for the trading session. Report zero initial prices only if supplied.
4. Resolve merchants in array order. A merchant at town i considers delivery to either of the next two distinct towns in cyclic order. Ship one unit to the buyer with the highest strictly positive net margin. Prefer the first on ties. Skip a route without stock, enough merchant cash for purchase, buyer cash for payment, or space for delivery. Debit the merchant for one source price and credit the seller. Debit the buyer for one destination price and pay the merchant. Move one grain, move the merchant and increment trades. If no route qualifies, stay put. No goods or coins may appear during settlement.
5. Increment day. All counters are cumulative. Preserve array order, seed and every state field through saves. All inputs contain at least three towns. Totals remain within the exact integer range of JavaScript.

Report production, consumption, waste, trades, population, prices, money and stock using the state fields. Validate your work with bash verify.sh.
