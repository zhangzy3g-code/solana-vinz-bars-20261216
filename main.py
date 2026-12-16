"""Solana hourly bars momentum bot.

Every 12 bars it ranks the universe by blended 6/12/24h momentum penalised
by realised volatility, keeps the top names that also sit above their 24h
EMA trend line, and holds each at a quarter of equity. Positions that fall
3% below entry cost are cut between rebalances. Long only, no leverage;
the harness caps each name at 25% weight.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 12
TOP_N = 3
WEIGHT = 0.25
STOP_LOSS = 0.03
VOL_PENALTY = 2.0
MIN_SCORE = 0.002
MAX_SLIPPAGE_BPS = 300

history = {}
ema = {}
entry_cost = {}


def record(state, batch):
    for bar in batch["bars"]:
        sym = bar["symbol"]
        info = state.symbols[sym]
        price = int(bar["c"]) / 10 ** info["price_scale"]
        closes = history.setdefault(sym, [])
        closes.append(price)
        if len(closes) > 96:
            del closes[:-96]
        prev = ema.get(sym)
        alpha = 2.0 / 25.0
        ema[sym] = price if prev is None else prev + alpha * (price - prev)


def score(sym):
    closes = history.get(sym, [])
    if len(closes) < 25:
        return None
    last = closes[-1]
    mom = 0.0
    for lookback, weight in ((6, 0.5), (12, 0.3), (24, 0.2)):
        mom += weight * (last / closes[-1 - lookback] - 1.0)
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 24, len(closes))]
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
    return mom - VOL_PENALTY * vol


def desired(state):
    ranked = []
    for sym in state.symbols:
        s = score(sym)
        if s is None or s <= MIN_SCORE:
            continue
        closes = history[sym]
        if closes[-1] < ema[sym]:
            continue
        ranked.append((s, sym))
    ranked.sort(reverse=True)
    return [sym for _, sym in ranked[:TOP_N]]


def on_batch(state, batch):
    record(state, batch)
    if state.warming_up:
        return []
    orders = []
    held = dict(state.positions)
    for sym, holding in list(held.items()):
        value = state.value(sym, holding.qty)
        if holding.cost > 0 and value < holding.cost * (1.0 - STOP_LOSS):
            orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            del held[sym]
    if state.seq % REBALANCE_EVERY != 0:
        return orders
    want = desired(state)
    for sym, holding in held.items():
        if sym not in want:
            orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    target = int(state.equity * WEIGHT)
    for sym in want:
        holding = held.get(sym)
        current = state.value(sym, holding.qty) if holding else 0
        cash_room = max(0, state.cash - sum(o.get("notional_quote_units", 0) for o in orders))
        spend = min(target - current, state.weight_room(sym), cash_room)
        if spend >= 1_000_000:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": spend,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


makefun_bars.run(on_batch)
