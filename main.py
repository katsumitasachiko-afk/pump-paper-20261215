#!/usr/bin/env python3
"""
Pump.fun Paper Trading - Selective Dip Exit Strategy
Deterministic replay/v2 implementation. No randomness, time, or network.
"""
import sys
import json

# Constants (lamports)
SOL = 1_000_000_000
CAPITAL = 10 * SOL
MIN_ROUND_TRIP = 10_000_000  # 0.01 SOL
MIN_MINTS_FOR_GATE = 20
SCOUT_TARGET_MINTS = 24
SCOUT_SIZE = 12_000_000  # 0.012 SOL
CORE_SIZE = 375_000_000  # 0.375 SOL (mid 0.35-0.40)
MAX_POSITIONS = 5
MAX_ORDER_BPS = 100  # protocol cap
OUR_RESERVE_IMPACT_BPS = 50  # stricter self-cap
MAX_ORDERS_PER_BATCH = 16
BASE_FEE = 5_000
PRIORITY_FEE = 100_000
PROTOCOL_FEE_BPS = 95
CREATOR_FEE_BPS_FALLBACK = 30
FAILED_TX_BPS = 200
TOTAL_FEE_BPS_EST = PROTOCOL_FEE_BPS + CREATOR_FEE_BPS_FALLBACK  # ~125 bps per side
MIN_EDGE_BPS = 500  # 2x fee drag (protocol 95+creator 30=125/side, round-trip 250, 2x=500)
TAKE_PROFIT_BPS = 2200  # ~22%
STOP_LOSS_BPS = 1000   # ~10%
TRAILING_ARM_BPS = 1400  # arm at ~14%
TRAILING_BPS = 800     # trail ~8%
MAX_HOLD_SLOTS = 120
STALE_EXIT_SLOTS = 60
FLATTEN_BEFORE_DEADLINE = 200
SOFT_DD_BPS = 1000  # 10%
HARD_DD_BPS = 1800  # 18%
SCOUT_WINDOW_SLOTS = 4 * 3600 // 2  # ~4 hours at 2 slots/block ≈ 7200 slots

SOL_MINT = "11111111111111111111111111111111"

class Position:
    __slots__ = ('mint', 'entry_price', 'entry_slot', 'size', 'peak_price', 'trailing_armed', 'is_scout')
    def __init__(self, mint, entry_price, entry_slot, size, is_scout=False):
        self.mint = mint
        self.entry_price = entry_price
        self.entry_slot = entry_slot
        self.size = size
        self.peak_price = entry_price
        self.trailing_armed = False
        self.is_scout = is_scout

def calc_fee_bps(fee_basis_points, creator_fee_basis_points):
    proto = fee_basis_points if fee_basis_points is not None else PROTOCOL_FEE_BPS
    creator = creator_fee_basis_points if creator_fee_basis_points is not None else CREATOR_FEE_BPS_FALLBACK
    return proto + creator

def estimate_total_cost_bps(fee_bps):
    # Round trip: buy fees + sell fees + base + priority (amortized)
    return fee_bps * 2 + 20  # ~250 bps base, +20 for base/priority amortized

def should_enter(reserve_sol, buyer_count, buy_concentration, fee_bps, slot, creation_slot, scout_mints_done, scout_slots_elapsed):
    if reserve_sol < 30 * SOL:
        return False, None
    age = slot - creation_slot
    if age > 2000:  # too old
        return False, None
    if buyer_count < 3:
        return False, None
    if buy_concentration > 0.4:  # top buyer > 40%
        return False, None
    total_cost_bps = estimate_total_cost_bps(fee_bps)
    if total_cost_bps > MIN_EDGE_BPS:
        return False, None
    # Scout lane logic
    if scout_mints_done < SCOUT_TARGET_MINTS and scout_slots_elapsed < SCOUT_WINDOW_SLOTS:
        return True, 'scout'
    # Core lane
    if age < 500:  # young curve
        return True, 'core'
    return False, None

