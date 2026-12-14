"""Double-bottom higher-low bot for pumpfun-replay/v2.

Deterministic: decisions come only from replay batch data (event
timestamps, reserves, fills). No wall clock, no RNG, no network.
Paper money only; no real funds move.

Idea: the first dip of a pump.fun coin is usually just the start of the
exit, so this bot deliberately skips it. It waits for a coin with proven
traction (real reserve, broad buyer crowd, real age, creator never sold,
reserve not draining from its peak) that already capitulated at least
20% from a local peak, bounced at least 12% off that trough, and is now
pulling back to a *higher* low -- still at least 5% above the first
trough, at least 5% below the bounce high, and still well under the old
peak -- while buy flow is back in the majority. A second low holding
above the first is demand proving itself twice; that, not the falling
knife, is the entry.

Exits are mechanical: -10% stop (the higher low failed), +22%
take-profit, a trailing stop armed at +18%, and time stops so one of
the five slots is never parked in a dead coin. From 1.5 hours in,
minimum-size filler round trips on liquid coins in a 5-30% mini-dip
with strong buy flow top the distinct-coin count past the 20-coin
guardrail if selective entries alone are behind pace, and everything
is flattened before the 6h window ends.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- what counts as proven traction -----------------------------------------
MIN_REAL_SOL = 5.0          # proven traction, cap allows a real ticket
MAX_REAL_SOL = 70.0         # near graduation the curve upside is mostly gone
MIN_AGE_SEC = 480           # survived at least 8 minutes
MAX_AGE_SEC = 7_200
MIN_TRADES = 12
MIN_BUYERS = 8             # a crowd, not a cabal
MAX_PRICE_MULTIPLE = 6.0    # vs first seen price: no chasing a vertical
RESERVE_KEEP = 0.80         # reserve still >=80% of its peak, else draining

# --- flow confirmation --------------------------------------------------------
FLOW_WINDOW_SEC = 120
MIN_BUY_SHARE = 0.55        # buyers back in the majority at the higher low

# --- sizing -------------------------------------------------------------------
MIN_TICKET = SOL // 50      # 0.02 SOL, safely over the 0.01 round-trip bar
MAX_TICKET = int(0.09 * SOL)
SLIPPAGE_BPS = 900

# --- exits ----------------------------------------------------------------------
TAKE_PROFIT = 0.22
TRAIL_ARM = 0.18
TRAIL_GIVEBACK = 0.12
STOP_LOSS = -0.10           # higher low failed: leave, never average
TIME_STOP_SEC = 1_500       # 25 min without +5% means no second leg
TIME_STOP_MIN_GAIN = 0.05
HARD_TIME_STOP_SEC = 3_600
SELL_RETRY_COOLDOWN_SEC = 180

# --- window / guardrail -----------------------------------------------------------
WINDOW_SEC = 6 * 3600
STOP_ENTRY_BEFORE_END = 1_500
FLATTEN_BEFORE_END = 600
GUARDRAIL_COINS = 20
FILLER_START_ELAPSED = 5_400   # 1.5h in: top up if behind pace
FILLER_TICKET = int(0.012 * SOL)
FILLER_TP = 0.06
FILLER_SL = -0.08
FILLER_TIME_STOP = 600


class Coin:
    __slots__ = ("created_ts", "first_ts", "first_price", "trades", "buyers",
                 "flow", "samples", "last_sample_ts", "creator",
                 "creator_sold", "peak_reserve")

    def __init__(self, ts):
        self.created_ts = None
        self.first_ts = ts
        self.first_price = None
        self.trades = 0
        self.buyers = set()
        self.flow = deque()      # (ts, signed_sol, is_buy)
        self.samples = deque()   # (ts, price, real_reserve_lamports)
        self.last_sample_ts = -10 ** 9
        self.creator = None
        self.creator_sold = False
        self.peak_reserve = 0


coins = {}
positions_meta = {}   # mint -> dict(entry_ts, peak, filler, last_sell_ts)
bought_filled = set()  # mints with a filled buy >= 0.01 SOL
attempted = set()      # one selective shot per coin
start_ts = None
now_ts = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def observe(state, batch):
    """Fold this batch's events/fills into per-coin statistics."""
    global start_ts, now_ts
    for f in batch["fills"]:
        if f["side"] == "buy" and f["status"] == "filled" \
                and int(f["quote_lamports"]) >= SOL // 100:
            bought_filled.add(f["mint"])
    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        ts = int(e.get("timestamp") or 0)
        if ts > 0:
            if start_ts is None:
                start_ts = ts
            now_ts = ts if now_ts is None else max(now_ts, ts)
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(ts)
        if e["event"] == "CreateEvent":
            coin.created_ts = ts
            coin.creator = e.get("creator")
        elif e["event"] == "TradeEvent":
            coin.trades += 1
            sol = int(e.get("sol_amount") or 0) / SOL
            is_buy = bool(e.get("is_buy"))
            coin.flow.append((ts, sol if is_buy else -sol, is_buy))
            if is_buy:
                if len(coin.buyers) < 256:
                    coin.buyers.add(e.get("user"))
            elif coin.creator and e.get("user") == coin.creator:
                coin.creator_sold = True
            while coin.flow and coin.flow[0][0] < ts - 400:
                coin.flow.popleft()
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    if now_ts is not None:
        for mint in touched:
            coin = coins[mint]
            curve = state.curves.get(mint)
            p = price_of(curve)
            if p is None:
                continue
            if coin.first_price is None:
                coin.first_price = p
            if curve.real_quote_reserves > coin.peak_reserve:
                coin.peak_reserve = curve.real_quote_reserves
            if now_ts - coin.last_sample_ts >= 8:
                coin.samples.append((now_ts, p, curve.real_quote_reserves))
                coin.last_sample_ts = now_ts
                while coin.samples and coin.samples[0][0] < now_ts - 1_000:
                    coin.samples.popleft()
    return touched


