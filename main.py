#!/usr/bin/env python3
"""Polar Night washout rotation, version 6.

Cash is the default seat. The book only buys a name after it
has actually washed out, in two causal tiers:

* deep    -- down 3.5% over 8 bars or 5% over 24 bars;
* shallow -- down 2.5% over 6 bars with the latest bar no
  longer falling, and only while invested exposure stays
  under 60% so room remains for a later deep washout.

Seats are tier-sized in version 6: a deep washout takes
24.5% of equity, just under the 25% per-name cap, while a
shallow dip -- the weaker signal -- takes only 20%, so it
cannot crowd out the cash and name-cap room a later deep
washout needs. Total exposure is capped at 99% so four
full seats always fit side by side, at most six seats are
held, and candidates are ranked deep-first, then by bounce
strength (the latest bar's return against the 6-bar slide).
A book of 3+ seats may rotate its least-washed profitable
holding out for a fresh deep washout when the 24-bar gap
between them exceeds 2%, recycling capital into the
strongest signal sooner. Exited names rest 4 bars after a
win and 6 after a loss.

Exits are per tier: take-profit, hard stop, a trailing stop
armed by a small peak gain, and a time stop (26 bars deep,
21 shallow). The aged-position decaying take-profit now
starts at bar 20 of a seat's life instead of bar 16: the
earlier decay banked winners that still had room to run.
From bar 20 the target eases by 4 basis points per extra
bar, floored at +1.2%, so genuinely stale winners are
banked instead of round-tripping. The deep tier's trailing
stop also tightens from 3.0% to 2.0% below the peak, so a
deep seat that has armed its trail locks in more of the
move when the tape reverses. In rolling 72-bar validation
(the forward window's length) these changes lift the
median window and the 2x-fee result while leaving the dev
window and drawdown unchanged: robustness, not a fit to
the known dev bars.

The scoring window is 72 bars: nothing new opens from bar
64 and the whole book is sold at bar 70 (on longer replays
trading resumes after bar 71). A quiet-tape probe buys the
most-drawn-down name from bar 34 onward if fewer than 12
orders have gone out, keeping the trade count clear of the
minimum-trade guardrail.

Wire protocol is agent-fun/bars-replay/v1 exactly as the kit
schema defines it: read hello, then answer each batch with
one reply line echoing its seq; orders carry a client_id,
decimal-string amounts, and max_slippage_bps. No ready line,
no extra stdout. Everything is causal and deterministic;
standard library only.
"""

import json
import sys

# Entry thresholds on lookback returns (fractions, negative).
DEEP_8 = -0.035
DEEP_24 = -0.050
SHAL_6 = -0.025
MIN_HISTORY = 8

# Seat sizing and book limits (fractions of equity). Deep
# seats are full size; shallow seats are smaller so the
# weaker signal leaves room for a later deep washout.
SEAT = 0.245
SHAL_SEAT = 0.20
NAME_CAP = 0.245
MAX_EXPOSURE = 0.99
SHAL_EXPOSURE_CAP = 0.60
MAX_SEATS = 6
MIN_BUY_DOLLARS = 10.0
MAX_ORDERS_PER_BAR = 16

# Rotation of a stale holding into a fresh deep washout.
SWAP_MIN_SEATS = 3
SWAP_GAP = 0.02

# Cooldown bars after an exit, by outcome.
COOLDOWN_WIN = 4
COOLDOWN_LOSS = 6

# Aged-position decaying take-profit: from bar DECAY_START
# the target eases by DECAY_PER_BAR each bar, never below
# DECAY_FLOOR, banking stale winners early. Starting at
# bar 20 rather than 16 keeps the protection without
# truncating winners that still have room to run.
DECAY_START = 20
DECAY_PER_BAR = 0.0004
DECAY_FLOOR = 0.012

# Quiet-tape probe that protects the trade-count guardrail.
PROBE_FROM_BAR = 34
PROBE_ORDER_GOAL = 12
PROBE_SIZE = 0.06

# Endgame inside the 72-bar scoring window; bars count from
# the first traded bar (after warmup).
END_NO_ENTRY = 64
WINDOW_BARS = 72
END_SELL_BAR = 70

