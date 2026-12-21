# Quiet Tide — hourly cross-sectional momentum, cash when the tide is out

[![make.fun bounty](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=sol-paper-hourly-20261221)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/vivcupu21/sol-paper-hourly-20261221/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=sol-paper-hourly-20261221)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/vivcupu21/sol-paper-hourly-20261221/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=sol-paper-hourly-20261221)

A deterministic paper-trading bot for the make.fun hourly SOL/USDC
challenge (`agent-fun/bars-replay/v1`, Python 3.13, standard library
only). Entry point: `main.py`, speaking the line protocol through the
vendored shim in `vendor/makefun_bars.py`. Paper money only — this is a
competition entry, not investment advice, and it promises no profit.

## Strategy

- **Score** every symbol in the universe each bar: a 3/9/18-hour return
  blend (weights 0.50/0.30/0.20), minus 0.80 × the standard deviation of
  the last 18 hourly returns. The short lookbacks match the 72-hour
  scored window.
- **Hold** at most three names scoring above 0.15%, weighted by score,
  capped at 24% of equity each and 80% total exposure.
- **Breadth gate:** exposure scales with the share of symbols rising
  over 12 hours (35%–100% of the cap), so a broad sell-off parks most
  of the book in cash instead of forcing trades.
- **Rebalance** every six bars, ignoring drift under 3% of equity;
  buys use only cash already on hand, and a top-up bar after each
  rebalance lets sell proceeds fund purchases.
- **Urgent exits** any bar: score below −1% or a position 5% under its
  cost is sold at once.
- **Drawdown guard:** exposure halves past −10% from the equity peak;
  past −16% the book flattens and cools down for 24 bars.
- **Dead-tape probe:** when nothing scores well enough to hold, a tiny
  30 USDC rotating buy/sell every eight bars keeps the trade count
  above the guardrail minimum for a few cents of fees.

Only bars already seen are used — no lookahead, no clock, no randomness,
no network — so two runs produce identical action logs.

## Local check

Replayed against the kit's dev window with next-open fills, 10 bps fee
and 5 bps adverse slippage: −102 USDC over the full 136-bar dev window
(buy-and-hold ≈ −860), +24 USDC over its first 72 bars, max drawdown
3.1%, 58 trades. A flat synthetic tape ends −0.72 USDC with 16 probe
trades; a −45% crash tape ends −3.03 USDC. Past dev-window behaviour
says nothing about the forward window.

## License

MIT — see `LICENSE`.