def recent_flow(coin):
    buy = sell = 0.0
    buys = 0
    for ts, signed, is_buy in coin.flow:
        if ts < now_ts - FLOW_WINDOW_SEC:
            continue
        if is_buy:
            buy += signed
            buys += 1
        else:
            sell -= signed
    return buy, sell, buys


def elapsed_in_window():
    if start_ts is None or now_ts is None:
        return 0
    return (now_ts - start_ts) % WINDOW_SEC


def exit_orders(state, orders, budget):
    """Mechanical exits for every held position not already selling."""
    pending_sell = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "sell"}
    flatten = elapsed_in_window() >= WINDOW_SEC - FLATTEN_BEFORE_END
    for mint in sorted(state.positions):
        if len(orders) >= budget or mint in pending_sell:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        price = price_of(curve)
        meta = positions_meta.setdefault(
            mint, {"entry_ts": now_ts or 0, "peak": 1.0, "filler": False})
        ratio = None
        if price is not None and holding.token_amount > 0 \
                and holding.cost_lamports > 0:
            entry_price = holding.cost_lamports / holding.token_amount
            ratio = price / entry_price
            meta["peak"] = max(meta["peak"], ratio)
        held = (now_ts or 0) - meta["entry_ts"]
        if curve is not None and curve.complete:
            continue  # harness closes completed curves; selling burns a fee
        if not flatten and (now_ts or 0) - meta.get("last_sell_ts", -10 ** 9) \
                < SELL_RETRY_COOLDOWN_SEC:
            continue
        coin = coins.get(mint)
        sell = flatten or (coin is not None and coin.creator_sold)
        if ratio is not None and not sell:
            if meta["filler"]:
                sell = (ratio - 1 >= FILLER_TP or ratio - 1 <= FILLER_SL
                        or held >= FILLER_TIME_STOP)
            else:
                sell = (
                    ratio - 1 >= TAKE_PROFIT
                    or ratio - 1 <= STOP_LOSS
                    or (meta["peak"] - 1 >= TRAIL_ARM
                        and ratio <= meta["peak"] * (1 - TRAIL_GIVEBACK))
                    or (held >= TIME_STOP_SEC
                        and ratio - 1 < TIME_STOP_MIN_GAIN)
                    or held >= HARD_TIME_STOP_SEC
                )
        if sell:
            meta["last_sell_ts"] = now_ts or 0
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": 1500})
    for mint in list(positions_meta):
        if mint not in state.positions and mint not in pending_sell:
            del positions_meta[mint]