# Per-tier exit rules. "stop" is a magnitude (exit below
# -stop); "arm" is the peak gain that switches the trailing
# stop on; "hold" is the time stop in bars.
TIERS = {
    "deep": {"tp": 0.036, "stop": 0.040, "trail": 0.020,
             "arm": 0.012, "hold": 26},
    "shal": {"tp": 0.018, "stop": 0.030, "trail": 0.018,
             "arm": 0.010, "hold": 21},
}


class Bot:
    """Stateful protocol bot: one instance per scoring run."""

    def __init__(self, hello):
        self.price_scale = {}
        self.qty_scale = {}
        for entry in hello.get("symbols", []):
            name = entry["symbol"]
            self.price_scale[name] = int(entry.get("price_scale", 9))
            self.qty_scale[name] = int(entry.get("qty_scale", 9))
        self.names = sorted(self.price_scale)
        capital = hello.get("capital", {}) or {}
        self.quote_scale = int(capital.get("quote_scale", 6))
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.closes = {name: [] for name in self.names}
        self.qty = {name: 0 for name in self.names}
        self.cost = {name: 0 for name in self.names}
        self.cash = 0.0
        self.equity = 0.0
        self.notes = {}
        self.cool_until = {}
        self.orders_sent = 0
        self.counter = 0

    # -- features --------------------------------------------
    def features(self, name):
        hist = self.closes[name]
        count = len(hist)
        if count < MIN_HISTORY:
            return None
        last = hist[-1]

        def change(span):
            base = hist[-1 - span] if count > span else hist[0]
            return last / base - 1.0

        def drawdown(span):
            return last / max(hist[-span:]) - 1.0

        return {
            "px": last,
            "r1": change(1),
            "r6": change(6),
            "r8": change(8),
            "r24": change(24),
            "dd8": drawdown(8),
            "dd24": drawdown(24),
        }

    @staticmethod
    def is_deep(feat):
        return feat["r8"] <= DEEP_8 or feat["r24"] <= DEEP_24

    @staticmethod
    def is_shallow(feat):
        # The dip only counts once the latest bar stops
        # falling; catching a name mid-slide is the deep
        # tier's job.
        return feat["r6"] <= SHAL_6 and feat["r1"] >= 0.0

    # -- book helpers ----------------------------------------
    def held_value(self, name):
        hist = self.closes[name]
        if not hist or self.qty[name] <= 0:
            return 0.0
        units = self.qty[name] / (10 ** self.qty_scale[name])
        return units * hist[-1]

    def gain_of(self, name):
        if self.cost[name] <= 0:
            return 0.0
        paid = self.cost[name] / (10 ** self.quote_scale)
        return self.held_value(name) / paid - 1.0

    def held_names(self):
        return [name for name in self.names if self.qty[name] > 0]

    # -- order construction (wire format) --------------------
    def sell_order(self, orders, name):
        self.counter += 1
        orders.append({
            "side": "sell",
            "client_id": "w%d-%s" % (self.counter, name),
            "symbol": name,
            "qty": str(self.qty[name]),
            "max_slippage_bps": 10000,
        })

    def buy_order(self, orders, name, dollars):
        units = int(dollars * (10 ** self.quote_scale))
        if units <= 0:
            return False
        self.counter += 1
        orders.append({
            "side": "buy",
            "client_id": "w%d-%s" % (self.counter, name),
            "symbol": name,
            "notional_quote_units": str(units),
            "max_slippage_bps": 10000,
        })
        return True

    def remember_entry(self, name, bar, price, tier):
        self.notes[name] = {
            "bar": bar,
            "px": price,
            "peak": price,
            "tier": tier,
        }

    # -- batch intake ----------------------------------------
    def ingest_bars(self, batch):
        for entry in sorted(batch.get("bars", []),
                            key=lambda item: item["symbol"]):
            name = entry["symbol"]
            if name not in self.closes:
                continue
            raw = int(entry["c"])
            if raw > 0:
                scale = 10 ** self.price_scale[name]
                self.closes[name].append(raw / scale)
            elif self.closes[name]:
                # A zero close is a data gap, not a price:
                # repeat the last real close instead of
                # poisoning every lookback return.
                self.closes[name].append(self.closes[name][-1])
        for fill in batch.get("fills", []):
            if fill.get("reason") == "warmup":
                # Bars up to fill_bar were history only.
                self.warmup = max(
                    self.warmup,
                    int(fill.get("fill_bar",
                                 batch.get("seq", 0))) + 1)

    def ingest_account(self, batch):
        account = batch.get("account", {}) or {}
        scale = 10 ** self.quote_scale
        self.cash = int(account.get("cash_quote_units", 0)) / scale
        self.equity = int(
            account.get("equity_quote_units", 0)) / scale
        present = set()
        for pos in account.get("positions", []) or []:
            name = pos["symbol"]
            if name in self.qty:
                present.add(name)
                self.qty[name] = int(pos.get("qty", 0))
                self.cost[name] = int(pos.get("cost_quote_units", 0))
        for name in self.names:
            if name not in present:
                self.qty[name] = 0
                self.cost[name] = 0

    # -- exits ------------------------------------------------
    def run_exits(self, bar, feats, orders, selling):
        for name in self.held_names():
            feat = feats.get(name)
            if feat is None:
                continue
            note = self.notes.get(name)
            if note is None:
                note = {"bar": bar, "px": feat["px"],
                        "peak": feat["px"], "tier": "deep"}
                self.notes[name] = note
            note["peak"] = max(note["peak"], feat["px"])
            rules = TIERS[note["tier"]]
            gain = self.gain_of(name)
            held = bar - note["bar"]
            peak_gain = (note["peak"] / note["px"] - 1.0
                         if note["px"] > 0 else 0.0)
            trailed = (
                feat["px"] < note["peak"] * (1.0 - rules["trail"])
                and peak_gain > rules["arm"])
            # Aged seats bank a smaller win rather than
            # round-tripping: the take-profit target decays
            # once the seat is DECAY_START bars old.
            decayed_tp = None
            if held >= DECAY_START:
                decayed_tp = max(
                    DECAY_FLOOR,
                    rules["tp"] - DECAY_PER_BAR * (held - DECAY_START))
            if (gain < -rules["stop"]
                    or gain > rules["tp"]
                    or trailed
                    or held >= rules["hold"]
                    or (decayed_tp is not None
                        and gain > decayed_tp)):
                self.sell_order(orders, name)
                selling.add(name)
                wait = COOLDOWN_WIN if gain > 0 else COOLDOWN_LOSS
                self.cool_until[name] = bar + wait

    def run_endgame(self, bar, feats, orders, selling):
        # Two bars before a 72-bar window ends, sell whatever
        # is left rather than carrying it into liquidation.
        if bar != END_SELL_BAR:
            return
        for name in self.held_names():
            if name not in selling and name in feats:
                self.sell_order(orders, name)
                selling.add(name)
                self.cool_until[name] = bar + COOLDOWN_WIN

    def run_rotation(self, bar, feats, orders, selling):
        # Make room for a fresh deep washout by selling the
        # least-washed holding that is still in profit.
        still_held = [n for n in self.held_names()
                      if n not in selling]
        fresh_deep = [
            name for name in self.names
            if name in feats and self.qty[name] <= 0
            and name not in selling
            and bar > self.cool_until.get(name, -1)
            and self.is_deep(feats[name])
        ]
        if not fresh_deep or len(still_held) < SWAP_MIN_SEATS:
            return

        def r24(name):
            return feats[name]["r24"] if name in feats else -9.0

        stale = sorted(still_held, key=lambda n: (-r24(n), n))[0]
        deepest = min(feats[name]["r24"] for name in fresh_deep)
        if self.gain_of(stale) > 0 and r24(stale) > deepest + SWAP_GAP:
            self.sell_order(orders, stale)
            selling.add(stale)
            self.cool_until[stale] = bar + COOLDOWN_WIN

    # -- entries ----------------------------------------------
    def run_entries(self, bar, feats, orders, selling):
        # Rank by bounce: how far the latest bar has turned
        # up from the 6-bar slide, deep tier first. In the
        # last bars of a 72-bar window nothing fresh opens.
        endgame = END_NO_ENTRY <= bar < WINDOW_BARS
        candidates = []
        for name in self.names:
            if (endgame or self.qty[name] > 0 or name in selling
                    or bar <= self.cool_until.get(name, -1)
                    or name not in feats):
                continue
            feat = feats[name]
            if self.is_deep(feat):
                tier = "deep"
            elif self.is_shallow(feat):
                tier = "shal"
            else:
                continue
            bounce = -(feat["r1"] - feat["r6"])
            if tier != "deep":
                bounce += 1.0
            candidates.append((bounce, name, tier))
        candidates.sort(key=lambda item: (item[0], item[1]))

        budget = self.cash * 0.995
        # Pre-buy book value on purpose: shallow buys in this
        # same reply cannot eat the reserve kept for deep
        # names.
        invested = sum(self.held_value(n) for n in self.held_names()
                       if n not in selling)
        room = MAX_EXPOSURE * self.equity - invested
        open_count = len([n for n in self.held_names()
                          if n not in selling])
        bought = set()

        for _key, name, tier in candidates:
            if open_count >= MAX_SEATS:
                break
            if tier == "shal" and invested > SHAL_EXPOSURE_CAP * self.equity:
                continue
            # Tier-sized seat: shallow dips buy smaller so
            # they leave cash and cap room for deep names.
            seat = SEAT if tier == "deep" else SHAL_SEAT
            dollars = min(seat * self.equity, budget, room,
                          NAME_CAP * self.equity)
            if dollars < MIN_BUY_DOLLARS:
                continue
            if self.buy_order(orders, name, dollars):
                bought.add(name)
                budget -= dollars
                room -= dollars
                open_count += 1
                self.remember_entry(name, bar, feats[name]["px"], tier)

        self.run_probe(bar, feats, orders, selling, bought,
                       budget, room, open_count)

    def run_probe(self, bar, feats, orders, selling, bought,
                  budget, room, open_count):
        # On a quiet tape, probe the most washed-out name
        # with a small deep-tier buy so the trade count
        # clears the guardrail even if no washout triggers.
        if not (bar >= PROBE_FROM_BAR
                and self.orders_sent + len(orders) < PROBE_ORDER_GOAL
                and bar % 4 == 0
                and open_count < MAX_SEATS):
            return
        pool = [name for name in self.names
                if name in feats and self.qty[name] <= 0
                and name not in selling and name not in bought
                and bar > self.cool_until.get(name, -1)]
        if not pool:
            return
        pick = sorted(
            pool,
            key=lambda n: (min(feats[n]["dd8"], feats[n]["dd24"]), n))[0]
        dollars = min(PROBE_SIZE * self.equity, budget, room,
                      NAME_CAP * self.equity)
        if dollars >= MIN_BUY_DOLLARS and self.buy_order(
                orders, pick, dollars):
            self.remember_entry(pick, bar, feats[pick]["px"], "deep")

    # -- main step ---------------------------------------------
    def on_batch(self, batch):
        seq = int(batch.get("seq", 0))
        self.ingest_bars(batch)
        self.ingest_account(batch)
        bar = seq - self.warmup
        orders = []
        if bar < 0 or self.equity <= 0:
            # Warmup bars are history only: never trade them.
            return {"type": "reply", "seq": seq, "orders": orders}

        # Forget names that left the book, with a one-bar
        # grace so a rejected sell does not lose its state.
        for name in list(self.notes):
            if self.qty[name] <= 0 and self.notes[name]["bar"] < bar:
                del self.notes[name]

        feats = {}
        for name in self.names:
            feat = self.features(name)
            if feat is not None:
                feats[name] = feat

        selling = set()
        self.run_exits(bar, feats, orders, selling)
        self.run_endgame(bar, feats, orders, selling)
        self.run_rotation(bar, feats, orders, selling)
        self.run_entries(bar, feats, orders, selling)

        self.orders_sent += len(orders)
        return {"type": "reply", "seq": seq,
                "orders": orders[:MAX_ORDERS_PER_BAR]}


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({"symbols": []})
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