def process_batch(batch, state):
    orders = []
    events = batch.get('events', [])
    current_slot = batch.get('slot', 0)
    deadline_slot = batch.get('deadline_slot', 0)

    # Update positions with new trades
    for ev in events:
        mint = ev.get('mint')
        if not mint or mint not in state['positions']:
            continue
        pos = state['positions'][mint]
        if ev.get('is_buy'):
            # Update peak for trailing
            price = ev.get('quote_amount', 0) / max(1, ev.get('base_amount', 1))
            if price > pos.peak_price:
                pos.peak_price = price
                if not pos.trailing_armed and price >= pos.entry_price * (10000 + TRAILING_ARM_BPS) // 10000:
                    pos.trailing_armed = True

    # Check exits
    to_close = []
    for mint, pos in list(state['positions'].items()):
        age = current_slot - pos.entry_slot
        # Stale exit
        if age > STALE_EXIT_SLOTS and pos.peak_price <= pos.entry_price * 10100 // 10000:
            to_close.append((mint, 'stale'))
            continue
        # Max hold
        if age > MAX_HOLD_SLOTS:
            to_close.append((mint, 'max_hold'))
            continue
        # Flatten before deadline
        if deadline_slot and current_slot >= deadline_slot - FLATTEN_BEFORE_DEADLINE:
            to_close.append((mint, 'flatten'))
            continue
        # Stop loss / trailing
        current_price = pos.peak_price  # approximate with peak
        if current_price <= pos.entry_price * (10000 - STOP_LOSS_BPS) // 10000:
            to_close.append((mint, 'stop'))
            continue
        if pos.trailing_armed:
            trail_price = pos.peak_price * (10000 - TRAILING_BPS) // 10000
            if current_price <= trail_price:
                to_close.append((mint, 'trail'))
                continue
        # Take profit
        if current_price >= pos.entry_price * (10000 + TAKE_PROFIT_BPS) // 10000:
            to_close.append((mint, 'take'))
            continue

    for mint, reason in to_close:
        pos = state['positions'].pop(mint)
        orders.append({'mint': mint, 'side': 'sell', 'amount': pos.size})

    # Drawdown brake
    equity = state['cash'] + sum(p.size for p in state['positions'].values())
    if equity < state['peak_equity'] * (10000 - HARD_DD_BPS) // 10000:
        # Hard brake: flatten all
        for mint, pos in list(state['positions'].items()):
            orders.append({'mint': mint, 'side': 'sell', 'amount': pos.size})
        state['positions'].clear()
    elif equity < state['peak_equity'] * (10000 - SOFT_DD_BPS) // 10000:
        # Soft brake: no new entries
        state['soft_brake'] = True
    else:
        state['soft_brake'] = False
    if equity > state['peak_equity']:
        state['peak_equity'] = equity

    # New entries from creation events
    if len(orders) >= MAX_ORDERS_PER_BATCH:
        return orders

    creations = [e for e in events if e.get('event') == 'create' and e.get('quote_mint') == SOL_MINT]
    for ev in creations:
        if len(orders) >= MAX_ORDERS_PER_BATCH:
            break
        if len(state['positions']) >= MAX_POSITIONS:
            break
        if state.get('soft_brake', False):
            break

        mint = ev.get('mint')
        if not mint or mint in state['positions'] or mint in state['traded_mints']:
            continue

        reserves = ev.get('reserves', {})
        quote_reserve = reserves.get('quote', 0)
        base_reserve = reserves.get('base', 1)
        if quote_reserve < 30 * SOL:
            continue
        price = quote_reserve / base_reserve

        # Buyer confirmation from subsequent trade events in this batch
        buyer_set = set()
        buy_volumes = []
        for te in events:
            if te.get('mint') == mint and te.get('is_buy'):
                buyer_set.add(te.get('user'))
                buy_volumes.append(te.get('quote_amount', 0))
        if len(buyer_set) < 3:
            continue
        total_buy = sum(buy_volumes)
        if total_buy == 0:
            continue
        max_buy = max(buy_volumes)
        if max_buy / total_buy > 0.4:
            continue

        fee_bps = calc_fee_bps(ev.get('fee_basis_points'), ev.get('creator_fee_basis_points'))
        scout_done = state['scout_mints_done']
        scout_elapsed = current_slot - state['first_slot'] if state['first_slot'] else 0
        should, lane = should_enter(quote_reserve, len(buyer_set), max_buy/total_buy, fee_bps,
                                     current_slot, ev.get('slot', current_slot), scout_done, scout_elapsed)
        if not should:
            continue

        # Size by lane
        if lane == 'scout':
            size = SCOUT_SIZE
            state['scout_mints_done'] += 1
        else:
            size = CORE_SIZE

        # Reserve impact cap
        max_size_by_reserve = quote_reserve * OUR_RESERVE_IMPACT_BPS // 10000
        if size > max_size_by_reserve:
            size = max_size_by_reserve
        if size < MIN_ROUND_TRIP:
            continue

        # Protocol cap 100 bps
        proto_cap = quote_reserve * MAX_ORDER_BPS // 10000
        if size > proto_cap:
            size = proto_cap

        # Cash check
        cost = size + BASE_FEE + PRIORITY_FEE
        if state['cash'] < cost:
            continue

        state['cash'] -= cost
        state['positions'][mint] = Position(mint, price, current_slot, size, lane == 'scout')
        state['traded_mints'].add(mint)
        orders.append({'mint': mint, 'side': 'buy', 'amount': size})

    return orders

def main():
    state = {
        'cash': CAPITAL,
        'positions': {},
        'traded_mints': set(),
        'scout_mints_done': 0,
        'first_slot': None,
        'peak_equity': CAPITAL,
        'soft_brake': False,
    }

    for line in sys.stdin:
        line = line.strip()
        if not line:
            print(json.dumps({'orders': []}))
            continue
        try:
            batch = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({'orders': []}))
            continue

        if state['first_slot'] is None:
            state['first_slot'] = batch.get('slot', 0)

        orders = process_batch(batch, state)
        # Deterministic output: sort by mint for byte-for-byte consistency
        orders.sort(key=lambda x: x['mint'])
        print(json.dumps({'orders': orders}))

if __name__ == '__main__':
    main()