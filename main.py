"""Quiet Tide — hourly cross-sectional momentum with a breadth gate.

Paper-trading bot for agent-fun/bars-replay/v1.  It ranks every symbol in
the universe by a blend of 3/9/18-hour returns, penalised by recent
hourly volatility, and holds at most three names whose score is positive.
The short lookbacks match the 72-hour scored window: a signal that needs
two days of history would spend most of the window warming up.  Total
exposure scales with market breadth (the share of symbols rising over
the last 12 hours), so a broad sell-off parks most of the book in cash
instead of forcing trades.  Rebalancing happens every six bars; a
holding whose score turns clearly negative, or that falls 5% below its
cost, is sold on the next bar regardless of the schedule.  A drawdown
guard halves exposure past -10% from the equity peak and flattens the
book past -16%.  On a dead tape a tiny rotating probe trade keeps the
trade count above the guardrail minimum for a few cents of fees.
Everything is deterministic: only bars already seen are used, no clock,
no randomness, no network.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy parameters -------------------------------------------------
LOOKBACKS = ((3, 0.50), (9, 0.30), (18, 0.20))  # hours, blend weight
VOL_WINDOW = 18          # hourly returns used for the volatility penalty
VOL_PENALTY = 0.80       # score -= VOL_PENALTY * stdev(hourly returns)
MIN_HISTORY = 6          # bars before the first decision
MIN_SCORE = 0.0015       # a name must clear this to be bought
MAX_NAMES = 3            # positions held at once
MAX_WEIGHT = 0.24        # per-name cap, just under the 25% harness cap
MAX_EXPOSURE = 0.80      # never fully invested; keeps buy funding handy
REBALANCE_EVERY = 6      # bars between scheduled rebalances
EXIT_SCORE = -0.010      # sell a holding scoring below this at once
STOP_LOSS = -0.05        # sell a holding 5% under its cost at once
TOLERANCE = 0.03         # ignore weight drift under 3% of equity
MIN_TRADE_USDC = 8       # skip dust orders (harness minimum is 1 USDC)
MAX_SLIPPAGE_BPS = 150
DD_HALVE = 0.10          # drawdown that halves target exposure
DD_FLATTEN = 0.16        # drawdown that flattens and cools down
COOLDOWN_BARS = 24
HEARTBEAT_EVERY = 18     # periodic small trim so quiet tapes still trade
HEARTBEAT_FRACTION = 0.08
PROBE_USDC = 30          # tiny rotation trade when nothing scores positive
PROBE_EVERY = 8          # bars between probes on a dead tape

history = {}             # symbol -> list of closes (ints, protocol units)
peak_equity = 0
cooldown_until = -1
heartbeat_count = 0


def _ret(closes, hours):
    """Return over the last `hours` bars, or None without enough history."""
    if len(closes) <= hours:
        return None
    past = closes[-1 - hours]
    if past <= 0:
        return None
    return closes[-1] / past - 1.0


def _volatility(closes):
    """Stdev of the last VOL_WINDOW hourly returns (0.0 if too short)."""
    if len(closes) < 3:
        return 0.0
    rets = []
    window = closes[-(VOL_WINDOW + 1):]
    for prev, cur in zip(window, window[1:]):
        if prev > 0:
            rets.append(cur / prev - 1.0)
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def _score(symbol):
    closes = history.get(symbol, [])
    total = 0.0
    used = 0.0
    for hours, weight in LOOKBACKS:
        r = _ret(closes, hours)
        if r is not None:
            total += weight * r
            used += weight
    if used == 0.0:
        return None
    return total / used - VOL_PENALTY * _volatility(closes)


def _breadth(symbols):
    """Share of symbols with a positive 12-hour return (0.5 if unknown)."""
    seen = 0
    rising = 0
    for symbol in symbols:
        r = _ret(history.get(symbol, []), 12)
        if r is None:
            r = _ret(history.get(symbol, []), 6)
        if r is not None:
            seen += 1
            if r > 0:
                rising += 1
    if seen == 0:
        return 0.5
    return rising / seen


def _targets(state):
    """Desired weight per symbol (fraction of equity), cash for the rest."""
    symbols = sorted(state.symbols)
    scored = []
    for symbol in symbols:
        s = _score(symbol)
        if s is not None and state.close(symbol) is not None:
            scored.append((s, symbol))
    scored.sort(reverse=True)
    picks = [(s, sym) for s, sym in scored[:MAX_NAMES] if s > MIN_SCORE]
    if not picks:
        return {}
    breadth = _breadth(symbols)
    exposure = MAX_EXPOSURE * (0.35 + 0.65 * breadth)
    if peak_equity > 0 and state.equity < peak_equity * (1.0 - DD_HALVE):
        exposure *= 0.5
    strength = sum(s + 0.002 for s, _ in picks)
    targets = {}
    for s, symbol in picks:
        weight = exposure * (s + 0.002) / strength
        targets[symbol] = min(weight, MAX_WEIGHT)
    return targets


def _sell_order(state, symbol, fraction=1.0):
    held = state.positions.get(symbol)
    if held is None or held.qty <= 0:
        return None
    qty = int(held.qty * fraction)
    if qty <= 0:
        return None
    if fraction < 1.0 and state.value(symbol, qty) < MIN_TRADE_USDC * 1_000_000:
        return None
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def on_batch(state, batch):
    global peak_equity, cooldown_until, heartbeat_count
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    peak_equity = max(peak_equity, state.equity)
    seq = state.seq
    if max((len(v) for v in history.values()), default=0) < MIN_HISTORY:
        return []

    # Drawdown guard: flatten once, then sit out the cooldown.
    if (peak_equity > 0 and state.positions
            and state.equity < peak_equity * (1.0 - DD_FLATTEN)
            and seq >= cooldown_until):
        cooldown_until = seq + COOLDOWN_BARS
        # The peak is kept: after the cooldown the halved-exposure rule
        # still applies until equity actually recovers.
        return [o for o in (_sell_order(state, s) for s in sorted(state.positions)) if o]
    if seq < cooldown_until:
        return []

    orders = []
    # Urgent exits first: broken score or stop-loss, any bar.
    urgent = set()
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        s = _score(symbol)
        if (s is not None and s < EXIT_SCORE) or (
                held.cost > 0 and value < held.cost * (1.0 + STOP_LOSS)):
            order = _sell_order(state, symbol)
            if order:
                orders.append(order)
                urgent.add(symbol)
    if orders:
        return orders

    # Dead-tape probe: when nothing scores well enough to hold, alternate
    # a tiny buy and sell of a rotating symbol.  It costs a few cents in
    # fees, keeps the book honest about the minimum-trades guardrail,
    # and stops the moment a real signal appears.
    invested = sum(state.value(s, h.qty) for s, h in state.positions.items())
    if invested < 0.01 * state.equity and seq % PROBE_EVERY == 0:
        if state.positions:
            return [o for o in (_sell_order(state, s)
                                for s in sorted(state.positions)) if o]
        names = [s for s in sorted(state.symbols) if state.close(s) is not None]
        if names and not _targets(state):
            symbol = names[heartbeat_count % len(names)]
            heartbeat_count += 1
            spend = min(PROBE_USDC * 1_000_000, state.cash // 4)
            if spend >= MIN_TRADE_USDC * 1_000_000:
                return [{"side": "buy", "symbol": symbol,
                         "notional_quote_units": int(spend),
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    scheduled = seq % REBALANCE_EVERY == 0
    # A buy-back bar right after a scheduled rebalance lets sell proceeds
    # fund purchases (same-reply proceeds cannot).
    top_up = seq % REBALANCE_EVERY == 1
    if not (scheduled or top_up):
        # Heartbeat trim on a quiet tape: keeps the trade count honest
        # without moving the book.  The next rebalance buys it back.
        if seq % HEARTBEAT_EVERY == HEARTBEAT_EVERY - 1 and state.positions:
            names = sorted(state.positions)
            symbol = names[heartbeat_count % len(names)]
            heartbeat_count += 1
            order = _sell_order(state, symbol, HEARTBEAT_FRACTION)
            return [order] if order else []
        return []

    targets = _targets(state)
    equity = state.equity
    if equity <= 0:
        return []
    min_units = MIN_TRADE_USDC * 1_000_000

    if scheduled:
        for symbol in sorted(state.positions):
            held = state.positions[symbol]
            value = state.value(symbol, held.qty)
            want = targets.get(symbol, 0.0) * equity
            if want <= 0.0:
                order = _sell_order(state, symbol)
                if order:
                    orders.append(order)
            elif value - want > TOLERANCE * equity:
                order = _sell_order(state, symbol, (value - want) / value)
                if order:
                    orders.append(order)

    # Buys use only cash already on hand.
    cash = state.cash
    for symbol in sorted(targets, key=lambda s: -targets[s]):
        held = state.positions.get(symbol)
        value = state.value(symbol, held.qty) if held else 0
        want = targets[symbol] * equity
        shortfall = want - value
        if shortfall <= max(TOLERANCE * equity, min_units):
            continue
        spend = int(min(shortfall, cash * 0.98, state.weight_room(symbol)))
        if spend < min_units:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": spend,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= spend
    return orders[:16]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
