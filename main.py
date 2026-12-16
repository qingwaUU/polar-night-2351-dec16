#!/usr/bin/env python3
"""Polar Night Reserve Tranches.

Cash-heavy staged dip-buy / mean-reversion bot for the
agent-fun/bars-replay/v1 protocol (NDJSON on stdin/stdout).

Idea: seat a modest core (37% of equity) across all seven names, keep
most of the account in cash reserve, and spend that reserve in staged
tranches only when a name is 4% / 8% / 12% below its trailing-24h high
close -- with a trend-insurance veto on falling knives.  A time-based
deployment rule stops a straight-up window from being missed, exits
harvest mean-reversion stretch and lock in trailing gains, and an
equity drawdown brake keeps the account far inside the 25% guardrail.

Deterministic: no randomness, no wall clock, no network, stdlib only.
"""

import json
import sys

# --- Tunable parameters (fractions of equity unless noted) -----------------
CORE_WEIGHTS = {  # first-tradable-bar core seat, 37% invested in total
    "SOL": 0.07,
    "WETH": 0.07,
    "JITOSOL": 0.07,
    "RAY": 0.04,
    "WIF": 0.04,
    "POPCAT": 0.04,
    "FARTCOIN": 0.04,
}
CORE_CRASH_MEDIAN_RET24 = -0.08   # halve the core if the open is crashing
TRANCHES = [                      # (drawdown-from-24h-high, buy fraction)
    (-0.04, 0.06),
    (-0.08, 0.06),
    (-0.12, 0.05),
]
BUY_COOLDOWN_BARS = 6
PER_NAME_CAP = 0.18               # max weight per name after a buy
TOTAL_INVESTED_CAP = 0.85
CASH_RESERVE = 0.10               # keep >=10% cash (deepest tranche exempt)
KNIFE_SMA36_MULT = 0.90           # trend insurance: price < SMA36*0.90 ...
KNIFE_RET6 = -0.05                # ... and ret6 < -5% => skip tranche
TIME_DEPLOY = [(24, 0.55), (48, 0.70)]  # (trading bar, invested target)
TIME_DEPLOY_STEP = 0.05
TIME_DEPLOY_NAMES = 2  # tuned 3->2: concentrated steps, less cash drag churn
TP1, TP2 = 0.06, 0.11            # take-profit vs avg cost (sell 50% each)
STRETCH_MULT = 1.06               # close >= SMA24*1.06 => sell 50%
TRAIL_ARM, TRAIL_DROP = 0.03, 0.04  # peak +3% then -4% from peak => sell all
# (tuned from +4%/-5% on the dev windows: lower max DD, more locked gains)
STOP1, STOP2 = -0.09, -0.13       # sell 50%, then all
BRAKE1_DD, BRAKE1_BLOCK = 0.08, 12  # equity DD: sell 50% of all, block buys
BRAKE2_DD, BRAKE2_BLOCK = 0.12, 18  # equity DD: sell everything, block buys
MIN_ORDER_USD = 40.0
MAX_ORDERS_PER_REPLY = 10
MAX_SLIPPAGE_BPS = 80
NO_BUY_AFTER_BAR = 66
GUARANTEE_BAR = 54                # trade-count guarantee checkpoint
GUARANTEE_MIN_TRADES = 10


def _median(values):
    if not values:
        return 0.0
    vals = sorted(values)
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return 0.5 * (vals[mid - 1] + vals[mid])


