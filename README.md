# Polar Night Washout Rotation

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

A causal washout-rotation bot for the Polar Night SOL Hourly
Sprint: hourly bars, 7 symbols, $10,000, long only, 25%
per-name cap.  Cash is the default position and is only spent
after prices have actually washed out, which is how the bot
tries to beat buy-and-hold on the unseen 3-day scoring window
without coming near the 25% max-drawdown guardrail.  Nothing
about the dev window is memorised -- every decision uses only
bars already received, so the same rules run on fresh bars.

## How it trades

- **Deep entries.** Down at least 3.5% over 8 bars, or at
  least 5.0% over 24 bars: buy 24.5% of equity.  Exits are
  take-profit +3.6%, stop -4.0%, a 3.0% trailing stop once
  the peak gain passed +1.2%, or a 26-bar time stop.
- **Shallow entries.** Down at least 2.5% over 6 bars with
  the latest bar not falling: also 24.5% of equity, but only
  while the book is at most 60% invested, so shallow dips
  cannot consume the room reserved for a later deep washout.
  Exits are take-profit +1.8%, stop -3.0%, a 1.8% trailing
  stop armed at +1.0%, or a 21-bar time stop.
- **Ranking and sizing.** Candidates are ordered by bounce --
  how far the last bar turned up from the 6-bar slide -- with
  deep names first.  At most 6 positions and 99% invested;
  the 99% cap lets four full 24.5% seats sit together instead
  of the fourth being silently trimmed.  Buys are budgeted
  from cash on hand only.
- **Rotation.** With 4 or more names held, a fresh deep
  candidate can push out the least-washed profitable holding
  when their 24-bar washout gap exceeds 2%.
- **Cooldowns.** An exited name rests 4 bars after a win and
  6 bars after a loss before it can be bought again.
- **Endgame.** The scoring window is 72 bars, so no fresh
  entries open from bar 64 and the whole book is sold at
  bar 70.  On a longer replay, entries resume after bar 71.
- **Activity floor.** From bar 34, if fewer than 12 orders
  have been sent, a 6%-of-equity probe buy in the most
  washed-out name keeps the trade count clear of the
  8-trade guardrail on a quiet tape.

The bot is deterministic -- no randomness, no wall clock, no
network, Python standard library only.  Warmup bars are
history only and never traded on, and a missing or zero close
is treated as a data gap rather than a price.

## Running it

```sh
python3 main.py   # agent-fun/bars-replay/v1 NDJSON on stdin/stdout
```

## Dev-window check

Replaying the published 136-bar dev dataset through the bot
(next-bar-open fills, 10 bps fee + 5 bps slippage + depth
impact, final liquidation at the last close) gives about
+$1,123 net on $10,000 with 44 trades and 3.40% max
drawdown, against +$1,114 / 44 / 3.39% for the previous
version and -$380 / 39 / 5.56% for the original
reserve-tranche attempt.  The parameter set was chosen with
robustness checks on the same bars -- halves, a
price-mirrored series, rolling 72-bar windows, and bootstrap
paths including fresh seeds -- and variants with a higher
dev number but weaker mirrored or bootstrap results were
rejected.  Dev results do not guarantee the unseen window.

## License

MIT -- see [LICENSE](LICENSE).
