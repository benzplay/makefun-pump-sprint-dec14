# Pump.fun 6H Paper Sprint (Dec 14) — Double-Bottom Higher-Low Bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) [![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/benzplay/makefun-pump-sprint-dec14/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) [![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/benzplay/makefun-pump-sprint-dec14/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

- Bounty: https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2
- Prize: $2 pool, top 10 paid. Entry fee: $0, verified free
  (`entry_fee: null` in the requirements API, 14 Dec 2026).
- Deadline: 17 Dec 2026 07:50 WIB (2026-12-17T00:50:00Z).
- Harness: `pumpfun-replay/v2`, 10 SOL paper capital, max 5 open positions,
  orders capped at 1% of a coin's real SOL reserve, 2-slot latency,
  guardrail of a >=0.01 SOL round trip on at least 20 coins.

## Strategy

Double-bottom higher-low, deliberately skipping the first dip. A coin
must first prove traction: at least 5 SOL of real reserve, a crowd of
distinct buyers, real age and trade count, a creator who has never
sold, and a reserve that is not draining from its peak. It becomes
buyable only after it capitulated at least 20% from a local peak,
bounced at least 12% off that trough, and pulled back to a higher low
(at least 5% above the first trough, at least 5% below the bounce high,
still well under the old peak) while buy flow is back in the majority.
Position size (0.02-0.09 SOL, within the 1% cap) follows pullback
quality, flow strength, and crowd size; one selective shot per coin.

Exits are mechanical: -10% stop, +22% take-profit, trailing stop armed
at +18% with 12% give-back, a 25-minute time stop without +5%, and a
1-hour hard stop. From 1.5 hours into the window, 0.012 SOL filler
round trips on liquid coins in a 5-30% mini-dip with strong buy flow
top the distinct-coin count past the guardrail if selective entries are
behind pace; entries stop 25 minutes before the end and everything is
flattened in the last 10 minutes.

Local approximate replay on the kit dev dataset (four disjoint 6-hour
quarters, 2-slot latency, 1.25% fee per side, 1% order cap; not the
official grade): net PnL -0.011 / -0.028 / -0.038 / +0.036 SOL, 22-27
distinct round-trip coins per quarter, max drawdown at most 0.5%, all
positions closed at the end. Earlier shapes tried on the same quarters
(breakout-retest continuation, quiet-accumulation momentum, looser
double-bottom thresholds) all scored worse and were discarded.

## Run

`PYTHONHASHSEED=0 python3 -P -s main.py` speaks `agent-fun/replay/v2`
on stdin/stdout. Python standard library only; `vendor/makefun_bot.py`
is the kit's Python SDK shim. Deterministic: no clock, no environment,
no randomness, no network. Paper money only — no real funds move.
MIT license.
