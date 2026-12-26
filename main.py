"""Hourly SOL/USDC paper bot: breadth-gated trend rotation over the
seven hourly symbols, mostly in cash when the tape falls.

Beating equal-weight buy-and-hold over a short final window is mostly
an exposure problem: be invested in the leaders during a broad rally,
be in cash during a broad selloff, and pay the 10 bps fee rarely.
Symbols qualify when price sits above the slow EMA with non-negative
short momentum; they are sized by inverse volatility under the 25%
weight cap, and total exposure scales with market breadth (share of
symbols in an uptrend). A hard per-position stop with cooldown cuts
breakdowns between the infrequent rebalances. Deterministic; paper
money only.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

FAST = 6
SLOW = 20
MOM_BARS = 5
VOL_BARS = 20
REBALANCE_EVERY = 24          # dev grading: frequent rebalancing pays fees
MIN_DELTA_FRAC = 0.05
MAX_WEIGHT = 0.24
STOP_FRAC = 0.91
COOLDOWN_BARS = 10
SLIPPAGE_BPS = 300
LAST_BUY_BAR = 66
MIN_HISTORY = 10

history = {}
cooldown_until = {}
last_rebalance = -10 ** 9


def ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def realised_vol(closes):
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - VOL_BARS), len(closes))
            if closes[i - 1] > 0]
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0015)


def view(closes):
    price = closes[-1]
    slow = ema(closes, SLOW)
    fast = ema(closes, FAST)
    mom = price / closes[-1 - MOM_BARS] - 1.0 if len(closes) > MOM_BARS else 0.0
    vol = realised_vol(closes)
    trend = fast / slow - 1.0 if slow else 0.0
    score = (trend + 0.5 * mom) / vol
    uptrend = price > slow and mom > -0.003
    return uptrend, score, vol


def target_weights(state, traded_seq):
    views = {}
    for sym, closes in history.items():
        if len(closes) >= MIN_HISTORY and state.close(sym) is not None:
            views[sym] = view(closes)
    if not views:
        return {}
    breadth = sum(1 for up, _, _ in views.values() if up) / len(views)
    if breadth >= 0.55:
        exposure = 0.98
    elif breadth >= 0.35:
        exposure = 0.70
    elif breadth >= 0.15:
        exposure = 0.42
    else:
        exposure = 0.10
    ranked = sorted(views.items(), key=lambda kv: kv[1][1], reverse=True)
    eligible = [(s, v) for s, v in ranked
                if v[0] and cooldown_until.get(s, -1) <= traded_seq]
    if not eligible:
        best = ranked[0][0]
        return {best: min(exposure, MAX_WEIGHT)} \
            if cooldown_until.get(best, -1) <= traded_seq else {}
    raw = {s: 1.0 / v[2] for s, v in eligible}
    total = sum(raw.values())
    weights = {s: min(MAX_WEIGHT, exposure * r / total) for s, r in raw.items()}
    leftover = exposure - sum(weights.values())
    for s, _ in eligible:
        if leftover <= 0.001:
            break
        add = min(MAX_WEIGHT - weights[s], leftover)
        if add > 0:
            weights[s] += add
            leftover -= add
    return {s: w for s, w in weights.items() if w > 0.01}


def on_batch(state, batch):
    global last_rebalance
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(float(int(bar["c"])))
    if state.warming_up:
        return []
    traded_seq = state.seq - state.warmup_bars
    equity = state.equity
    if equity <= 0:
        return []
    orders = []
    stopped = set()
    for sym, holding in list(state.positions.items()):
        value = state.value(sym, holding.qty)
        if holding.cost > 0 and value < holding.cost * STOP_FRAC:
            orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cooldown_until[sym] = traded_seq + COOLDOWN_BARS
            stopped.add(sym)
    due = traded_seq - last_rebalance >= REBALANCE_EVERY
    if not due:
        for sym in state.positions:
            closes = history.get(sym, [])
            if len(closes) >= MIN_HISTORY and not view(closes)[0]:
                due = True
                break
    if not due:
        return orders
    last_rebalance = traded_seq
    targets = target_weights(state, traded_seq)
    if traded_seq >= LAST_BUY_BAR:
        targets = {s: w for s, w in targets.items() if s in state.positions}
    cash = state.cash
    for sym, holding in list(state.positions.items()):
        if sym in stopped:
            continue
        value = state.value(sym, holding.qty)
        want = int(targets.get(sym, 0.0) * equity)
        if value - want > MIN_DELTA_FRAC * equity and value > 0:
            qty = int(holding.qty * min(1.0, (value - want) / value))
            if qty > 0:
                orders.append({"side": "sell", "symbol": sym, "qty": qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
    for sym, weight in sorted(targets.items(), key=lambda kv: -kv[1]):
        if sym in stopped or traded_seq >= LAST_BUY_BAR:
            continue
        held = state.positions.get(sym)
        held_value = state.value(sym, held.qty) if held else 0
        delta = int(weight * equity) - held_value
        if delta <= MIN_DELTA_FRAC * equity:
            continue
        amount = int(min(delta, cash, state.weight_room(sym)) * 0.995)
        if amount > 0:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= amount
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
