#!/usr/bin/env python3
"""
Pump.fun Paper Trading - Selective Dip Exit Strategy
Deterministic replay/v2 implementation. No randomness, time, or network.
"""
import sys
import json
from collections import deque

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

# Price precision: store as nanolamports per token (price * 1e9)
PRICE_SCALE = 1_000_000_000

SOL_MINT = "11111111111111111111111111111111"

class Position:
    __slots__ = ('mint', 'entry_price', 'entry_slot', 'token_amount', 'cost_lamports', 'peak_price', 'trailing_armed', 'is_scout', 'client_id', 'last_price')
    def __init__(self, mint, entry_price, entry_slot, token_amount, cost_lamports, is_scout=False, client_id=None):
        self.mint = mint
        self.entry_price = entry_price
        self.entry_slot = entry_slot
        self.token_amount = token_amount
        self.cost_lamports = cost_lamports
        self.peak_price = entry_price
        self.trailing_armed = False
        self.is_scout = is_scout
        self.client_id = client_id
        self.last_price = entry_price

class Candidate:
    __slots__ = ('mint', 'creation_slot', 'creator', 'real_quote_reserves', 'real_token_reserves',
                 'virtual_quote_reserves', 'virtual_token_reserves', 'fee_bps', 'creator_fee_bps',
                 'buyers', 'buy_volumes', 'last_trade_slot', 'entered', 'last_price')
    def __init__(self, mint, creation_slot, creator, real_quote_reserves, real_token_reserves,
                 virtual_quote_reserves, virtual_token_reserves, fee_bps, creator_fee_bps):
        self.mint = mint
        self.creation_slot = creation_slot
        self.creator = creator
        self.real_quote_reserves = real_quote_reserves
        self.real_token_reserves = real_token_reserves
        self.virtual_quote_reserves = virtual_quote_reserves
        self.virtual_token_reserves = virtual_token_reserves
        self.fee_bps = fee_bps
        self.creator_fee_bps = creator_fee_bps
        self.buyers = set()
        self.buy_volumes = []
        self.last_trade_slot = creation_slot
        self.entered = False
        self.last_price = virtual_quote_reserves // max(1, virtual_token_reserves) if virtual_token_reserves > 0 else 0

def calc_fee_bps(fee_basis_points, creator_fee_basis_points):
    proto = fee_basis_points if fee_basis_points is not None else PROTOCOL_FEE_BPS
    creator = creator_fee_basis_points if creator_fee_basis_points is not None else CREATOR_FEE_BPS_FALLBACK
    return proto + creator

def estimate_total_cost_bps(fee_bps):
    return fee_bps * 2 + 20

def should_enter(reserve_sol, buyer_count, buy_concentration, fee_bps, slot, creation_slot, scout_mints_done, scout_slots_elapsed, lane):
    age = slot - creation_slot
    if age > 2000:
        return False
    if buyer_count < 3:
        return False
    if buy_concentration > 0.4:
        return False
    total_cost_bps = estimate_total_cost_bps(fee_bps)
    if total_cost_bps > MIN_EDGE_BPS:
        return False
    if lane == 'scout':
        if reserve_sol < 4 * SOL:
            return False
        if scout_mints_done >= SCOUT_TARGET_MINTS:
            return False
        if scout_slots_elapsed >= SCOUT_WINDOW_SLOTS:
            return False
        return True
    else:  # core
        if reserve_sol < 30 * SOL:
            return False
        if age >= 500:
            return False
        return True

def get_event_kind(ev):
    return ev.get('event') or ev.get('type')

