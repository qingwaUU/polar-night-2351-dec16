# Polar Night Washout Rotation

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

A causal two-tier washout-rotation bot for the Polar Night SOL
Hourly Sprint (hourly bars, 7 symbols, $10,000, long only, 25%
per-name cap). Cash is the default position; the bot spends it
only after prices have actually washed out, which is how it
tries to beat buy-and-hold on the unseen 3-day scoring window
without ever approaching the 25% max-drawdown guardrail.
No dev-window schedule is memorised: every decision uses only
bars already seen, so the same rules run unchanged on fresh bars.

## Strategy

- **Deep tier.** A name down at least 3.5% over the last 8 bars
  or at least 5.0% over the last 24 bars is bought at 24.5% of
  equity. Exits: take-profit +3.6%, stop -4.0%, trailing stop
  3.0% below the peak once the peak gain passed +1.2%, or a
  26-bar time stop.
- **Shallow tier.** A name down at least 2.5% over 6 bars whose
  latest bar did not fall is bought at 24.5% of equity, but only
  while the existing book is at most 60% invested, so shallow
  dips cannot consume the room kept for a later deep washout.
  Exits: take-profit +1.8%, stop -3.0%, trailing stop 1.8% below
  the peak once the peak gain passed +1.0%, or a 21-bar time stop.
- **Ranking.** Candidates are ordered by bounce — how far the
  latest bar has turned up from the 6-bar slide — deep tier
  first. At most 6 positions, at most 99% invested (so four
  full 24.5% seats fit at once instead of the fourth being
  silently trimmed), buys are budgeted from cash on hand only.
- **Endgame.** The scoring window is 72 bars: no fresh entries
  from bar 64 and the whole book is sold at bar 70, rather than
  opening a position that cannot finish its exit rules. On a
  longer replay, normal entries resume after bar 71.
- **Rotation.** With at least 4 names held, a fresh deep
  candidate can push out the least-washed profitable holding
  when the 24-bar washout gap between them exceeds 2%.
- **Cooldowns.** An exited name rests 4 bars after a profitable
  exit and 6 bars after a losing one before it can re-enter.
- **Activity floor.** From bar 34, if fewer than 12 orders have
  been sent, a 6%-of-equity probe buy in the most washed-out
  name keeps the trade count clear of the 8-trade guardrail on
  a quiet tape.

The bot is fully deterministic: no randomness, no wall clock,
no network, Python standard library only. Warmup bars are
history only and never traded on; a missing or zero close is
treated as a data gap and does not poison the lookbacks.

## How to run

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 NDJSON on stdin/stdout
```

## Dev-window check

Replaying the published 136-bar dev dataset through the bot
(next-bar-open fills, 10 bps fee + 5 bps slippage + depth
impact, final liquidation at the last close) gives net PnL
about +$1,123 on $10,000 with 44 trades and 3.40% max
drawdown, versus the previous version's +$1,114 / 44 trades /
3.39% and the original reserve-tranche version's
-$380 / 39 trades / 5.56%. Robustness checks on the same bars
(halves, price-mirrored series, rolling 72-bar windows,
bootstrap paths including fresh seeds) were used to pick this
parameter set over nearby variants — including ones with a
higher dev number but weaker mirrored/bootstrap results —
rather than to maximise the dev number alone.
Past dev results do not guarantee the unseen scoring window.

## License

MIT — see [LICENSE](LICENSE).
