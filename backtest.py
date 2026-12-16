#!/usr/bin/env python3
"""Backtest Polar Night Reserve Tranches on the dev dataset bars.

Drives the real Bot from main.py through hello/batch messages, fills
orders at the next bar's open with 15 bps total cost (10 bps fee +
5 bps slippage), marks equity at each close, and compares against an
equal-weight buy-and-hold of all seven symbols bought at the first
tradable open with the same costs.

Usage:
    python3 backtest.py [bars_dir]     # print the window table
    python3 backtest.py --emit [bars_dir]
        # print the primary-window hello/batch/done NDJSON stream
        # (feed it to `python3 main.py` for a determinism check)
"""

import gzip
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import Bot  # noqa: E402

SYMBOLS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
PRICE_SCALE = 9
QTY_SCALE = 9
QUOTE_SCALE = 6
CAPITAL = 10000.0
COST = 0.0015  # 15 bps total
OFFSETS = [24, 32, 40, 48, 56, 64]

DEFAULT_BARS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..",
    "kit-u-gentle-badger-68-polar-night-sol-c2a96242",
    "u-gentle-badger-68-polar-night-sol-c2a96242-kit",
    "dataset", "bars")


def load_bars(bars_dir):
    bars = {}
    for sym in SYMBOLS:
        path = os.path.join(bars_dir, sym + ".ndjson.gz")
        rows = []
        with gzip.open(path, "rt") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        bars[sym] = rows
    return bars


def price(raw):
    return int(raw) / (10 ** PRICE_SCALE)


def hello_msg(warmup):
    return {
        "type": "hello",
        "protocol": "agent-fun/bars-replay/v1",
        "seed": "0",
        "symbols": [{"symbol": s, "mint": "11111111111111111111111111111111",
                     "price_scale": PRICE_SCALE, "qty_scale": QTY_SCALE}
                    for s in SYMBOLS],
        "capital": {"quote": "USDC", "quote_scale": QUOTE_SCALE,
                    "quote_units": str(int(CAPITAL * 10 ** QUOTE_SCALE))},
        "bar_interval": "1h",
        "first_close_ms": 0,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
        "warmup_bars": warmup,
    }


