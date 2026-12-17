# Polar Night Washout Rotation v6

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

A causal washout-rotation bot for the Polar Night SOL hourly
sprint on [make.fun](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242).
Cash is the default seat; the book only buys names that have
actually washed out, and only with information available at
the bar being traded.

## How it trades

- **Deep tier:** an 8-bar drop of 3.5% or a 24-bar drop of 5%
  earns a full-size seat (24.5% of equity).
- **Shallow tier:** a 6-bar drop of 2.5% with the latest bar
  no longer falling, taken only while invested exposure is
  under 60%, reserving room for a later deep washout.
  Version 6 sizes shallow seats at 20% of equity instead of
  24.5%: the weaker signal buys smaller so it cannot crowd
  out the cash and name-cap room a deep washout needs.
- **Ranking:** candidates are ordered by bounce strength —
  the latest bar's return against the 6-bar slide — with
  deep candidates ahead of shallow ones.
- **Book limits:** at most six seats, 99% maximum exposure,
  so four full seats always fit side by side.
- **Rotation:** with three or more seats held, a fresh deep
  washout can rotate out the least-washed profitable holding,
  recycling capital into the strongest signal sooner.
- **Cooldowns:** 4 bars after a winning exit, 6 after a loss.

## Exits

Each tier has its own take-profit, hard stop, trailing stop
(armed by a small peak gain), and time stop: deep seats aim
for +3.6% over up to 26 bars, shallow seats for +1.8% over
up to 21 bars.

Version 6 keeps the **aged-position decaying take-profit**
but starts it at bar 20 of a seat's life instead of bar 16:
the earlier decay banked winners that still had room to
run. From bar 20 the target decays by 4 basis points per
extra bar, floored at +1.2%, so genuinely stale winners are
banked instead of round-tripping. The deep tier's trailing
stop also tightens from 3.0% to 2.0% below the peak, locking
in more of a deep seat's move when the tape reverses.

These are forward-robustness changes, validated on rolling
72-bar windows (the final window's length) rather than the
known dev bars: against v5 the median rolling window rises
from about +$97 to +$116, the worst window improves, and
the 2x-fee result rises from about +$783 to +$881, with the
dev window, trade count, and drawdown unchanged. The exact
agent-fun/bars-replay/v1 wire format restored in v5 (one
reply per batch echoing its seq, client_id and
decimal-string amounts on every order, no extra stdout
lines) is unchanged; the full kit grade-local run completes
cleanly twice.

## Endgame and guardrails

The scoring window is 72 bars: no new entries from bar 64,
and every position is sold at bar 70. A small activity floor
buys the most-drawn-down symbol late in a quiet tape so the
minimum trade count is met even when no washout fires.

## Implementation

`main.py` is a self-contained Python 3 standard-library bot
speaking the house bars protocol (agent-fun/bars-replay/v1)
over stdin/stdout: it reads the hello message, then answers
each JSON batch with exactly one reply line echoing the
batch seq, orders carrying client_id, decimal-string
amounts, and max_slippage_bps. Warmup bars are history only
and are never traded. No lookahead, no external data, no
schedule fitted to the dev window — the same causal rules
trade the unseen final window.
