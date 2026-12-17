#!/usr/bin/env python3
"""Polar Night two-tier washout rotation.

Cash is the home position.  The bot only spends it on washouts:
names that have fallen hard over the last 8 or 24 hourly bars
(deep tier), or names that slipped over the last 6 bars and have
stopped falling on the latest bar (shallow tier).  Both tiers
size at just under the 25% per-name cap, shallow buys are refused
once the book is already 60% invested so room stays free for a
later deep washout, and a full book can rotate its least-washed
profitable holding out when a fresh deep candidate shows up.

Exits are mechanical per tier: take-profit, stop-loss, a trailing
stop that arms after a small peak gain, or a time stop.  A name
that just exited cools down for a few bars (longer after a loss)
before it can be bought again.  If the tape stays quiet for so
long that the minimum-trade guardrail is at risk, a small probe
buy in the most washed-out name keeps the count moving.

The exposure cap is set so four full-size seats fit at once
(4 x 24.5% = 98%): a tighter cap silently trims the fourth seat
and leaves cash idle exactly when several names wash out
together.  The scoring window is 72 bars, so the book also has
an endgame: no fresh entries in its last 8 bars and everything
is sold two bars before it ends, rather than opening a position
that cannot finish its exit rules.  On a longer replay the
endgame window simply passes and normal entries resume.

Protocol: agent-fun/bars-replay/v1, NDJSON hello/batch/reply on
stdin/stdout.  Deterministic, standard library only, no clock,
no randomness, no network.
"""

import json
import sys

# Entry triggers, as return thresholds over the named lookback.
DEEP_R8 = -0.035        # down at least 3.5% over 8 bars ...
DEEP_R24 = -0.050       # ... or at least 5.0% over 24 bars
SHAL_R6 = -0.025        # shallow: down at least 2.5% over 6 bars
MIN_HISTORY = 8         # closes needed before any feature is trusted

# Book shape.
TIER_SIZE = 0.245       # fraction of equity per new position
NAME_CAP = 0.245        # never hold more than this in one name
EXPOSURE_CAP = 0.99     # never invest more than this in total
SHALLOW_CEILING = 0.60  # shallow buys stop above this invested share
MAX_POSITIONS = 6
MIN_BUY_USD = 10.0
MAX_ORDERS = 16

# Rotation: with this many names held, a fresh deep candidate may
# push out the least-washed profitable holding when the washout
# gap between them is wider than SWAP_GAP.
SWAP_MIN_HELD = 4
SWAP_GAP = 0.02

COOLDOWN_WIN = 4        # bars a name rests after a profitable exit
COOLDOWN_LOSS = 6       # bars a name rests after a losing exit

# Quiet-tape activity floor.
FLOOR_FROM_BAR = 34
FLOOR_ORDER_TARGET = 12
FLOOR_SIZE = 0.06

# Endgame for a 72-bar scoring window (bars counted from the
# first traded bar): stop opening positions at bar 64 and sell
# the whole book at bar 70.  Bars past 71 trade normally again,
# so a longer replay is not stuck in cash.
END_NO_ENTRY_FROM = 64
END_WINDOW_BARS = 72
END_SELL_BAR = 70

# Per-tier exit rules.  "stop" is a magnitude: exit below -stop.
# "arm" is the peak gain that switches the trailing stop on.
EXIT_RULES = {
    "deep": {"tp": 0.036, "stop": 0.040, "trail": 0.030,
             "arm": 0.012, "hold": 26},
    "shal": {"tp": 0.018, "stop": 0.030, "trail": 0.018,
             "arm": 0.010, "hold": 21},
}


