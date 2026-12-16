# Polar Night Reserve Tranches

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/qingwaUU/polar-night-2351-dec16/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

A cash-heavy staged dip-buy / mean-reversion bot for the Polar Night SOL
Hourly Sprint (72 hourly bars, 7 symbols, $10,000, long only). Momentum
rotation is the crowded trade in a 3-day window; this bot instead keeps
most of its powder dry and spends it only when prices have actually
fallen, which is how it tries to beat equal-weight buy-and-hold without
ever risking the 25% max-drawdown guardrail.

## Strategy

- **Core seat (37% invested, 63% cash reserve).** On the first tradable
  bar: SOL / WETH / JITOSOL 7% of equity each, RAY / WIF / POPCAT /
  FARTCOIN 4% each. If the median 24h return across symbols is below
  -8% (crashing at the open), the core seat is halved.
- **Dip tranches.** Per symbol, when the close is 4% / 8% / 12% below
  its trailing-24h high close, buy +6% / +6% / +5% of equity (one
  tranche per depth level, re-armed after a recovery to within 2% of
  the high). Guards: 6-bar cooldown between buys of a name, 18% per-name
  cap, 85% total-invested cap, at least 10% cash kept unless the
  deepest tranche fires. **Trend insurance:** a tranche is skipped if
  price is below 0.90 x SMA36 and the 6h return is below -5% (a falling
  knife still accelerating); the -12% tranche may override.
- **Time deployment.** So a straight-up window is not missed: at trading
  bars 24 and 48, if invested is below 55% / 70% of equity, buy 5%
  steps into the two names with the best 12h return among those above
  their SMA12, re-checked every 6 bars until bar 60.
- **Exits.** Take-profit +6% vs average cost sells 50%, +11% sells 50%
  of the remainder; a mean-reversion stretch (close >= 1.06 x SMA24)
  sells 50%; a trailing lock (position peaked >= +3%, then fell >= 4%
  from the peak) sells all; stops at -9% (sell 50%) and -13% (sell
  all). After a full exit, dip tranches can re-enter after the cooldown.
- **Drawdown brake.** Equity drawdown from peak >= 8%: sell 50% of
  every position and block new buys for 12 bars. >= 12%: sell
  everything and block buys for 18 bars. The guardrail is 25%; this
  stays far under it.
- **Trade-count guardrail.** The core seat is 7 buys; tranches, time
  deployment and exits add more. If filled trades are still below 10
  by trading bar 54, the bot trims 25% of its two largest positions and,
  6 bars later if still short, buys back 3% in SOL and WETH. Minimum
  order size is $40 — no churn.
- **Endgame.** No new buys after trading bar 66; sells allowed through
  bar 70; no forced flattening at the end (final equity marks open
  positions, flattening only pays fees).

Order hygiene: at most 10 orders per reply, buys sum to at most 98% of
cash, estimated post-buy weight per name at most 18% of equity,
`max_slippage_bps` 80, unique deterministic client ids. Warmup bars
(`warmup_bars` in hello, or a `warmup` fill rejection) are history
only — no orders are placed on them. The bot is fully deterministic:
no randomness, no wall clock, no network, Python standard library only.

## How to run

```sh
python3 main.py        # speaks agent-fun/bars-replay/v1 NDJSON on stdin/stdout
python3 backtest.py    # window table on the dev dataset bars
python3 backtest.py --emit | python3 main.py   # replay the primary window
```

`backtest.py` optionally takes a bars directory argument. It drives the
real `Bot` class from `main.py`, fills orders at the next bar's open
with 15 bps total cost (10 bps fee + 5 bps slippage), marks equity at
each close, and compares against equal-weight buy-and-hold bought at
the first tradable open with the same costs. Windows start at offsets
24/32/40/48/56/64 of the 136-bar dev set (warmup = offset, length
min(72, 136 - offset)); the primary window is start 64 (72 bars).

## Backtest (dev dataset)

| window (start) | bars | trades | max DD % | bot PnL $ | buy&hold PnL $ | margin $ |
|---:|---:|---:|---:|---:|---:|---:|
| 24 | 72 | 23 | 1.29 | +112.05 | +202.70 | -90.64 |
| 32 | 72 | 19 | 1.41 | +14.77 | +16.74 | -1.97 |
| 40 | 72 | 17 | 1.50 | -87.17 | -45.60 | -41.57 |
| 48 | 72 | 18 | 2.24 | -186.80 | -472.71 | +285.91 |
| 56 | 72 | 25 | 2.70 | -199.01 | -420.31 | +221.29 |
| 64 | 72 | 19 | 2.90 | -96.52 | -289.32 | +192.80 |

The bot beats buy-and-hold in the three down windows (by $193–$286) and
trails in the up/flat windows where its cash reserve is a drag — the
intended trade for a 3-day sprint where avoiding a deep drawdown
matters more than capturing every point of upside. Every window clears
the guardrails with room: 17–25 trades (need >= 8) and max drawdown
1.29–2.90% (limit 25%).

Past dev-window results do not guarantee the unseen scoring window;
the parameters above were chosen to keep trades >= 8 and max drawdown
well under 25% in every window rather than to maximise any one window.

## License

MIT — see [LICENSE](LICENSE).
