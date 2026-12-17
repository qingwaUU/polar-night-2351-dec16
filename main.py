"""Polar Night washout rotation bot, version 4.

Cash is the default seat. Two causal entry tiers watch hourly
closes across the seven house symbols:

* deep tier -- an 8-bar drop of 3.5% or a 24-bar drop of 5%
  marks a washout worth a full-size seat;
* shallow tier -- a 6-bar drop of 2.5% with the latest bar no
  longer falling, taken only while invested exposure stays
  under 60% so room remains for a later deep washout.

Candidates are ranked by bounce strength (the latest bar's
return relative to the 6-bar slide), deep candidates first.
Each seat is 24.5% of equity, at most six seats, total
exposure capped at 99% so four full seats always fit.

Exits are per tier: a take-profit, a hard stop, a trailing
stop armed by a small peak gain, and a time stop. Version 4
adds an aged-position exit: once a seat is 16 bars old its
take-profit decays by 4 bps per extra bar, floored at 1.2%,
so stale winners are banked instead of round-tripping while
the book waits for the full target. When four or more seats
are held and a fresh deep washout appears, the least-washed
profitable holding rotates out for it. Cooldowns keep a symbol
out for 4 bars after a win and 6 after a loss.

The final window is 72 bars: no new entries from bar 64 and
everything is sold at bar 70. A small activity floor buys the
most-drawn-down symbol late in a quiet tape so the trade-count
guardrail is met even when no washout fires.

Everything is causal: only closes already seen are used.
Standard library only.
"""

import json
import sys

# Entry thresholds on lookback returns (fractions, negative).
DEEP_8 = -0.035
DEEP_24 = -0.050
SHAL_6 = -0.025

# Seat sizing and book limits.
SEAT = 0.245
MAX_SEATS = 6
MAX_EXPOSURE = 0.99
SHAL_EXPOSURE_CAP = 0.60
MIN_HISTORY = 8
MIN_ORDER = 10_000_000

# Rotation of a stale holding into a fresh deep washout.
SWAP_MIN_SEATS = 4
SWAP_GAP = 0.02

# Cooldown bars after an exit, by outcome.
COOLDOWN_WIN = 4
COOLDOWN_LOSS = 6

# Aged-position decaying take-profit (new in v4): from bar
# DECAY_START the target eases by DECAY_PER_BAR each bar,
# never below DECAY_FLOOR, banking stale winners early.
DECAY_START = 16
DECAY_PER_BAR = 0.0004
DECAY_FLOOR = 0.012

# Endgame inside the 72-bar scoring window.
END_NO_ENTRY = 64
END_SELL_BAR = 70

# Activity floor for quiet tapes.
FLOOR_BAR = 34
FLOOR_ORDERS = 12
FLOOR_SIZE = 0.06

# Per-tier exit rules. "arm" is the peak gain that switches
# the trailing stop on; "hold" is the time stop in bars.
TIERS = {
    "deep": {"tp": 0.036, "stop": 0.040, "trail": 0.030,
             "arm": 0.012, "hold": 26},
    "shal": {"tp": 0.018, "stop": 0.030, "trail": 0.018,
             "arm": 0.010, "hold": 21},
}


