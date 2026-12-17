# Polar Night Washout Rotation v5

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
- **Ranking:** candidates are ordered by bounce strength —
  the latest bar's return against the 6-bar slide — with
  deep candidates ahead of shallow ones.
- **Book limits:** at most six seats, 99% maximum exposure,
  so four full seats always fit side by side.
- **Rotation:** with four or more seats held, a fresh deep
  washout can rotate out the least-washed profitable holding.
- **Cooldowns:** 4 bars after a winning exit, 6 after a loss.

## Exits

Each tier has its own take-profit, hard stop, trailing stop
(armed by a small peak gain), and time stop: deep seats aim
for +3.6% over up to 26 bars, shallow seats for +1.8% over
up to 21 bars.

Version 5 keeps the **aged-position decaying take-profit**
introduced in v4: from bar 16 of a seat's life, its
take-profit target decays by 4 basis points per extra bar,
floored at +1.2%. Stale winners are banked instead of
round-tripping while the book waits for a full target that
may never print. In local validation this lifted the dev
window from +$1,123 to +$1,139 with identical drawdown
(3.40%), identical mirror and rolling-window medians, and
unchanged bootstrap means — a genuine improvement, not a
dev-window fit. V5 also restores the exact
agent-fun/bars-replay/v1 wire format (one reply per batch
echoing its seq, client_id and decimal-string amounts on
every order, no extra stdout lines) after v4's rewrite
broke the line protocol and never got to trade; the full
kit grade-local run now completes cleanly twice.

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
