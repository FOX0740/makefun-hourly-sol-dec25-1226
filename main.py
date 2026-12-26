"""Hourly SOL/USDC paper bot: breadth-gated trend rotation.

Strategy overview
-----------------
This entry trades the seven hourly symbols in the kit universe with
paper money only.  The core idea is exposure control rather than
prediction: over a short final grading window, beating an equal-weight
buy-and-hold baseline is mostly about being invested in the leaders
while the tape rises broadly, sitting mostly in cash while it falls
broadly, and paying the per-trade fee as rarely as possible.

How a symbol qualifies
----------------------
A symbol is in an uptrend when its latest close sits above the slow
exponential moving average and its short momentum is not meaningfully
negative (a small tolerance avoids dropping a name on one soft bar).
Qualified names are ranked by a volatility-normalised score that
blends the fast-versus-slow EMA trend gap with short momentum, then
sized by inverse realised volatility so a calm name carries more
weight than a jumpy one for roughly the same risk contribution.

How total exposure is set
-------------------------
Market breadth -- the share of symbols currently in an uptrend --
scales total exposure in steps.  A broad rally (most names trending
up) justifies near-full investment; a broad selloff leaves the bot
mostly in cash with only a small residual position in the strongest
name, so the drawdown of the baseline is largely sidestepped while
still participating if the tape turns.  No single position may exceed
the kit's weight cap, and the code keeps a small margin under it.

Trading discipline
------------------
Rebalances are infrequent (every 24 bars) and a position is only
adjusted when it is off target by a meaningful fraction of equity,
because dev grading showed that faster rebalancing simply paid the
fee more often and graded worse.  Between rebalances two safety
valves remain active: a hard per-position stop, measured against cost
basis, cuts a breakdown immediately and puts that symbol in cooldown
so it is not bought straight back, and losing the uptrend in a held
name forces an early rebalance.  Late in the window no new names are
opened, so the bot does not pay fees for positions it cannot hold
long enough to matter.  The strategy is fully deterministic: no
randomness, no wall-clock reads, standard library only.
"""

import math
import os
import sys

# The kit's protocol shim lives in vendor/ next to this file; make it
# importable regardless of the working directory the grader uses.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- Strategy parameters (tuned on the dev window; do not drift) ---
FAST = 6                # fast EMA span, in bars
SLOW = 20               # slow EMA span, in bars
MOM_BARS = 5            # lookback for short momentum, in bars
VOL_BARS = 20           # lookback for realised volatility, in bars
REBALANCE_EVERY = 24    # bars between scheduled rebalances; dev
                        # grading showed frequent rebalancing just
                        # pays the fee more often and grades worse
MIN_DELTA_FRAC = 0.05   # only trade when off target by >5% of equity
MAX_WEIGHT = 0.24       # per-position cap, just under the kit's 25%
STOP_FRAC = 0.91        # sell if position value falls below 91% of cost
COOLDOWN_BARS = 10      # bars a stopped-out symbol stays unbuyable
SLIPPAGE_BPS = 300      # max slippage tolerated on every order
LAST_BUY_BAR = 66       # no new positions at or after this traded bar
MIN_HISTORY = 10        # bars of history needed before judging a symbol

# --- Mutable run state, filled in as batches arrive ---
history = {}            # symbol -> list of closes, oldest first
cooldown_until = {}     # symbol -> first traded bar it may be rebought
last_rebalance = -10 ** 9   # traded bar of the last rebalance (long ago)


def ema(values, span):
    """Exponential moving average of ``values`` with the given span.

    Seeded with the first value and updated with the standard
    smoothing factor ``2 / (span + 1)``.  Returns ``None`` for an
    empty series so callers can guard on missing data.
    """
    if not values:
        return None
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def realised_vol(closes):
    """Per-bar realised volatility from recent log returns.

    Uses at most the last ``VOL_BARS`` returns.  With too few returns
    a neutral default is returned, and the result is floored so that
    inverse-volatility sizing never explodes on a flat series.
    """
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - VOL_BARS), len(closes))
            if closes[i - 1] > 0]
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0015)


def view(closes):
    """Summarise one symbol as ``(uptrend, score, volatility)``.

    ``uptrend`` requires price above the slow EMA and short momentum
    no worse than -0.3%.  ``score`` blends the fast/slow EMA trend gap
    with half-weighted momentum, normalised by volatility, so strong
    and steady trends rank above strong but erratic ones.
    """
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
    """Compute target portfolio weights for this rebalance.

    Breadth (share of judged symbols in an uptrend) sets total
    exposure in four steps: near-full in a broad rally, stepping down
    to a small residual in a broad selloff.  Eligible names -- in an
    uptrend and out of cooldown -- share that exposure in inverse
    proportion to volatility, each capped at ``MAX_WEIGHT``; any
    exposure left over by the cap is redistributed in rank order.
    If nothing qualifies, only the single best-ranked name is held at
    the (small) exposure level, unless it is itself in cooldown.
    Weights below 1% are dropped as not worth a fee.
    """
    views = {}
    for sym, closes in history.items():
        if len(closes) >= MIN_HISTORY and state.close(sym) is not None:
            views[sym] = view(closes)
    if not views:
        return {}
    # Breadth is the exposure dial: count how many judged symbols
    # are trending up, as a share of all judged symbols.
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
    """Handle one batch of bars and return a list of orders.

    Order of operations: record closes; stay flat during warmup;
    apply the per-position stop (with cooldown) on every bar; then,
    only when a rebalance is due -- on schedule, or early because a
    held name lost its uptrend -- trim overweight positions and buy
    underweight targets, largest first, within available cash and the
    kit's per-symbol weight room.  Near the end of the window targets
    are restricted to names already held and no buys are placed.
    """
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
    # Hard stop first: cut any position down more than the stop
    # fraction from cost, and cool that symbol down before rebuying.
    for sym, holding in list(state.positions.items()):
        value = state.value(sym, holding.qty)
        if holding.cost > 0 and value < holding.cost * STOP_FRAC:
            orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cooldown_until[sym] = traded_seq + COOLDOWN_BARS
            stopped.add(sym)
    due = traded_seq - last_rebalance >= REBALANCE_EVERY
    if not due:
        # A held name losing its uptrend forces an early rebalance
        # rather than waiting for the next scheduled one.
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
    # Sells before buys so freed cash is available in the same batch;
    # only trim when the excess exceeds the minimum delta.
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
    # Buys, largest target first, sized to the shortfall but never
    # beyond cash on hand or the kit's remaining weight room; the
    # 0.995 factor leaves headroom for fees and price movement.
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