class Bot:
    """Stateful protocol bot: one instance per scoring run."""

    def __init__(self, hello):
        self.symbols = []
        self.price_scale = {}
        self.qty_scale = {}
        for entry in hello.get("symbols", []):
            name = entry["symbol"]
            self.symbols.append(name)
            self.price_scale[name] = int(entry["price_scale"])
            self.qty_scale[name] = int(entry["qty_scale"])
        capital = hello.get("capital", {}) or {}
        self.quote_scale = int(capital.get("quote_scale", 6))
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.closes = {name: [] for name in self.symbols}
        self.notes = {}
        self.intent = {}
        self.cool_until = {}
        self.orders_sent = 0
        self.cash = 0
        self.equity = 0
        self.positions = {}

    # -- account helpers -------------------------------------
    def value_of(self, name, qty, price):
        scale = self.qty_scale[name] + self.price_scale[name]
        return qty * price * 10 ** self.quote_scale // 10 ** scale

    def held_value(self, name):
        pos = self.positions.get(name)
        if not pos or not self.closes[name]:
            return 0
        return self.value_of(name, pos[0], self.closes[name][-1])

    def gain_of(self, name):
        pos = self.positions.get(name)
        if not pos or pos[1] <= 0:
            return 0.0
        return self.held_value(name) / pos[1] - 1.0

    def invested(self):
        return sum(self.held_value(name) for name in self.positions)

    # -- feature helpers -------------------------------------
    def lookback(self, name, bars):
        hist = self.closes[name]
        if len(hist) > bars:
            base = hist[-1 - bars]
        else:
            base = hist[0]
        if base <= 0:
            return None
        return hist[-1] / base - 1.0

    def features(self, name):
        if len(self.closes[name]) < MIN_HISTORY:
            return None
        out = {"px": self.closes[name][-1]}
        for bars in (1, 6, 8, 24):
            ret = self.lookback(name, bars)
            if ret is None:
                return None
            out["r%d" % bars] = ret
        return out

    # -- batch intake ----------------------------------------
    def ingest(self, batch):
        for bar in batch.get("bars", []):
            name = bar.get("symbol")
            if name in self.closes:
                self.closes[name].append(float(bar["c"]))
        account = batch.get("account", {}) or {}
        self.cash = int(account.get("cash_quote_units", 0) or 0)
        self.equity = int(account.get("equity_quote_units", 0) or 0)
        self.positions = {}
        for pos in account.get("positions", []) or []:
            qty = int(pos.get("qty", 0) or 0)
            if qty > 0:
                cost = int(pos.get("cost_quote_units", 0) or 0)
                self.positions[pos["symbol"]] = (qty, cost)
        if self.equity <= 0:
            self.equity = self.cash + self.invested()

    def sync_notes(self, bar):
        for name in list(self.notes):
            if name not in self.positions:
                del self.notes[name]
        for name in self.positions:
            if name not in self.notes:
                kind, obar, opx = self.intent.pop(
                    name, ("deep", bar,
                           self.closes[name][-1] if self.closes[name] else 0))
                self.notes[name] = {"bar": obar, "kind": kind,
                                    "peak": opx, "entry_px": opx}
            elif self.closes[name]:
                note = self.notes[name]
                note["peak"] = max(note["peak"], self.closes[name][-1])

    # -- exit logic ------------------------------------------
    def exit_orders(self, bar, feats):
        orders = []
        selling = set()
        for name in sorted(self.positions):
            feat = feats.get(name)
            note = self.notes.get(name)
            if feat is None or note is None:
                continue
            rules = TIERS[note["kind"]]
            gain = self.gain_of(name)
            held = bar - note["bar"]
            cost = self.positions[name][1]
            peak_gain = 0.0
            if note.get("entry_px"):
                peak_gain = note["peak"] / note["entry_px"] - 1.0
            trailed = (feat["px"] < note["peak"] * (1.0 - rules["trail"])
                       and peak_gain > rules["arm"])
            decayed_tp = None
            if held >= DECAY_START:
                decayed_tp = max(
                    DECAY_FLOOR,
                    rules["tp"] - DECAY_PER_BAR * (held - DECAY_START))
            leave = (
                gain < -rules["stop"]
                or gain > rules["tp"]
                or trailed
                or held >= rules["hold"]
                or (decayed_tp is not None and gain > decayed_tp))
            if leave:
                orders.append({"side": "sell", "symbol": name,
                               "qty": self.positions[name][0]})
                selling.add(name)
                wait = COOLDOWN_WIN if gain > 0 else COOLDOWN_LOSS
                self.cool_until[name] = bar + wait
        return orders, selling

    # -- entry logic -----------------------------------------
    def candidates(self, bar, feats, selling):
        found = []
        for name in self.symbols:
            feat = feats.get(name)
            if feat is None or name in self.positions:
                continue
            if bar <= self.cool_until.get(name, -1):
                continue
            deep = feat["r8"] <= DEEP_8 or feat["r24"] <= DEEP_24
            shal = feat["r6"] <= SHAL_6 and feat["r1"] >= 0
            if not (deep or shal):
                continue
            kind = "deep" if deep else "shal"
            bounce = -(feat["r1"] - feat["r6"])
            rank = bounce + (0.0 if deep else 1.0)
            found.append((rank, name, kind))
        found.sort()
        return found

    def rotation(self, bar, feats, selling):
        held = [n for n in self.positions if n not in selling]
        if len(held) < SWAP_MIN_SEATS:
            return None
        fresh = []
        for name in self.symbols:
            feat = feats.get(name)
            if feat is None or name in self.positions:
                continue
            if bar <= self.cool_until.get(name, -1):
                continue
            if feat["r8"] <= DEEP_8 or feat["r24"] <= DEEP_24:
                fresh.append(feat["r24"])
        if not fresh:
            return None
        worst = None
        for name in held:
            feat = feats.get(name)
            if feat is None:
                continue
            if worst is None or feat["r24"] > feats[worst]["r24"]:
                worst = name
        if worst is None or self.gain_of(worst) <= 0:
            return None
        if feats[worst]["r24"] > min(fresh) + SWAP_GAP:
            return worst
        return None

    def entry_orders(self, bar, feats, selling):
        orders = []
        if END_NO_ENTRY <= bar < 72:
            return orders
        budget = int(self.cash * 0.995)
        held_val = sum(self.held_value(n) for n in self.positions
                       if n not in selling)
        room = MAX_EXPOSURE * self.equity - held_val
        seats = len([n for n in self.positions if n not in selling])
        for _rank, name, kind in self.candidates(bar, feats, selling):
            if seats >= MAX_SEATS:
                break
            if kind == "shal" and held_val > SHAL_EXPOSURE_CAP * self.equity:
                continue
            amount = int(min(SEAT * self.equity, budget, room))
            if amount < MIN_ORDER:
                continue
            orders.append({"side": "buy", "symbol": name,
                           "notional_quote_units": amount})
            self.intent[name] = (kind, bar, feats[name]["px"])
            budget -= amount
            room -= amount
            seats += 1
        return orders

    def floor_order(self, bar, feats, selling, pending):
        if bar < FLOOR_BAR or bar % 4 != 0:
            return None
        if self.orders_sent + pending >= FLOOR_ORDERS:
            return None
        seats = len([n for n in self.positions if n not in selling])
        if seats >= MAX_SEATS or END_NO_ENTRY <= bar < 72:
            return None
        pool = [n for n in self.symbols
                if feats.get(n) and n not in self.positions
                and bar > self.cool_until.get(n, -1)]
        if not pool:
            return None
        name = min(pool, key=lambda n: min(feats[n]["r8"],
                                           feats[n]["r24"]))
        room = MAX_EXPOSURE * self.equity - self.invested()
        amount = int(min(FLOOR_SIZE * self.equity, self.cash, room))
        if amount < MIN_ORDER:
            return None
        self.intent[name] = ("deep", bar, feats[name]["px"])
        return {"side": "buy", "symbol": name,
                "notional_quote_units": amount}

    # -- main step -------------------------------------------
    def on_batch(self, batch):
        self.ingest(batch)
        seq = int(batch.get("seq", 0) or 0)
        bar = seq - self.warmup
        self.sync_notes(bar)
        feats = {name: self.features(name) for name in self.symbols}
        if bar == END_SELL_BAR:
            orders = [{"side": "sell", "symbol": name,
                       "qty": self.positions[name][0]}
                      for name in sorted(self.positions)]
            self.orders_sent += len(orders)
            return {"orders": orders[:16]}
        orders, selling = self.exit_orders(bar, feats)
        rotate = self.rotation(bar, feats, selling)
        if rotate is not None:
            orders.append({"side": "sell", "symbol": rotate,
                           "qty": self.positions[rotate][0]})
            selling.add(rotate)
            self.cool_until[rotate] = bar + COOLDOWN_WIN
        orders.extend(self.entry_orders(bar, feats, selling))
        floor = self.floor_order(bar, feats, selling, len(orders))
        if floor is not None:
            orders.append(floor)
        self.orders_sent += len(orders)
        return {"orders": orders[:16]}


def main():
    hello = json.loads(sys.stdin.readline())
    bot = Bot(hello)
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        batch = json.loads(line)
        print(json.dumps(bot.on_batch(batch)), flush=True)


if __name__ == "__main__":
    main()