def process_batch(batch, state, caps, fees):
    orders = []
    seq = batch.get('seq', 0)
    events = batch.get('events', [])
    current_slot = batch.get('slot', 0)
    deadline_slot = batch.get('deadline_slot', 0)
    account = batch.get('account', {})
    marks = batch.get('marks', [])
    fills = batch.get('fills', [])

    # Update cash from account (authoritative)
    state['cash'] = account.get('cash_lamports', state['cash'])

    # Build mark price map: mint -> current price from marks (virtual reserves), scaled
    mark_prices = {}
    for m in marks:
        mint = m.get('mint')
        vq = m.get('virtual_quote_reserves', 0)
        vt = m.get('virtual_token_reserves', 1)
        if mint and vt > 0:
            mark_prices[mint] = (vq * PRICE_SCALE) // vt

    # Process fills to update positions and state
    for fill in fills:
        status = fill.get('status')
        client_id = fill.get('client_id')
        mint = fill.get('mint')
        side = fill.get('side')
        quote_lamports = fill.get('quote_lamports', 0)
        token_amount = fill.get('token_amount', 0)
        tx_fee = fill.get('tx_fee_lamports', 0)
        fill_slot = fill.get('slot', current_slot)

        if status != 'filled':
            if client_id in state['pending_orders']:
                pending = state['pending_orders'][client_id]
                pending['failures'] = pending.get('failures', 0) + 1
                pending['last_fail_slot'] = fill_slot
            continue

        if side == 'buy':
            if client_id in state['pending_orders']:
                pending = state['pending_orders'].pop(client_id)
                price = (quote_lamports * PRICE_SCALE) // max(1, token_amount) if token_amount > 0 else 0
                state['positions'][mint] = Position(
                    mint, price, fill_slot, token_amount,
                    quote_lamports + tx_fee, pending.get('is_scout', False), client_id
                )
                state['traded_mints'].add(mint)
                if mint in state['candidates']:
                    state['candidates'][mint].entered = True
        elif side == 'sell':
            if mint in state['positions']:
                pos = state['positions'].pop(mint)
                proceeds = quote_lamports - tx_fee
                invested = pos.cost_lamports
                state['cash'] += proceeds
                state['total_proceeds'] += proceeds
                state['total_invested'] += invested
            if mint in state['candidates']:
                del state['candidates'][mint]

    # Update pending order retry logic: ONLY re-emit if failures>0 and retry delay passed
    to_retry = []
    for client_id, pending in list(state['pending_orders'].items()):
        failures = pending.get('failures', 0)
        last_fail = pending.get('last_fail_slot', 0)
        if failures > 0:
            retry_after = 3 if failures < 4 else 16
            if current_slot - last_fail >= retry_after:
                to_retry.append((client_id, pending))

    for client_id, pending in to_retry:
        del state['pending_orders'][client_id]
        # Re-emit order with NEW client_id
        new_order = pending['order'].copy()
        new_client_id = f"pump-{state['order_counter']:06d}"
        state['order_counter'] += 1
        new_order['client_id'] = new_client_id
        orders.append(new_order)
        state['pending_orders'][new_client_id] = {
            'order': new_order,
            'mint': pending['mint'],
            'side': pending['side'],
            'is_scout': pending.get('is_scout', False),
            'failures': 0,
            'last_fail_slot': current_slot
        }

    # FIRST PASS: Process CreateEvent for new candidates (store with validation)
    for ev in events:
        kind = get_event_kind(ev)
        if kind != 'CreateEvent':
            continue
        if ev.get('quote_mint') != SOL_MINT:
            continue
        if ev.get('is_mayhem_mode', False):
            continue
        if ev.get('is_cashback_enabled', False):
            continue

        mint = ev.get('mint')
        if not mint or mint in state['positions'] or mint in state['traded_mints']:
            continue
        # Check pending mints (orders not yet filled)
        pending_mints = {p['mint'] for p in state['pending_orders'].values()}
        if mint in pending_mints:
            continue

        creation_slot = ev.get('slot', current_slot)
        real_quote_reserves = ev.get('real_quote_reserves', 0)
        real_token_reserves = ev.get('real_token_reserves', 1)
        virtual_quote_reserves = ev.get('virtual_quote_reserves', real_quote_reserves)
        virtual_token_reserves = ev.get('virtual_token_reserves', real_token_reserves)
        fee_bps = ev.get('fee_basis_points')
        creator_fee_bps = ev.get('creator_fee_basis_points')
        creator = ev.get('creator', '')

        # Store candidate
        init_price = (virtual_quote_reserves * PRICE_SCALE) // max(1, virtual_token_reserves) if virtual_token_reserves > 0 else 0
        state['candidates'][mint] = Candidate(
            mint, creation_slot, creator, real_quote_reserves, real_token_reserves,
            virtual_quote_reserves, virtual_token_reserves, fee_bps, creator_fee_bps
        )
        state['candidates'][mint].last_price = init_price

    # SECOND PASS: Update candidates and positions with TradeEvents (buyer stats, peak price)
    for ev in events:
        kind = get_event_kind(ev)
        if kind != 'TradeEvent':
            continue
        mint = ev.get('mint')
        if not mint:
            continue
        is_buy = ev.get('is_buy', False)
        user = ev.get('user')
        quote_amount = ev.get('quote_amount', 0)
        base_amount = ev.get('base_amount', 1)
        fee_bps = ev.get('fee_basis_points')
        creator_fee_bps = ev.get('creator_fee_basis_points')

        # Update candidate buyer stats
        if mint in state['candidates']:
            cand = state['candidates'][mint]
            if is_buy and user:
                cand.buyers.add(user)
                if len(cand.buyers) > 1000:  # cap distinct buyers set
                    pass  # keep growing but don't store beyond cap logic
            if is_buy:
                cand.buy_volumes.append(quote_amount)
            if fee_bps is not None:
                cand.fee_bps = fee_bps
            if creator_fee_bps is not None:
                cand.creator_fee_bps = creator_fee_bps
            cand.last_trade_slot = ev.get('slot', current_slot)
            if base_amount > 0:
                cand.last_price = (quote_amount * PRICE_SCALE) // base_amount

        # Update position peak price
        if mint in state['positions']:
            pos = state['positions'][mint]
            if base_amount > 0:
                price = (quote_amount * PRICE_SCALE) // base_amount
                if price > pos.peak_price:
                    pos.peak_price = price
                    if not pos.trailing_armed and price >= pos.entry_price * (10000 + TRAILING_ARM_BPS) // 10000:
                        pos.trailing_armed = True

    # Adopt account positions not in state['positions']
    account_positions = {p['mint']: p for p in account.get('positions', [])}
    for mint, acc_pos in account_positions.items():
        token_amount = acc_pos.get('token_amount', 0)
        if token_amount <= 0:
            continue
        if mint not in state['positions']:
            cost_lamports = acc_pos.get('cost_lamports', 0)
            entry_price = 0
            if cost_lamports > 0 and token_amount > 0:
                entry_price = (cost_lamports * PRICE_SCALE) // token_amount
            else:
                entry_price = mark_prices.get(mint, 0)
            state['positions'][mint] = Position(
                mint, entry_price, current_slot, token_amount,
                cost_lamports, False, None
            )

    # Check exits from account positions (authoritative)
    to_close = []
    for mint, pos in list(state['positions'].items()):
        if mint not in account_positions:
            continue
        acc_pos = account_positions[mint]
        token_amount = acc_pos.get('token_amount', 0)
        if token_amount <= 0:
            continue

        age = current_slot - pos.entry_slot
        # current_price from latest mark, else latest trade, else peak fallback
        current_price = mark_prices.get(mint, pos.last_price)
        pos.last_price = current_price

        # Stale exit: no progress for 60 slots and up <1%
        if age > STALE_EXIT_SLOTS and current_price <= pos.entry_price * 10100 // 10000:
            to_close.append((mint, token_amount, 'stale'))
            continue
        # Max hold
        if age > MAX_HOLD_SLOTS:
            to_close.append((mint, token_amount, 'max_hold'))
            continue
        # Flatten before deadline
        if deadline_slot and current_slot >= deadline_slot - FLATTEN_BEFORE_DEADLINE:
            to_close.append((mint, token_amount, 'flatten'))
            continue
        # Stop loss (uses current_price, not peak)
        if current_price <= pos.entry_price * (10000 - STOP_LOSS_BPS) // 10000:
            to_close.append((mint, token_amount, 'stop'))
            continue
        # Trailing stop (uses peak for trail reference, current for comparison)
        if pos.trailing_armed:
            trail_price = pos.peak_price * (10000 - TRAILING_BPS) // 10000
            if current_price <= trail_price:
                to_close.append((mint, token_amount, 'trail'))
                continue
        # Take profit (uses current_price)
        if current_price >= pos.entry_price * (10000 + TAKE_PROFIT_BPS) // 10000:
            to_close.append((mint, token_amount, 'take'))
            continue

    for mint, token_amount, reason in to_close:
        if mint in state['positions']:
            del state['positions'][mint]
        if mint in state['candidates']:
            del state['candidates'][mint]
        client_id = f"pump-{state['order_counter']:06d}"
        state['order_counter'] += 1
        orders.append({
            "side": "sell",
            "client_id": client_id,
            "mint": mint,
            "token_amount": str(token_amount),
            "max_slippage_bps": 1500
        })
        state['pending_orders'][client_id] = {
            'order': orders[-1],
            'mint': mint,
            'side': 'sell',
            'failures': 0,
            'last_fail_slot': current_slot
        }

    # Drawdown brake
    equity = state['cash']
    for mint, pos in state['positions'].items():
        if mint in account_positions:
            equity += account_positions[mint].get('cost_lamports', 0)
    if equity < state['peak_equity'] * (10000 - HARD_DD_BPS) // 10000:
        for mint, pos in list(state['positions'].items()):
            if mint in account_positions:
                token_amount = account_positions[mint].get('token_amount', 0)
                if token_amount > 0:
                    client_id = f"pump-{state['order_counter']:06d}"
                    state['order_counter'] += 1
                    orders.append({
                        "side": "sell",
                        "client_id": client_id,
                        "mint": mint,
                        "token_amount": str(token_amount),
                        "max_slippage_bps": 1500
                    })
                    state['pending_orders'][client_id] = {
                        'order': orders[-1],
                        'mint': mint,
                        'side': 'sell',
                        'failures': 0,
                        'last_fail_slot': current_slot
                    }
        state['positions'].clear()
    elif equity < state['peak_equity'] * (10000 - SOFT_DD_BPS) // 10000:
        state['soft_brake'] = True
    else:
        state['soft_brake'] = False
    if equity > state['peak_equity']:
        state['peak_equity'] = equity

    # Prune old candidates (>3000 slots age)
    to_prune = []
    for mint, cand in state['candidates'].items():
        if current_slot - cand.creation_slot > 3000:
            to_prune.append(mint)
    for mint in to_prune:
        del state['candidates'][mint]

    # Evaluate stored candidates each batch when their mint traded or was created, age<=2000
    max_orders = caps.get('max_orders_per_batch', MAX_ORDERS_PER_BATCH)
    max_positions = caps.get('max_open_positions', MAX_POSITIONS)

    # Build set of mints that had trades this batch or were created
    active_mints = set()
    for ev in events:
        kind = get_event_kind(ev)
        mint = ev.get('mint')
        if mint:
            if kind == 'CreateEvent':
                active_mints.add(mint)
            elif kind == 'TradeEvent':
                active_mints.add(mint)

    # Also consider candidates that have recent trades (last_trade_slot == current_slot)
    for mint, cand in state['candidates'].items():
        if cand.last_trade_slot == current_slot:
            active_mints.add(mint)

    scout_done = state['scout_mints_done']
    scout_elapsed = current_slot - state['first_slot'] if state['first_slot'] else 0

    # Evaluate active candidates for entry (CreateEvent storage already done in first pass)
    for mint in sorted(active_mints):
        if len(orders) >= max_orders:
            break
        # Count filled positions + pending buy orders toward max_positions
        pending_buy_count = sum(1 for p in state['pending_orders'].values() if p['side'] == 'buy')
        if len(state['positions']) + pending_buy_count >= max_positions:
            break
        if state.get('soft_brake', False):
            break
        if mint in state['positions'] or mint in state['traded_mints']:
            continue
        pending_mints = {p['mint'] for p in state['pending_orders'].values()}
        if mint in pending_mints:
            continue
        if mint not in state['candidates']:
            continue
        cand = state['candidates'][mint]
        if cand.entered:
            continue
        age = current_slot - cand.creation_slot
        if age > 2000:
            continue

        buyer_count = len(cand.buyers)
        total_buy = sum(cand.buy_volumes) if cand.buy_volumes else 0
        max_buy = max(cand.buy_volumes) if cand.buy_volumes else 0
        buy_concentration = max_buy / total_buy if total_buy > 0 else 1.0
        fee_bps = calc_fee_bps(cand.fee_bps, cand.creator_fee_bps)

        # Try scout first
        lane = None
        if should_enter(cand.real_quote_reserves, buyer_count, buy_concentration, fee_bps,
                        current_slot, cand.creation_slot, scout_done, scout_elapsed, 'scout'):
            lane = 'scout'
        elif should_enter(cand.real_quote_reserves, buyer_count, buy_concentration, fee_bps,
                          current_slot, cand.creation_slot, scout_done, scout_elapsed, 'core'):
            lane = 'core'
        else:
            continue

        # Size by lane
        if lane == 'scout':
            size = SCOUT_SIZE
            state['scout_mints_done'] += 1
            is_scout = True
        else:
            size = CORE_SIZE
            is_scout = False

        # Reserve impact cap (50 bps of real_quote_reserves)
        max_size_by_reserve = cand.real_quote_reserves * OUR_RESERVE_IMPACT_BPS // 10000
        if size > max_size_by_reserve:
            size = max_size_by_reserve
        if size < MIN_ROUND_TRIP:
            continue

        # Protocol cap (100 bps of real_quote_reserves)
        proto_cap_bps = caps.get('max_order_bps_of_real_reserve', MAX_ORDER_BPS)
        proto_cap = cand.real_quote_reserves * proto_cap_bps // 10000
        if size > proto_cap:
            size = proto_cap

        # Cash check: available = account cash - sum of pending buy quote_lamports - fees
        pending_buy_sum = sum(int(p['order'].get('quote_lamports', 0)) for p in state['pending_orders'].values() if p['side'] == 'buy')
        available_cash = state['cash'] - pending_buy_sum
        cost = size + BASE_FEE + PRIORITY_FEE
        if available_cash < cost:
            continue

        # Use virtual price for order sizing
        if cand.virtual_token_reserves > 0:
            price = (cand.virtual_quote_reserves * PRICE_SCALE) // cand.virtual_token_reserves
        else:
            continue

        state['cash'] -= cost
        client_id = f"pump-{state['order_counter']:06d}"
        state['order_counter'] += 1
        orders.append({
            "side": "buy",
            "client_id": client_id,
            "mint": mint,
            "quote_lamports": str(size),
            "max_slippage_bps": 700
        })
        state['pending_orders'][client_id] = {
            'order': orders[-1],
            'mint': mint,
            'side': 'buy',
            'is_scout': is_scout,
            'failures': 0,
            'last_fail_slot': current_slot
        }
        cand.entered = True

    # Enforce max_orders_per_batch cap on final orders list
    if len(orders) > max_orders:
        orders = orders[:max_orders]

    # Sort orders by client_id for deterministic output
    orders.sort(key=lambda x: x['client_id'])
    return orders

def main():
    state = {
        'cash': CAPITAL,
        'positions': {},
        'traded_mints': set(),
        'pending_orders': {},
        'candidates': {},
        'scout_mints_done': 0,
        'first_slot': None,
        'peak_equity': CAPITAL,
        'soft_brake': False,
        'order_counter': 1,
        'total_invested': 0,
        'total_proceeds': 0,
    }
    caps = {}
    fees = {}

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        msg_type = msg.get('type')

        if msg_type == 'hello':
            caps = msg.get('caps', {})
            fees = msg.get('fees', {})
            continue

        elif msg_type == 'batch':
            seq = msg.get('seq', 0)
            if state['first_slot'] is None:
                state['first_slot'] = msg.get('slot', 0)

            try:
                orders = process_batch(msg, state, caps, fees)
            except Exception:
                orders = []

            reply = {"type": "reply", "seq": seq, "orders": orders}
            print(json.dumps(reply, separators=(',', ':')))
            sys.stdout.flush()

        elif msg_type == 'done':
            sys.exit(0)

if __name__ == '__main__':
    main()