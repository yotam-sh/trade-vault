"""Trade analytics - trade history and closed positions."""

from datetime import date as _date

from app.holdings import get_holding
from app.transactions import list_transactions
from app.analytics.daily_analytics import get_daily_details
from app.utils.data_enrichment import enrich_trade_with_holding, display_name_fields


def get_activity(lang='he'):
    """Unified, newest-first activity timeline: trades, dividends, deposits and withdrawals.

    One row per transaction (excluding internal ``month_summary`` aggregates), with a
    signed ``amount`` (outflows negative), a ``kind`` (buy/sell/dividend/deposit/
    withdraw) and a ``group`` (buy/sell/dividend/transfer) for filter chips.
    """
    from app.analytics.portfolio_analytics import _display_name

    rows = []
    for t in list_transactions():
        ty = t.get('type')
        if ty == 'month_summary':
            continue
        amt = t.get('total_amount', 0) or 0
        comm = t.get('commission', 0) or 0
        name = symbol = ''
        if t.get('holding_id'):
            name, symbol = _display_name(enrich_trade_with_holding(t), lang)
        if ty == 'buy':
            kind, group, amount = 'buy', 'buy', -(amt + comm)
        elif ty == 'sell':
            kind, group, amount = 'sell', 'sell', (amt - comm)
        elif ty == 'dividend':
            kind, group, amount = 'dividend', 'dividend', amt
        elif ty == 'deposit':
            kind, group, amount = 'deposit', 'transfer', amt
        elif ty == 'withdrawal':
            kind, group, amount = 'withdraw', 'transfer', -amt
        else:
            continue
        rows.append({
            'id': t.doc_id, 'source': t.get('source'),
            'kind': kind, 'group': group, 'date': t.get('date'),
            'name': name, 'symbol': symbol,
            'shares': t.get('shares'), 'price': t.get('price_per_share'),
            'amount': round(amount, 2),
        })
    rows.sort(key=lambda r: (r['date'] or '', r['amount']), reverse=True)
    return rows


def _realized_pnl_from_lots(sell_lot_details):
    """Compute realized P&L for a sell transaction.

    Uses the embedded per-transaction snapshot value as the primary source —
    this is the P&L computed at the time of the sell and stored inside the
    transaction record.  The tax_lots table is only consulted as a fallback
    for legacy records that pre-date the embedded snapshot (i.e. where the
    embedded value is absent/None).

    Note: tax_lots.realized_pnl is an *accumulator* (sums P&L across all sells
    of that lot), so it must NOT be used as the primary source here — doing so
    would double-count partial-sell P&L and show stale zeros for lots whose
    state was reset by a DB import.
    """
    total = 0.0
    for detail in sell_lot_details:
        embedded = detail.get('realized_pnl')
        if embedded is not None:
            total += embedded
        else:
            # Legacy fallback: lot_id present but no embedded P&L snapshot
            from app.connection import get_table, TAX_LOTS
            from tinydb import Query
            table = get_table(TAX_LOTS)
            L = Query()
            lot_id = detail.get('lot_id')
            if lot_id:
                rows = table.search(L.lot_id == lot_id)
                if rows:
                    total += rows[0].get('realized_pnl', 0) or 0
    return total


def get_trade_history(start_date=None, end_date=None):
    """Get all buy/sell transactions enriched with holding names and P&L.

    Returns list of trade records sorted by date.
    """
    all_txns = list_transactions(start_date=start_date, end_date=end_date)

    # Separate buys/sells and sort by date for position-type detection
    buy_sell_txns = [t for t in all_txns if t['type'] in ('buy', 'sell')]
    buy_sell_txns.sort(key=lambda t: (t['date'], t.doc_id))

    # Track running share balance per holding to determine position type.
    # Seed from daily_prices for holdings that predate their first transaction
    # (e.g. stocks imported via morning-balance with no explicit buy record).
    positions = {}  # holding_id -> running share count

    from app.connection import get_table, DAILY_PRICES
    from tinydb import Query as DPQuery
    dp_table = get_table(DAILY_PRICES)
    DQ = DPQuery()

    first_txn_date = {}
    for txn in buy_sell_txns:
        hid = txn.get('holding_id')
        if hid and (hid not in first_txn_date or txn['date'] < first_txn_date[hid]):
            first_txn_date[hid] = txn['date']

    for hid, earliest in first_txn_date.items():
        pre_records = [r for r in dp_table.search((DQ.holding_id == hid) & (DQ.date < earliest))
                       if r.get('session', 'regular') == 'regular']  # regular close only
        if pre_records:
            latest_pre = sorted(pre_records, key=lambda p: p['date'])[-1]
            qty = latest_pre.get('quantity', 0)
            if qty > 0:
                positions[hid] = qty

    trades = []
    for txn in buy_sell_txns:
        hid = txn.get('holding_id')
        shares = txn.get('shares', 0) or 0

        realized_pnl = 0
        if txn.get('sell_lot_details'):
            realized_pnl = _realized_pnl_from_lots(txn['sell_lot_details'])

        # Determine position type from running balance
        current_shares = positions.get(hid, 0)

        if txn['type'] == 'buy':
            if current_shares <= 0:
                position_type = 'position_type_opening'
            else:
                position_type = 'position_type_increase'
            positions[hid] = current_shares + shares
        else:  # sell
            remaining = current_shares - shares
            positions[hid] = remaining
            if remaining <= 0.0001:
                position_type = 'position_type_closing'
                positions[hid] = 0
            else:
                position_type = 'position_type_reduction'

        # Use centralized enrichment for holding data
        enriched = enrich_trade_with_holding(txn)

        trades.append({
            'id': txn.doc_id,
            'date': txn['date'],
            'type': txn['type'],
            'ticker': enriched.get('ticker'),
            'name_he': enriched.get('name_he', ''),
            'name_en': enriched.get('name_en'),
            'name_tase_he': enriched.get('name_tase_he'),
            'name_tase_en': enriched.get('name_tase_en'),
            'name_yf_long': enriched.get('name_yf_long'),
            'name_yf_short': enriched.get('name_yf_short'),
            'symbol': enriched.get('symbol', ''),
            'symbol_en': enriched.get('symbol_en'),
            'shares': shares,
            'price_per_share': txn.get('price_per_share', 0),
            'total_amount': txn.get('total_amount', 0),
            'currency': txn.get('currency', 'ILS'),
            'realized_pnl': realized_pnl,
            'has_lot_details': bool(txn.get('sell_lot_details')),
            'position_type': position_type,
            'holding_id': hid,
            'source': txn.get('source', 'manual'),
            'edited': txn.get('edited', False),
        })

    return trades


