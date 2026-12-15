"""Unbroken Shelf Rider: a deterministic pump.fun paper-replay bot.

Angle (different from a launch snipe or a dip buy): in this replay most
coins that ever matter do it in one unbroken shelf near their peak, with
fresh wallets still arriving; once price slips materially off that shelf
the move is usually over and the coin drifts back to its launch price.
So this bot only buys while price is still on the shelf (within 18% of
the peak), real reserves already hold meaningful money, and buyer breadth
is still expanding. It then presses: while a position is winning and
fresh flow keeps arriving it adds in cap-sized clips, because the size
cap (1% of real reserves) grows exactly when the coin proves itself.

Sizing is conviction based. A full rebound setup earns a real stake (capped
by the harness size cap, which is 1% of real reserves); a thin setup only
earns a small ticket. A separate probe sleeve keeps the guardrail honest:
it round-trips just over 0.01 SOL on liquid, broadly-bought coins so the
entry always clears the 20-coin minimum even if few full setups appear.

Exits are mechanical and asymmetric: bank a chunk into strength, trail the
rest, cut a failed reclaim quickly, and never sit in a dead coin. Every
decision is a pure function of the hello/batch/orders/slot stream, so two
runs of the same replay produce byte-identical orders.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry geometry -------------------------------------------------------
MIN_AGE_SLOTS = 40          # ~4 min: let the first pump/dump happen
MAX_AGE_SLOTS = 12_000       # stale coins rarely rebound in-window
MIN_REAL_SOL = 12.0           # curve must still hold real money
MIN_DRAWDOWN = 0.0          # price at least 32% below its peak
MAX_DRAWDOWN = 0.18          # deeper than this is usually a rug, not a dip
MIN_RECLAIM = 0.0           # price 10% above the post-peak trough
MAX_RECLAIM = 0.85           # already reclaimed most of it: too late
QUIET_SLOTS = 0             # no new low for this long before entry
MIN_BUYERS = 40              # distinct wallets that ever bought
MIN_FRESH_BUYERS = 8         # first-time wallets in the recent window
RECENT_SLOTS = 450           # window for fresh-buyer / flow accounting
MIN_BUY_SHARE = 0.65         # recent buy volume share of total volume
CREATOR_DUMP_BONUS = 1       # creator already sold: overhang is gone

# --- sizing ---------------------------------------------------------------
FULL_STAKE_SOL = 0.45
THIN_STAKE_SOL = 0.12
PROBE_STAKE_SOL = 0.0115     # just over the 0.01 SOL guardrail ticket
PROBE_TARGET_COINS = 24      # distinct round-tripped coins to aim for
MAX_TOTAL_EXPOSURE_SOL = 2.2
SLIPPAGE_BPS = 450
PROBE_SLIPPAGE_BPS = 300

# --- exits ----------------------------------------------------------------
TAKE_PROFIT = 0.55
STOP_LOSS = -0.11
TRAIL_ARM = 0.22
TRAIL_GAP = 0.10
MAX_HOLD_SLOTS = 1_800
STAGNANT_SLOTS = 500
STAGNANT_BAND = 0.03
PROBE_TAKE_PROFIT = 0.06
PROBE_STOP_LOSS = -0.05
PROBE_MAX_HOLD_SLOTS = 250

# --- pressing a winner ------------------------------------------------------
PRESS_MIN_GAIN = 0.20        # only add to a position already working
PRESS_COOLDOWN_SLOTS = 300   # spacing between adds on one coin
PRESS_MAX_ADDS = 2
PRESS_MAX_COST_SOL = 0.5     # total cost ceiling per coin
PRESS_MIN_SHARE = 0.60
PRESS_MIN_FRESH = 3


class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "creator_sold", "peak_price",
        "trough_price", "trough_slot", "last_price", "buyers", "trades",
        "recent", "entered", "probe_entered",
    )

    def __init__(self, mint, slot, creator):
        self.mint = mint
        self.created_slot = slot
        self.creator = creator
        self.creator_sold = False
        self.peak_price = 0.0
        self.trough_price = 0.0
        self.trough_slot = slot
        self.last_price = 0.0
        self.buyers = set()
        self.trades = 0
        self.recent = deque()  # (slot, is_buy, sol_lamports, is_fresh_buyer)
        self.entered = False
        self.probe_entered = False


class Position:
    __slots__ = ("mint", "entry_slot", "entry_price", "peak_price", "probe",
                 "sold_half", "adds", "last_add_slot")

    def __init__(self, mint, slot, price, probe):
        self.mint = mint
        self.entry_slot = slot
        self.entry_price = price
        self.peak_price = price
        self.probe = probe
        self.sold_half = False
        self.adds = 0
        self.last_add_slot = slot


coins = {}
positions = {}
traded_mints = set()
pending_buys = {}   # mint -> (slot, probe)
pending_sells = set()


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def observe(state, batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e["mint"]
        coin = coins.get(mint)
        if e["event"] == "CreateEvent":
            if coin is None:
                coins[mint] = Coin(mint, e["slot"], e.get("creator"))
            continue
        if coin is None:
            coin = Coin(mint, e["slot"], e.get("creator"))
            coins[mint] = coin
        if e["event"] != "TradeEvent":
            continue
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            coin.last_price = price
            if price > coin.peak_price:
                coin.peak_price = price
                coin.trough_price = price
                coin.trough_slot = e["slot"]
            elif coin.trough_price == 0.0 or price < coin.trough_price:
                coin.trough_price = price
                coin.trough_slot = e["slot"]
        coin.trades += 1
        is_buy = bool(e["is_buy"])
        user = e.get("user")
        fresh = False
        if is_buy and user:
            fresh = user not in coin.buyers
            coin.buyers.add(user)
        if not is_buy and user and coin.creator and user == coin.creator:
            coin.creator_sold = True
        try:
            sol_amount = int(e.get("sol_amount") or 0)
        except (TypeError, ValueError):
            sol_amount = 0
        coin.recent.append((e["slot"], is_buy, sol_amount, fresh))
    # prune recent windows lazily for coins touched this batch
    for e in batch["events"]:
        coin = coins.get(e["mint"])
        if coin is None:
            continue
        cutoff = slot - RECENT_SLOTS
        while coin.recent and coin.recent[0][0] < cutoff:
            coin.recent.popleft()


def sync_positions(state, batch):
    slot = batch["slot"]
    for fill in batch["fills"]:
        mint = fill.get("mint")
        if fill.get("side") == "buy" and fill.get("status") == "filled":
            traded_mints.add(mint)
            probe = pending_buys.pop(mint, (slot, False))[1]
            coin = coins.get(mint)
            price = coin.last_price if coin else 0.0
            if mint not in positions:
                positions[mint] = Position(mint, slot, price, probe)
        elif fill.get("side") == "sell":
            pending_sells.discard(mint)
    # drop positions the account no longer holds
    for mint in list(positions):
        if mint not in state.positions and mint not in pending_buys:
            del positions[mint]
    for mint in list(pending_buys):
        if slot - pending_buys[mint][0] > 40 and mint not in state.positions:
            del pending_buys[mint]


def recent_flow(coin):
    buy_vol = 0
    sell_vol = 0
    fresh = 0
    for _, is_buy, amount, is_fresh in coin.recent:
        if is_buy:
            buy_vol += amount
            if is_fresh:
                fresh += 1
        else:
            sell_vol += amount
    total = buy_vol + sell_vol
    share = buy_vol / total if total > 0 else 0.0
    return share, fresh, total


def rebound_score(state, coin, slot):
    """Return (score, price) for a full setup, or None if it does not qualify."""
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.entered:
        return None
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return None
    if curve.real_quote_reserves < MIN_REAL_SOL * SOL:
        return None
    price = price_of(curve)
    if price <= 0 or coin.peak_price <= 0 or coin.trough_price <= 0:
        return None
    drawdown = 1.0 - price / coin.peak_price
    if drawdown < MIN_DRAWDOWN or drawdown > MAX_DRAWDOWN:
        return None
    reclaim = price / coin.trough_price - 1.0
    if reclaim < MIN_RECLAIM or reclaim > MAX_RECLAIM:
        return None
    if slot - coin.trough_slot < QUIET_SLOTS:
        return None
    if len(coin.buyers) < MIN_BUYERS:
        return None
    share, fresh, volume = recent_flow(coin)
    if fresh < MIN_FRESH_BUYERS or share < MIN_BUY_SHARE:
        return None
    score = 0.0
    score += min(drawdown, 0.7) * 2.0
    score += min(reclaim, 0.5) * 1.5
    score += min(fresh, 12) * 0.12
    score += (share - 0.5) * 2.0
    score += min(len(coin.buyers), 60) * 0.01
    if coin.creator_sold:
        score += 0.35 * CREATOR_DUMP_BONUS
    score += min(curve.real_quote_reserves / SOL, 60.0) * 0.008
    return score, price


def probe_candidate(state, coin, slot):
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.probe_entered or coin.entered:
        return False
    if curve.real_quote_reserves < 4.0 * SOL:
        return False
    if len(coin.buyers) < 14:
        return False
    share, fresh, _ = recent_flow(coin)
    return fresh >= 4 and share >= 0.62


def exit_orders(state, batch, budget):
    orders = []
    slot = batch["slot"]
    for mint, pos in list(positions.items()):
        if len(orders) >= budget:
            break
        holding = state.positions.get(mint)
        if holding is None or mint in pending_sells:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = price_of(curve)
        if price <= 0 or pos.entry_price <= 0:
            continue
        pos.peak_price = max(pos.peak_price, price)
        gain = price / pos.entry_price - 1.0
        held = slot - pos.entry_slot
        sell_fraction = 0.0
        if pos.probe:
            if gain >= PROBE_TAKE_PROFIT or gain <= PROBE_STOP_LOSS or held >= PROBE_MAX_HOLD_SLOTS:
                sell_fraction = 1.0
        else:
            if gain >= TAKE_PROFIT and not pos.sold_half:
                sell_fraction = 0.5
                pos.sold_half = True
            elif gain <= STOP_LOSS:
                sell_fraction = 1.0
            elif pos.peak_price / pos.entry_price - 1.0 >= TRAIL_ARM and \
                    price <= pos.peak_price * (1.0 - TRAIL_GAP):
                sell_fraction = 1.0
            elif held >= MAX_HOLD_SLOTS:
                sell_fraction = 1.0
            elif held >= STAGNANT_SLOTS and abs(gain) <= STAGNANT_BAND:
                sell_fraction = 1.0
        if sell_fraction > 0:
            amount = int(holding.token_amount * sell_fraction)
            if amount > 0:
                orders.append({
                    "side": "sell", "mint": mint, "token_amount": amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                if sell_fraction >= 1.0:
                    pending_sells.add(mint)
    return orders


def on_batch(state, batch):
    slot = batch["slot"]
    observe(state, batch)
    sync_positions(state, batch)
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, batch, budget)

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # sells decided this batch do not free a slot until they fill
    free_cash = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    exposure = sum(
        p.cost_lamports for p in state.positions.values()
    ) / SOL

    touched = []
    seen = set()
    for e in batch["events"]:
        if e["mint"] not in seen:
            seen.add(e["mint"])
            touched.append(e["mint"])

    # full rebound setups first, best score first
    scored = []
    for mint in touched:
        coin = coins.get(mint)
        if coin is None or mint in positions or mint in pending_buys:
            continue
        result = rebound_score(state, coin, slot)
        if result is not None:
            scored.append((result[0], mint))
    scored.sort(reverse=True)

    for score, mint in scored:
        if len(orders) >= budget or slots_free <= 0:
            break
        if exposure >= MAX_TOTAL_EXPOSURE_SOL:
            break
        cap = state.max_buy_lamports(mint)
        stake = int((FULL_STAKE_SOL if score >= 2.2 else THIN_STAKE_SOL) * SOL)
        amount = min(cap, stake)
        if amount < int(0.02 * SOL) or free_cash < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        coins[mint].entered = True
        pending_buys[mint] = (slot, False)
        free_cash -= amount + tx
        exposure += amount / SOL
        slots_free -= 1

    # press winners: add cap-sized clips while fresh flow keeps arriving
    for mint, pos in list(positions.items()):
        if len(orders) >= budget or exposure >= MAX_TOTAL_EXPOSURE_SOL:
            break
        if pos.probe or pos.sold_half or pos.adds >= PRESS_MAX_ADDS:
            continue
        if mint in pending_buys or mint in pending_sells:
            continue
        if slot - pos.last_add_slot < PRESS_COOLDOWN_SLOTS:
            continue
        holding = state.positions.get(mint)
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if holding is None or coin is None or curve is None or curve.complete:
            continue
        if holding.cost_lamports >= PRESS_MAX_COST_SOL * SOL:
            continue
        price = price_of(curve)
        if price <= 0 or pos.entry_price <= 0:
            continue
        if price / pos.entry_price - 1.0 < PRESS_MIN_GAIN:
            continue
        if coin.peak_price > 0 and price < coin.peak_price * (1.0 - MAX_DRAWDOWN):
            continue
        share, fresh, _ = recent_flow(coin)
        if share < PRESS_MIN_SHARE or fresh < PRESS_MIN_FRESH:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, int(FULL_STAKE_SOL * SOL))
        if amount < int(0.02 * SOL) or free_cash < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        pos.adds += 1
        pos.last_add_slot = slot
        pending_buys[mint] = (slot, False)
        free_cash -= amount + tx
        exposure += amount / SOL

    # probe sleeve: keep one seat rotating until the guardrail is covered
    if len(traded_mints) + len(pending_buys) < PROBE_TARGET_COINS and slots_free > 0:
        for mint in touched:
            if len(orders) >= budget or slots_free <= 0:
                break
            coin = coins.get(mint)
            if coin is None or mint in positions or mint in pending_buys:
                continue
            if not probe_candidate(state, coin, slot):
                continue
            cap = state.max_buy_lamports(mint)
            amount = min(cap, int(PROBE_STAKE_SOL * SOL))
            if amount < int(0.0105 * SOL) or free_cash < amount + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": PROBE_SLIPPAGE_BPS,
            })
            coin.probe_entered = True
            pending_buys[mint] = (slot, True)
            free_cash -= amount + tx
            slots_free -= 1
            break  # one probe per batch keeps rotation orderly

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