def run_window(bars, start, emit=False):
    """Simulate trading bars [start, start+length); warmup = start."""
    total = min(len(bars[s]) for s in SYMBOLS)
    length = min(72, total - start)
    bot = Bot(hello_msg(start))
    cash = CAPITAL
    qty = {s: 0.0 for s in SYMBOLS}        # whole units
    cost = {s: 0.0 for s in SYMBOLS}       # dollars of cost basis
    pending = []                           # orders decided last bar
    trades = 0
    equity_curve = []
    messages = [hello_msg(start)] if emit else None

    for seq in range(start + length):
        fills = []
        # Fill pending orders at this bar's open.
        for order in pending:
            sym = order["symbol"]
            open_px = price(bars[sym][seq]["o"])
            if order["side"] == "buy":
                notional = int(order["notional_quote_units"]) / 10 ** QUOTE_SCALE
                if notional > cash or notional < 1.0:
                    fills.append(_fill(order, seq, "rejected",
                                       "insufficient_cash", open_px, 0.0, 0.0))
                    continue
                bought = notional * (1.0 - COST) / open_px
                cash -= notional
                qty[sym] += bought
                cost[sym] += notional
                trades += 1
                fills.append(_fill(order, seq, "filled", None, open_px,
                                   bought, notional))
            else:
                sell_qty = int(order["qty"]) / 10 ** QTY_SCALE
                sell_qty = min(sell_qty, qty[sym])
                if sell_qty <= 0:
                    fills.append(_fill(order, seq, "rejected",
                                       "insufficient_position", open_px, 0.0, 0.0))
                    continue
                proceeds = sell_qty * open_px * (1.0 - COST)
                if qty[sym] > 0:
                    cost[sym] *= max(0.0, (qty[sym] - sell_qty) / qty[sym])
                qty[sym] -= sell_qty
                cash += proceeds
                trades += 1
                fills.append(_fill(order, seq, "filled", None, open_px,
                                   sell_qty, proceeds))
        pending = []

        equity = cash + sum(qty[s] * price(bars[s][seq]["c"]) for s in SYMBOLS)
        if seq >= start:
            equity_curve.append(equity)
        batch = {
            "type": "batch",
            "seq": seq,
            "t": int(bars[SYMBOLS[0]][seq]["t"]),
            "bars": [{"symbol": s, "t": int(bars[s][seq]["t"]),
                      "o": bars[s][seq]["o"], "h": bars[s][seq]["h"],
                      "l": bars[s][seq]["l"], "c": bars[s][seq]["c"],
                      "v": bars[s][seq].get("v"),
                      "o_depth": bars[s][seq].get("o_depth", ["0"]),
                      "c_depth": bars[s][seq].get("c_depth", ["0"])}
                     for s in SYMBOLS],
            "fills": fills,
            "account": {
                "cash_quote_units": str(int(round(cash * 10 ** QUOTE_SCALE))),
                "positions": [
                    {"symbol": s,
                     "qty": str(int(round(qty[s] * 10 ** QTY_SCALE))),
                     "cost_quote_units": str(int(round(cost[s] * 10 ** QUOTE_SCALE)))}
                    for s in SYMBOLS if qty[s] > 0],
                "equity_quote_units": str(int(round(equity * 10 ** QUOTE_SCALE))),
            },
        }
        if emit:
            messages.append(batch)
        reply = bot.on_batch(batch)
        assert reply["seq"] == seq
        assert len(reply["orders"]) <= 16
        if seq < start + length - 1:
            pending = reply["orders"]

    final_equity = equity_curve[-1] if equity_curve else CAPITAL
    peak = CAPITAL
    max_dd = 0.0
    for eq in equity_curve:
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, 1.0 - eq / peak)

    # Equal-weight buy-and-hold from the first tradable open.
    bh_final = 0.0
    for sym in SYMBOLS:
        open_px = price(bars[sym][start]["o"])
        close_px = price(bars[sym][start + length - 1]["c"])
        bh_final += (CAPITAL / len(SYMBOLS)) * (1.0 - COST) * close_px / open_px

    result = {
        "start": start,
        "bars": length,
        "trades": trades,
        "max_dd_pct": max_dd * 100.0,
        "bot_pnl": final_equity - CAPITAL,
        "bh_pnl": bh_final - CAPITAL,
    }
    if emit:
        messages.append({"type": "done", "seq": start + length,
                         "reason": "end_of_data",
                         "account": {"cash_quote_units": "0", "positions": [],
                                     "equity_quote_units": "0"}})
        result["messages"] = messages
    return result


def _fill(order, seq, status, reason, open_px, qty_units, notional):
    return {
        "client_id": order["client_id"],
        "symbol": order["symbol"],
        "side": order["side"],
        "status": status,
        "reason": reason,
        "decided_bar": seq - 1,
        "fill_bar": seq,
        "price": str(int(round(open_px * 10 ** PRICE_SCALE))),
        "qty": str(int(round(qty_units * 10 ** QTY_SCALE))),
        "notional_quote_units": str(int(round(notional * 10 ** QUOTE_SCALE))),
        "fee_quote_units": "0",
    }


def main(argv):
    emit = "--emit" in argv
    args = [a for a in argv if not a.startswith("--")]
    bars_dir = args[0] if args else DEFAULT_BARS
    bars = load_bars(bars_dir)
    if emit:
        result = run_window(bars, 64, emit=True)
        for msg in result["messages"]:
            sys.stdout.write(json.dumps(msg, separators=(",", ":")) + "\n")
        return 0
    print("| window (start) | bars | trades | max DD % | bot PnL $ | "
          "buy&hold PnL $ | margin $ |")
    print("|---:|---:|---:|---:|---:|---:|---:|")
    for start in OFFSETS:
        r = run_window(bars, start)
        print("| %d | %d | %d | %.2f | %+.2f | %+.2f | %+.2f |" % (
            r["start"], r["bars"], r["trades"], r["max_dd_pct"],
            r["bot_pnl"], r["bh_pnl"], r["bot_pnl"] - r["bh_pnl"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