def get_closed_positions():
    """Get summary of fully closed positions with realized P&L.

    Derived from trade transactions (buy/sell) to stay consistent with the
    trade history view.  Uses sell_lot_details for P&L when available,
    otherwise computes from buy/sell amounts.

    Returns list of closed position summaries.
    """
    trades = get_trade_history()

    # Group trades by holding_id
    by_holding = {}
    for t in trades:
        hid = t.get('holding_id')
        if hid:
            by_holding.setdefault(hid, []).append(t)

    closed = []
    for hid, htrades in by_holding.items():
        # Compute final share balance
        balance = 0
        for t in htrades:
            if t['type'] == 'buy':
                balance += t['shares']
            else:
                balance -= t['shares']

        # Only include fully closed positions
        if balance > 0.0001:
            continue

        sells = [t for t in htrades if t['type'] == 'sell']
        buys = [t for t in htrades if t['type'] == 'buy']
        if not sells:
            continue

        total_buy_shares = sum(t['shares'] for t in buys)
        total_buy_amount = sum(t['total_amount'] for t in buys)
        total_sell_shares = sum(t['shares'] for t in sells)
        total_sell_amount = sum(t['total_amount'] for t in sells)

        avg_buy = total_buy_amount / total_buy_shares if total_buy_shares else 0
        avg_sell = total_sell_amount / total_sell_shares if total_sell_shares else 0

        # Use realized P&L from sell_lot_details when available
        if any(s.get('has_lot_details') for s in sells):
            total_pnl = sum(s.get('realized_pnl', 0) or 0 for s in sells)
        else:
            total_pnl = total_sell_amount - total_buy_amount

        # Use enriched data from trades (already has name_en, ticker, etc.)
        # Take most recent trade for current enriched values
        most_recent = htrades[-1]
        holding = get_holding(hid)
        security_type = holding.get('security_type', '') if holding else ''

        buy_dates = sorted(set(t['date'] for t in buys))
        sell_dates = sorted(set(t['date'] for t in sells))
        pnl_pct = (total_pnl / total_buy_amount * 100) if total_buy_amount else 0

        closed.append({
            'holding_id': hid,
            **display_name_fields(most_recent),
            'security_type': security_type,
            'total_shares': total_buy_shares,
            'avg_buy_price': round(avg_buy, 2),
            'avg_sell_price': round(avg_sell, 2),
            'total_cost': round(total_buy_amount, 2),
            'total_pnl': round(total_pnl, 2),
            'pnl_pct': round(pnl_pct, 2),
            'buy_dates': buy_dates,
            'sell_dates': sell_dates,
            'days_held': (
                (_date.fromisoformat(sell_dates[-1]) - _date.fromisoformat(buy_dates[0])).days
                if buy_dates and sell_dates else None
            ),
        })

    return sorted(closed, key=lambda c: c.get('sell_dates', [''])[-1] if c.get('sell_dates') else '', reverse=True)


def get_pivot_by_date(start_date=None, end_date=None):
    """View 3 right: Daily totals across all securities.

    Returns dict with:
    - days: list of per-date aggregate records
    - stats: dict with profiting/losing/neutral day counts
    """
    details = get_daily_details(start_date, end_date)

    by_date = {}
    for d in details:
        date = d['date']
        if date not in by_date:
            by_date[date] = {'date': date, 'total_change_ils': 0, 'total_market_value': 0, 'count': 0}
        by_date[date]['total_change_ils'] += d.get('change_ils', 0) or 0
        by_date[date]['total_market_value'] += d.get('market_value', 0) or 0
        by_date[date]['count'] += 1

    from app.analytics.series import daily_changes
    changes = daily_changes()

    result = sorted(by_date.values(), key=lambda r: r['date'])
    for r in result:
        r['total_change_ils'] = round(r['total_change_ils'], 2)
        # Portfolio-level pct from the canonical daily-change source so this view
        # agrees with the daily summary / historical performance charts.
        dc = changes.get(r['date'])
        if dc:
            r['total_change_pct'] = round(dc['change_pct'], 2)
        else:
            morning = r['total_market_value'] - r['total_change_ils']
            r['total_change_pct'] = round(r['total_change_ils'] / morning * 100, 2) if morning else 0

    # Compute profiting/losing days statistics
    profiting = sum(1 for r in result if r['total_change_ils'] > 0)
    losing = sum(1 for r in result if r['total_change_ils'] < 0)
    neutral = sum(1 for r in result if r['total_change_ils'] == 0)

    return {
        'days': result,
        'stats': {
            'profiting': profiting,
            'losing': losing,
            'neutral': neutral,
            'total': len(result),
        }
    }


# ─── Yearly Tax Computation ───