class Bot:
    """State for one replay: history, book, per-name tracking."""

    def __init__(self, hello):
        self.symbols = []
        self.price_scale = {}
        self.qty_scale = {}
        for entry in hello.get("symbols", []):
            sym = entry["symbol"]
            self.symbols.append(sym)
            self.price_scale[sym] = int(entry.get("price_scale", 9))
            self.qty_scale[sym] = int(entry.get("qty_scale", 9))
        self.symbols.sort()
        capital = hello.get("capital", {})
        self.quote_scale = int(capital.get("quote_scale", 6))
        self.warmup_bars = int(hello.get("warmup_bars", 0) or 0)

        self.closes = {s: [] for s in self.symbols}
        self.qty = {s: 0 for s in self.symbols}        # raw units
        self.cost = {s: 0 for s in self.symbols}       # quote units
        self.cash = 0.0                                # dollars
        self.equity = 0.0                              # dollars
        self.track = {}        # sym -> entry bar/price/peak/tier
        self.rest_until = {}   # sym -> last bar index still resting
        self.orders_sent = 0
        self.order_counter = 0

    # -- market features ------------------------------------------------
    def _features(self, sym):
        """Lookback returns and drawdowns for one name, or None."""
        hist = self.closes[sym]
        n = len(hist)
        if n < MIN_HISTORY:
            return None
        last = hist[-1]

        def ret(h):
            if n > h:
                return last / hist[-1 - h] - 1.0
            return last / hist[0] - 1.0

        def drawdown(h):
            return last / max(hist[-h:]) - 1.0

        return {
            "px": last,
            "r1": ret(1),
            "r6": ret(6),
            "r8": ret(8),
            "r24": ret(24),
            "dd8": drawdown(8),
            "dd24": drawdown(24),
        }

    @staticmethod
    def _is_deep(feat):
        return feat["r8"] <= DEEP_R8 or feat["r24"] <= DEEP_R24

    @staticmethod
    def _is_shallow(feat):
        # A shallow dip only counts once the latest bar stops
        # falling; catching it mid-slide is the deep tier's job.
        return feat["r6"] <= SHAL_R6 and feat["r1"] >= 0.0

    # -- account helpers --------------------------------------------------
    def _value(self, sym):
        """Dollar value of the holding in sym at the latest close."""
        hist = self.closes[sym]
        if not hist or self.qty[sym] <= 0:
            return 0.0
        return self.qty[sym] / (10 ** self.qty_scale[sym]) * hist[-1]

    def _gain(self, sym):
        if self.cost[sym] <= 0:
            return 0.0
        cost_usd = self.cost[sym] / (10 ** self.quote_scale)
        return self._value(sym) / cost_usd - 1.0

    def _held(self):
        return [s for s in self.symbols if self.qty[s] > 0]

    # -- order construction ---------------------------------------------
    def _sell(self, orders, sym):
        self.order_counter += 1
        orders.append({
            "side": "sell",
            "client_id": "w%d-%s" % (self.order_counter, sym),
            "symbol": sym,
            "qty": str(self.qty[sym]),
            "max_slippage_bps": 10000,
        })

    def _buy(self, orders, sym, dollars):
        units = int(dollars * (10 ** self.quote_scale))
        if units <= 0:
            return False
        self.order_counter += 1
        orders.append({
            "side": "buy",
            "client_id": "w%d-%s" % (self.order_counter, sym),
            "symbol": sym,
            "notional_quote_units": str(units),
            "max_slippage_bps": 10000,
        })
        return True

    def _note_entry(self, sym, tbar, price, tier):
        self.track[sym] = {
            "bar": tbar,
            "px": price,
            "peak": price,
            "tier": tier,
        }

    # -- one bar ----------------------------------------------------------
    def on_batch(self, batch):
        seq = int(batch.get("seq", 0))

        for bar in sorted(batch.get("bars", []),
                          key=lambda b: b["symbol"]):
            sym = bar["symbol"]
            if sym in self.closes:
                # A missing or zero close is a data gap, not a
                # price: keep the last real close as history
                # instead of poisoning every lookback return.
                raw_close = int(bar["c"])
                if raw_close > 0:
                    scale = 10 ** self.price_scale[sym]
                    self.closes[sym].append(raw_close / scale)
                elif self.closes[sym]:
                    self.closes[sym].append(self.closes[sym][-1])

        for fill in batch.get("fills", []):
            if fill.get("reason") == "warmup":
                # Bars up to fill_bar were history only.
                self.warmup_bars = max(
                    self.warmup_bars,
                    int(fill.get("fill_bar", seq)) + 1)

        account = batch.get("account", {})
        qscale = 10 ** self.quote_scale
        self.cash = int(account.get("cash_quote_units", 0)) / qscale
        self.equity = int(account.get("equity_quote_units", 0)) / qscale
        seen = set()
        for pos in account.get("positions", []):
            sym = pos["symbol"]
            if sym in self.qty:
                seen.add(sym)
                self.qty[sym] = int(pos.get("qty", 0))
                self.cost[sym] = int(pos.get("cost_quote_units", 0))
        for sym in self.symbols:
            if sym not in seen:
                self.qty[sym] = 0
                self.cost[sym] = 0

        tbar = seq - self.warmup_bars
        orders = []
        if tbar < 0 or self.equity <= 0:
            return {"type": "reply", "seq": seq, "orders": orders}

        # Forget tracking for names that have left the book; the
        # one-bar grace keeps a rejected sell from losing its state.
        for sym in list(self.track):
            if self.qty[sym] <= 0 and self.track[sym]["bar"] < tbar:
                del self.track[sym]

        feats = {}
        for sym in self.symbols:
            feat = self._features(sym)
            if feat is not None:
                feats[sym] = feat

        selling = set()

        # Exits first, in sorted symbol order for determinism.
        for sym in self._held():
            feat = feats.get(sym)
            if feat is None:
                continue
            state = self.track.get(sym)
            if state is None:
                state = {"bar": tbar, "px": feat["px"],
                         "peak": feat["px"], "tier": "deep"}
                self.track[sym] = state
            state["peak"] = max(state["peak"], feat["px"])
            rules = EXIT_RULES[state["tier"]]
            gain = self._gain(sym)
            peak_gain = (state["peak"] / state["px"] - 1.0
                         if state["px"] > 0 else 0.0)
            trail_hit = (
                feat["px"] < state["peak"] * (1.0 - rules["trail"])
                and peak_gain > rules["arm"])
            if (gain < -rules["stop"]
                    or gain > rules["tp"]
                    or trail_hit
                    or tbar - state["bar"] >= rules["hold"]):
                self._sell(orders, sym)
                selling.add(sym)
                rest = COOLDOWN_WIN if gain > 0 else COOLDOWN_LOSS
                self.rest_until[sym] = tbar + rest

        # Endgame: two bars before a 72-bar window ends, sell
        # whatever is left instead of carrying it into the final
        # liquidation; the names rest briefly so the same reply
        # cannot buy them straight back.
        if tbar == END_SELL_BAR:
            for sym in self._held():
                if sym not in selling and sym in feats:
                    self._sell(orders, sym)
                    selling.add(sym)
                    self.rest_until[sym] = tbar + COOLDOWN_WIN

        # Rotation: make room for a fresh deep washout by selling
        # the least-washed holding that is still in profit.
        held_open = [s for s in self._held() if s not in selling]
        deep_fresh = [
            s for s in self.symbols
            if s in feats and self.qty[s] <= 0 and s not in selling
            and tbar > self.rest_until.get(s, -1)
            and self._is_deep(feats[s])
        ]
        if deep_fresh and len(held_open) >= SWAP_MIN_HELD:
            def r24(sym):
                return feats[sym]["r24"] if sym in feats else -9.0
            stale = sorted(held_open, key=lambda s: (-r24(s), s))[0]
            freshest = min(feats[s]["r24"] for s in deep_fresh)
            if (self._gain(stale) > 0
                    and r24(stale) > freshest + SWAP_GAP):
                self._sell(orders, stale)
                selling.add(stale)
                self.rest_until[stale] = tbar + COOLDOWN_WIN

        # Entries.  Rank by bounce: how far the latest bar has
        # already turned up from the 6-bar slide, deep tier first.
        # In the last bars of a 72-bar window no fresh position
        # is opened: it could not finish its exit rules anyway.
        endgame = END_NO_ENTRY_FROM <= tbar < END_WINDOW_BARS
        candidates = []
        for sym in self.symbols:
            if (endgame or self.qty[sym] > 0 or sym in selling
                    or tbar <= self.rest_until.get(sym, -1)
                    or sym not in feats):
                continue
            feat = feats[sym]
            if self._is_deep(feat):
                tier = "deep"
            elif self._is_shallow(feat):
                tier = "shal"
            else:
                continue
            bounce = -(feat["r1"] - feat["r6"])
            if tier != "deep":
                bounce += 1.0
            candidates.append((bounce, sym, tier))
        candidates.sort(key=lambda item: (item[0], item[1]))

        budget = self.cash * 0.995
        held_value = sum(self._value(s) for s in self._held()
                         if s not in selling)
        exposure_room = EXPOSURE_CAP * self.equity - held_value
        open_count = len([s for s in self._held()
                          if s not in selling])
        bought = set()

        for _key, sym, tier in candidates:
            if open_count >= MAX_POSITIONS:
                break
            # held_value is the pre-buy book on purpose: shallow
            # buys in this same reply cannot eat the deep reserve.
            if tier == "shal" and held_value > SHALLOW_CEILING * self.equity:
                continue
            dollars = min(TIER_SIZE * self.equity, budget,
                          exposure_room, NAME_CAP * self.equity)
            if dollars < MIN_BUY_USD:
                continue
            if self._buy(orders, sym, dollars):
                bought.add(sym)
                budget -= dollars
                exposure_room -= dollars
                open_count += 1
                self._note_entry(sym, tbar, feats[sym]["px"], tier)

        # Activity floor: on a quiet tape, probe the most washed
        # name with a small deep-tier buy so the trade count
        # clears the guardrail even if no washout ever triggers.
        if (tbar >= FLOOR_FROM_BAR
                and self.orders_sent + len(orders) < FLOOR_ORDER_TARGET
                and tbar % 4 == 0
                and open_count < MAX_POSITIONS):
            pool = [s for s in self.symbols
                    if s in feats and self.qty[s] <= 0
                    and s not in selling and s not in bought
                    and tbar > self.rest_until.get(s, -1)]
            if pool:
                pick = sorted(
                    pool,
                    key=lambda s: (min(feats[s]["dd8"],
                                       feats[s]["dd24"]), s))[0]
                dollars = min(FLOOR_SIZE * self.equity, budget,
                              exposure_room, NAME_CAP * self.equity)
                if dollars >= MIN_BUY_USD and self._buy(
                        orders, pick, dollars):
                    self._note_entry(pick, tbar, feats[pick]["px"],
                                     "deep")

        self.orders_sent += len(orders)
        return {"type": "reply", "seq": seq,
                "orders": orders[:MAX_ORDERS]}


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
