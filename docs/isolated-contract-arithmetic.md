# Isolated contract arithmetic (not connected to the application)

This is an offline calculator for one linear simulated position. It is neither
an exchange specification nor a price, funding, matching, or settlement source.
The spot MVP is unchanged.

## Policy for this slice

- One long or short, with a single opening fill and an optional single
  full closing fill. Quantity is in base units, multiplier 1, and prices,
  margins, fees and P&L share one quote currency. No currency conversion.
- Entry, exit, mark and quantity must be positive finite Decimal values;
  fees and the maintenance rate are fractions in [0, 1). Each input is
  bounded to 12 integer digits and 12 decimal places. Leverage is an integer
  from 1 to 100 (a simulator bound, not a leverage recommendation); maintenance
  margin must be lower than initial margin at the entry.
- Initial margin = entry price × quantity ÷ leverage. Pay the opening fee
  separately, so the required opening amount is margin + opening fee. Fees
  use the actual supplied fill notional, with independently supplied open
  and close rates. Floating P&L is gross. Realized P&L is the round trip:
  signed price difference × quantity − opening fee − closing fee.
  Initial margin is collateral, not P&L; an opening fee already booked must
  not be debited again on close.
- For the trigger, isolated equity = initial margin + gross floating P&L;
  maintenance required = current mark × quantity × maintenance rate.
  Equality counts as liquidation eligibility. Fees are not reserved inside
  this threshold: the opening fee is paid separately and we do not subtract
  an estimated closing fee. A 1× long has no positive trigger. The reported
  price is indicative; the actual boolean comparison avoids division and
  uses exact arithmetic with the bounded inputs.
- The outputs are not rounded to currency, lot or tick sizes. A private
  64-digit Decimal context rounds repeating divisions to nearest-even, without
  relying on the calling environment. A supplied closing fill gives raw
  trade P&L and does not cap losses, book cash, or claim that a fill was
  possible. Forced liquidation at or after a gap, collateral caps, loss
  allocation, account balances, cross margin, additional positions, partial
  closes, funding, and order execution are explicitly outside this slice.

## Reference comparison

[Trader Trainer engine at b0f0a1d4](https://github.com/swen-chan/trader-trainer/blob/b0f0a1d4fa9b9688f1b6f08335f3b261934b103f/src/engine/matchingEngine.ts)
uses fill-notional maker/taker fees, separately allocated opening margin, and
directional P&L. Its isolated trigger instead uses an entry-notional
approximation, with forced close treated as a separate allocated-margin loss.
Its [test](https://github.com/swen-chan/trader-trainer/blob/b0f0a1d4fa9b9688f1b6f08335f3b261934b103f/src/engine/__tests__/engine.test.ts)
expects 45,200 for a long of 0.4 at 50,000, 10× and 0.4% maintenance. Both
models start from 2,000 margin and charge 10 if the opening fill rate is 0.05%.
Here we solve for 45,000 ÷ (1 − 0.004) ≈ 45,180.72. At 45,200 the
equity is 80, still greater than the mark-based maintenance of 72.32, so
this policy correctly treats that mark as safe. The mirror short threshold
is 55,000 ÷ (1 + 0.004) ≈ 54,780.88. The two formulas intentionally differ
from the reference and do not imply any exchange behaves this way.

The [upstream reference is MIT](https://github.com/swen-chan/trader-trainer/blob/b0f0a1d4fa9b9688f1b6f08335f3b261934b103f/LICENSE).
This module and its tests are independently written; no upstream code was copied.