def entry_candidate(state, mint, filler_mode):
    """Return (score, ticket_lamports, is_filler) or None."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete or coin.creator_sold:
        return None
    if mint in attempted or mint in state.positions:
        return None
    real_sol = curve.real_quote_reserves / SOL
    price = price_of(curve)
    if price is None:
        return None
    cap = state.max_buy_lamports(mint)
    buy, sell, buys = recent_flow(coin)
    net = buy - sell
    total = buy + sell
    share = buy / total if total > 0 else 0.0

    if filler_mode:
        # Guardrail tick only: liquid, buyers in the majority, tiny size.
        if real_sol < 2.0 or cap < SOL // 100:
            return None
        if buys < 3 or share < 0.60 or net <= 0:
            return None
        highs = [pr for ts, pr, _r in coin.samples if now_ts - ts <= 600]
        if not highs or not (0.70 <= price / max(highs) <= 0.95):
            return None  # filler only on a 5-30% mini-dip, never at highs
        return (share + min(net, 1.0), min(cap, FILLER_TICKET), True)

    if not (MIN_REAL_SOL <= real_sol <= MAX_REAL_SOL):
        return None
    born = coin.created_ts if coin.created_ts is not None else coin.first_ts
    age = (now_ts or 0) - born
    if not (MIN_AGE_SEC <= age <= MAX_AGE_SEC):
        return None
    if coin.trades < MIN_TRADES or len(coin.buyers) < MIN_BUYERS:
        return None
    if coin.peak_reserve <= 0 \
            or curve.real_quote_reserves < coin.peak_reserve * RESERVE_KEEP:
        return None  # the money itself is leaving
    if coin.first_price and price / coin.first_price > MAX_PRICE_MULTIPLE:
        return None
    # Double-bottom (W) higher-low path: the coin already capitulated
    # once, bounced, and is now pulling back to a *higher* low with
    # buyers back in the majority. That second low holding is the signal;
    # the first dip (what dip-buyers take) is deliberately skipped.
    samples = [(ts, pr) for ts, pr, _r in coin.samples
               if now_ts - ts <= 1_000]
    if len(samples) < 12:
        return None
    peak_i = max(range(len(samples)), key=lambda i: samples[i][1])
    if peak_i >= len(samples) - 6:
        return None
    peak = samples[peak_i][1]
    after = samples[peak_i + 1:]
    trough1 = min(pr for _ts, pr in after)
    if trough1 <= 0 or trough1 > peak * 0.80:
        return None  # no real capitulation leg (>=20% drop)
    t1_i = next(i for i, (_ts, pr) in enumerate(after) if pr == trough1)
    bounce = after[t1_i:]
    if len(bounce) < 4:
        return None
    bounce_high = max(pr for _ts, pr in bounce)
    if bounce_high < trough1 * 1.12:
        return None  # bounce too weak to prove demand returned
    if not (trough1 * 1.05 <= price <= bounce_high * 0.95):
        return None  # need a pullback that holds a higher low
    if price > peak * 0.92:
        return None  # already recovered; upside spent
    if share < MIN_BUY_SHARE or net <= 0:
        return None
    above = price / bounce_high
    if cap < MIN_TICKET:
        return None
    # Deeper pullbacks that still hold the higher low, stronger flow and
    # a broader crowd rank first; size follows the same score.
    closeness = 1.0 - min(abs(above - 0.90), 0.2) / 0.2
    score = (1.2 * closeness + 0.8 * (share - 0.5)
             + 0.15 * min(net, 3.0) + 0.01 * min(len(coin.buyers), 40))
    ticket = int(MAX_TICKET * min(1.0, 0.35 + 0.45 * score))
    return (score, max(MIN_TICKET, min(cap, ticket)), False)


def on_batch(state, batch):
    touched = observe(state, batch)
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = []
    exit_orders(state, orders, budget)

    elapsed = elapsed_in_window()
    if elapsed >= WINDOW_SEC - STOP_ENTRY_BEFORE_END:
        return orders
    slots = caps["max_open_positions"] - state.committed_position_count()
    if slots <= 0:
        return orders
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    pending_buy = {p.order["mint"] for p in state.pending.values()
                   if p.order["side"] == "buy"}
    distinct = len(bought_filled | pending_buy | set(state.positions))
    # Pace: by elapsed fraction we want to be ahead of the guardrail line.
    filler_mode = (elapsed >= FILLER_START_ELAPSED
                   and distinct < GUARDRAIL_COINS + 6
                   and distinct < 6 + 26 * elapsed / WINDOW_SEC)

    candidates = []
    for mint in touched:
        if mint in pending_buy:
            continue
        cand = entry_candidate(state, mint, False)
        if cand is not None:
            candidates.append((cand[0], mint, cand[1], False))
    if filler_mode and len(candidates) < slots:
        for mint in touched:
            if mint in pending_buy:
                continue
            cand = entry_candidate(state, mint, True)
            if cand is not None:
                candidates.append((cand[0] - 10.0, mint, cand[1], True))
    candidates.sort(reverse=True)

    for _score, mint, ticket, is_filler in candidates:
        if slots <= 0 or len(orders) >= budget:
            break
        if free < ticket + tx:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": ticket,
                       "max_slippage_bps": SLIPPAGE_BPS})
        attempted.add(mint)
        positions_meta[mint] = {"entry_ts": now_ts or 0, "peak": 1.0,
                                "filler": is_filler}
        free -= ticket + tx
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