class Bot:
    """One bot instance per hello message."""

    def __init__(self, hello):
        self.symbols = []            # deterministic (sorted) symbol list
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
        self.pos_qty = {s: 0 for s in self.symbols}       # raw qty units
        self.pos_cost = {s: 0 for s in self.symbols}      # quote units
        self.cash = 0.0
        self.equity = 0.0
        self.peak_equity = 0.0
        self.peak_price = {s: None for s in self.symbols}
        self.tranche_level = {s: 0 for s in self.symbols}
        self.last_buy_bar = {s: -10 ** 9 for s in self.symbols}
        self.last_sell_bar = {s: -10 ** 9 for s in self.symbols}
        self.tp_done = {s: 0 for s in self.symbols}       # 0, 1, 2 stages
        self.stop1_done = {s: False for s in self.symbols}
        self.stretch_armed = {s: True for s in self.symbols}
        self.core_done = False
        self.filled_trades = 0
        self.brake_block_until = -1   # trading bar index, inclusive block
        self.brake_armed = True
        self.guarantee_trim_done = False
        self.guarantee_buyback_done = False
        self.order_counter = 0

    # -- indicator helpers --------------------------------------------------
    def _price(self, sym):
        hist = self.closes[sym]
        return hist[-1] if hist else 0.0

    def _ret(self, sym, n):
        hist = self.closes[sym]
        if len(hist) < 2:
            return 0.0
        k = min(n, len(hist) - 1)
        base = hist[-1 - k]
        if base <= 0:
            return 0.0
        return hist[-1] / base - 1.0

    def _sma(self, sym, n):
        hist = self.closes[sym]
        if not hist:
            return 0.0
        window = hist[-n:]
        return sum(window) / len(window)

    def _drawdown24(self, sym):
        hist = self.closes[sym]
        if not hist:
            return 0.0
        high = max(hist[-24:])
        if high <= 0:
            return 0.0
        return hist[-1] / high - 1.0

    def _pos_value(self, sym):
        qty = self.pos_qty[sym] / (10 ** self.qty_scale[sym])
        return qty * self._price(sym)

    def _avg_cost(self, sym):
        qty = self.pos_qty[sym] / (10 ** self.qty_scale[sym])
        if qty <= 0:
            return 0.0
        return (self.pos_cost[sym] / (10 ** self.quote_scale)) / qty

    # -- main entry ---------------------------------------------------------
    def on_batch(self, batch):
        seq = int(batch.get("seq", 0))

        # Ingest bars (sorted for determinism).
        for bar in sorted(batch.get("bars", []), key=lambda b: b["symbol"]):
            sym = bar["symbol"]
            if sym not in self.closes:
                continue
            scale = 10 ** self.price_scale[sym]
            self.closes[sym].append(int(bar["c"]) / scale)

        # Ingest fills.
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
            elif fill.get("reason") == "warmup":
                # Everything up to fill_bar was history: shift the offset
                # and allow the core seat to be attempted again.
                self.warmup_bars = max(self.warmup_bars,
                                       int(fill.get("fill_bar", seq)) + 1)
                self.core_done = False
                self.last_buy_bar = {s: -10 ** 9 for s in self.symbols}
                self.tranche_level = {s: 0 for s in self.symbols}

        # Ingest account.
        account = batch.get("account", {})
        self.cash = int(account.get("cash_quote_units", 0)) / (10 ** self.quote_scale)
        self.equity = int(account.get("equity_quote_units", 0)) / (10 ** self.quote_scale)
        seen = set()
        for pos in account.get("positions", []):
            sym = pos["symbol"]
            if sym not in self.pos_qty:
                continue
            seen.add(sym)
            self.pos_qty[sym] = int(pos.get("qty", 0))
            self.pos_cost[sym] = int(pos.get("cost_quote_units", 0))
        for sym in self.symbols:
            if sym not in seen:
                self.pos_qty[sym] = 0
                self.pos_cost[sym] = 0
            if self.pos_qty[sym] > 0:
                price = self._price(sym)
                if self.peak_price[sym] is None or price > self.peak_price[sym]:
                    self.peak_price[sym] = price
            else:
                self.peak_price[sym] = None
                self.tp_done[sym] = 0
                self.stop1_done[sym] = False
                self.stretch_armed[sym] = True

        tbar = seq - self.warmup_bars
        orders = []
        if tbar < 0 or self.equity <= 0:
            return {"type": "reply", "seq": seq, "orders": orders}

        if self.equity > self.peak_equity:
            self.peak_equity = self.equity
        equity_dd = 0.0
        if self.peak_equity > 0:
            equity_dd = 1.0 - self.equity / self.peak_equity
        if equity_dd < 0.04:
            self.brake_armed = True

        planned_buy = {s: 0.0 for s in self.symbols}
        planned_sell_value = {s: 0.0 for s in self.symbols}
        sold_this_bar = set()

        def invested():
            return sum(self._pos_value(s) - planned_sell_value[s]
                       + planned_buy[s] for s in self.symbols)

        def add_sell(sym, fraction):
            if len(orders) >= MAX_ORDERS_PER_REPLY or sym in sold_this_bar:
                return False
            raw_qty = self.pos_qty[sym]
            if raw_qty <= 0:
                return False
            sell_qty = int(raw_qty * fraction)
            if fraction >= 1.0:
                sell_qty = raw_qty
            if sell_qty <= 0:
                return False
            value = (sell_qty / (10 ** self.qty_scale[sym])) * self._price(sym)
            if value < MIN_ORDER_USD and fraction < 1.0:
                return False
            if value < 1.0:
                return False
            self.order_counter += 1
            orders.append({
                "side": "sell",
                "client_id": "b%d-%s-sell-%d" % (seq, sym, self.order_counter),
                "symbol": sym,
                "qty": str(sell_qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            planned_sell_value[sym] += value
            sold_this_bar.add(sym)
            self.last_sell_bar[sym] = tbar
            return True

        def add_buy(sym, fraction, allow_reserve_breach=False,
                    ignore_cooldown=False):
            if len(orders) >= MAX_ORDERS_PER_REPLY:
                return False
            if tbar > NO_BUY_AFTER_BAR:
                return False
            if not ignore_cooldown and tbar - self.last_buy_bar[sym] < BUY_COOLDOWN_BARS:
                return False
            amount = fraction * self.equity
            # Per-name cap.
            room_name = PER_NAME_CAP * self.equity - (
                self._pos_value(sym) - planned_sell_value[sym] + planned_buy[sym])
            amount = min(amount, room_name)
            # Total invested cap.
            amount = min(amount, TOTAL_INVESTED_CAP * self.equity - invested())
            # Cash: never spend more than 98% of cash in one reply, and
            # normally keep the cash reserve intact.
            cash_room = 0.98 * self.cash - sum(planned_buy.values())
            if not allow_reserve_breach:
                cash_room = min(cash_room,
                                self.cash - CASH_RESERVE * self.equity
                                - sum(planned_buy.values()))
            amount = min(amount, cash_room)
            if amount < MIN_ORDER_USD:
                return False
            notional_units = int(amount * (10 ** self.quote_scale))
            if notional_units <= 0:
                return False
            self.order_counter += 1
            orders.append({
                "side": "buy",
                "client_id": "b%d-%s-buy-%d" % (seq, sym, self.order_counter),
                "symbol": sym,
                "notional_quote_units": str(notional_units),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            planned_buy[sym] += amount
            self.last_buy_bar[sym] = tbar
            return True

        # --- Drawdown brake (highest priority) -----------------------------
        brake_fired = False
        if self.brake_armed and equity_dd >= BRAKE2_DD:
            for sym in self.symbols:
                add_sell(sym, 1.0)
            self.brake_block_until = tbar + BRAKE2_BLOCK
            self.brake_armed = False
            brake_fired = True
        elif self.brake_armed and equity_dd >= BRAKE1_DD:
            for sym in self.symbols:
                add_sell(sym, 0.5)
            self.brake_block_until = tbar + BRAKE1_BLOCK
            self.brake_armed = False
            brake_fired = True
        buys_blocked = brake_fired or tbar <= self.brake_block_until

        # --- Exits ----------------------------------------------------------
        if not brake_fired and tbar <= 70:
            for sym in self.symbols:
                if self.pos_qty[sym] <= 0:
                    continue
                price = self._price(sym)
                avg = self._avg_cost(sym)
                if price <= 0 or avg <= 0:
                    continue
                pnl = price / avg - 1.0
                peak = self.peak_price[sym] or price
                partial_ok = tbar - self.last_sell_bar[sym] >= BUY_COOLDOWN_BARS
                # Re-arm stretch once price is back near the mean.
                if price < self._sma(sym, 24) * 1.02:
                    self.stretch_armed[sym] = True
                if pnl <= STOP2:
                    if add_sell(sym, 1.0):
                        self.tranche_level[sym] = 0
                elif (peak / avg - 1.0 >= TRAIL_ARM
                        and price <= peak * (1.0 - TRAIL_DROP)):
                    if add_sell(sym, 1.0):
                        self.tranche_level[sym] = 0
                elif pnl <= STOP1 and not self.stop1_done[sym] and partial_ok:
                    if add_sell(sym, 0.5):
                        self.stop1_done[sym] = True
                elif pnl >= TP2 and self.tp_done[sym] < 2 and partial_ok:
                    if add_sell(sym, 0.5):
                        self.tp_done[sym] = 2
                elif pnl >= TP1 and self.tp_done[sym] < 1 and partial_ok:
                    if add_sell(sym, 0.5):
                        self.tp_done[sym] = 1
                elif (self.stretch_armed[sym] and partial_ok
                        and price >= self._sma(sym, 24) * STRETCH_MULT):
                    if add_sell(sym, 0.5):
                        self.stretch_armed[sym] = False

        # --- Trade-count guarantee -----------------------------------------
        guarantee_trimmed = False
        if (tbar >= GUARANTEE_BAR and not self.guarantee_trim_done
                and self.filled_trades < GUARANTEE_MIN_TRADES):
            largest = sorted(self.symbols,
                             key=lambda s: (-self._pos_value(s), s))
            trimmed = 0
            for sym in largest:
                if trimmed >= 2:
                    break
                if self._pos_value(sym) >= 4 * MIN_ORDER_USD:
                    if add_sell(sym, 0.25):
                        trimmed += 1
            self.guarantee_trim_done = True
            guarantee_trimmed = trimmed > 0
        if (self.guarantee_trim_done and not self.guarantee_buyback_done
                and tbar >= GUARANTEE_BAR + 6 and not buys_blocked
                and self.filled_trades < GUARANTEE_MIN_TRADES):
            for sym in ("SOL", "WETH"):
                if sym in self.symbols:
                    add_buy(sym, 0.03, ignore_cooldown=True)
            self.guarantee_buyback_done = True

        if buys_blocked:
            return {"type": "reply", "seq": seq, "orders": orders}

        # --- Core seat ------------------------------------------------------
        if not self.core_done:
            med_ret24 = _median([self._ret(s, 24) for s in self.symbols])
            factor = 0.5 if med_ret24 < CORE_CRASH_MEDIAN_RET24 else 1.0
            for sym in self.symbols:
                weight = CORE_WEIGHTS.get(sym, 0.04)
                add_buy(sym, weight * factor, ignore_cooldown=True)
            self.core_done = True
            return {"type": "reply", "seq": seq, "orders": orders}

        # --- Dip tranches (deepest drawdown first) --------------------------
        dip_candidates = []
        for sym in self.symbols:
            dd = self._drawdown24(sym)
            if dd > -0.02:
                self.tranche_level[sym] = 0  # recovered: re-arm tranches
            level = 0
            for idx, (threshold, _frac) in enumerate(TRANCHES):
                if dd <= threshold:
                    level = idx + 1
            if level > self.tranche_level[sym]:
                dip_candidates.append((dd, sym, level))
        dip_candidates.sort()
        for _dd, sym, level in dip_candidates:
            _threshold, frac = TRANCHES[level - 1]
            # Trend insurance, overridden only by the deepest tranche.
            if level < len(TRANCHES):
                price = self._price(sym)
                if (price < self._sma(sym, 36) * KNIFE_SMA36_MULT
                        and self._ret(sym, 6) < KNIFE_RET6):
                    continue
            if add_buy(sym, frac, allow_reserve_breach=(level == len(TRANCHES))):
                self.tranche_level[sym] = level

        # --- Time deployment -------------------------------------------------
        deploy_target = None
        for bar_at, target in TIME_DEPLOY:
            if tbar == bar_at:
                deploy_target = target
        if deploy_target is None and 48 < tbar <= 60 and tbar % 6 == 0:
            deploy_target = 0.70
        if (deploy_target is not None and not guarantee_trimmed
                and invested() < deploy_target * self.equity):
            ranked = [s for s in self.symbols
                      if self._price(s) > self._sma(s, 12)]
            ranked.sort(key=lambda s: (-self._ret(s, 12), s))
            for sym in ranked[:TIME_DEPLOY_NAMES]:
                if invested() >= deploy_target * self.equity:
                    break
                add_buy(sym, TIME_DEPLOY_STEP)

        return {"type": "reply", "seq": seq, "orders": orders}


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
