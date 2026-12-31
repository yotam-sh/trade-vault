"""Portfolio snapshots CRUD and generation."""

from tinydb import Query
from app.connection import get_table, PORTFOLIO_SNAPSHOTS
from app.schemas import now_iso, validate_record, validate_update


def _cumulative_cashflows(up_to_date):
    """Return (total_deposits, total_withdrawals) summed up to and including up_to_date."""
    from app.transactions import list_transactions
    deposits = list_transactions(type_='deposit', end_date=up_to_date)
    withdrawals = list_transactions(type_='withdrawal', end_date=up_to_date)
    total_dep = sum(t['total_amount'] for t in deposits)
    total_wit = sum(t['total_amount'] for t in withdrawals)
    return total_dep, total_wit


def create_snapshot(date, total_market_value, total_cost_basis, total_daily_pnl,
                    positions, **kwargs):
    """Create a portfolio snapshot. Returns doc_id."""
    table = get_table(PORTFOLIO_SNAPSHOTS)

    # Check for duplicate date — update in place
    S = Query()
    existing = table.search(S.date == date)
    if existing:
        doc_id = existing[0].doc_id
        total_deposits = kwargs.get('total_deposits', 0)
        total_withdrawals = kwargs.get('total_withdrawals', 0)
        unrealized = total_market_value - total_cost_basis
        unrealized_pct = (unrealized / total_cost_basis * 100) if total_cost_basis else 0
        updates = {
            'total_market_value': total_market_value,
            'total_cost_basis': total_cost_basis,
            'total_unrealized_pnl': round(unrealized, 2),
            'total_unrealized_pnl_pct': round(unrealized_pct, 4),
            'total_daily_pnl': total_daily_pnl,
            'positions': positions,
            'num_positions': len([p for p in positions if p.get('quantity', 0) > 0]),
            'total_deposits': total_deposits,
            'total_withdrawals': total_withdrawals,
            'net_invested': total_deposits - total_withdrawals,
        }
        updates.update({k: v for k, v in kwargs.items()
                        if k not in ('total_deposits', 'total_withdrawals')})
        valid, errors = validate_update('portfolio_snapshots', updates)
        if not valid:
            raise ValueError(f"Invalid snapshot update: {errors}")
        table.update(updates, doc_ids=[doc_id])
        return doc_id

    unrealized = total_market_value - total_cost_basis
    unrealized_pct = (unrealized / total_cost_basis * 100) if total_cost_basis else 0

    total_deposits = kwargs.get('total_deposits', 0)
    total_withdrawals = kwargs.get('total_withdrawals', 0)
    net_invested = total_deposits - total_withdrawals

    record = {
        'date': date,
        'total_market_value': total_market_value,
        'total_cost_basis': total_cost_basis,
        'total_unrealized_pnl': unrealized,
        'total_unrealized_pnl_pct': round(unrealized_pct, 4),
        'total_daily_pnl': total_daily_pnl,
        'total_realized_pnl': kwargs.get('total_realized_pnl', 0),
        'total_deposits': total_deposits,
        'total_withdrawals': total_withdrawals,
        'net_invested': net_invested,
        'num_positions': len([p for p in positions if p.get('quantity', 0) > 0]),
        'total_return_pct': kwargs.get('total_return_pct'),
        'positions': positions,
        'import_id': kwargs.get('import_id'),
        'created_at': now_iso(),
    }

    valid, errors = validate_record('portfolio_snapshots', record)
    if not valid:
        raise ValueError(f"Invalid snapshot record: {errors}")

    return table.insert(record)


def repair_net_invested():
    """Recompute cashflow-derived fields for all snapshots from the transactions table.

    Historical snapshots may have net_invested=0 if deposits were imported after the
    snapshot was first written (common when transaction history is bulk-loaded later).
    This recomputes net_invested and deposits/withdrawals from the authoritative
    transactions table. ``net_invested`` here is money moved into the *account*; the
    amount invested in securities is computed by ``app.analytics.series``.

    This function is idempotent: snapshots that already have the correct value are
    left untouched.  Returns the count of snapshots that were updated.
    """
    from app.transactions import list_transactions

    table = get_table(PORTFOLIO_SNAPSHOTS)
    snaps = table.all()
    deposits = list_transactions(type_='deposit')
    withdrawals = list_transactions(type_='withdrawal')
    repaired = 0
    for snap in snaps:
        date = snap.get('date')
        if not date:
            continue
        total_dep = sum(t['total_amount'] for t in deposits if t['date'] <= date)
        total_wit = sum(t['total_amount'] for t in withdrawals if t['date'] <= date)
        net = round(total_dep - total_wit, 2)
        total_dep = round(total_dep, 2)
        total_wit = round(total_wit, 2)
        if (snap.get('net_invested') != net
                or snap.get('total_deposits') != total_dep
                or snap.get('total_withdrawals') != total_wit):
            table.update(
                {
                    'net_invested': net,
                    'total_deposits': total_dep,
                    'total_withdrawals': total_wit,
                },
                doc_ids=[snap.doc_id],
            )
            repaired += 1
    return repaired


def materialize_position_in_snapshot(holding_id, price, date=None):
    """Merge one holding's current open-lot position into the day's snapshot.

    Computes qty = Σ open-lot remaining_shares and cost = Σ total_cost for the
    holding, then upserts a position priced at `market_value = qty * price` into
    the snapshot for `date` (today by default). If the day has no snapshot yet,
    the latest snapshot's positions are carried forward as the base. If qty <= 0
    (a closing sell) the position is removed. Totals/weights are recomputed.

    This makes a manually-traded position visible immediately at the entered
    price — without fetching live quotes and without clobbering other positions.
    `refresh_prices_and_snapshot` later repoints values to live Yahoo quotes.
    """
    from app.schemas import today_iso
    from app.holdings import get_holding
    from app.tax_lots import get_all_lots

    table = get_table(PORTFOLIO_SNAPSHOTS)
    S = Query()
    date = date or today_iso()

    qty = cost = 0.0
    for lot in get_all_lots():
        if lot.get('holding_id') == holding_id and not lot.get('is_closed'):
            qty += lot.get('remaining_shares') or 0
            cost += lot.get('total_cost') or 0
    qty = round(qty, 6)
    cost = round(cost, 2)

    today_rows = table.search(S.date == date)
    if today_rows:
        base = [dict(p) for p in (today_rows[0].get('positions') or [])]
    else:
        latest = get_latest_snapshot()
        base = [dict(p) for p in (latest.get('positions') or [])] if latest else []

    base = [p for p in base if p.get('holding_id') != holding_id]

    if qty > 0:
        holding = get_holding(holding_id)
        ticker = ((holding.get('ticker') if holding else None)
                  or (holding.get('tase_symbol') if holding else None) or str(holding_id))
        base.append({
            'holding_id': holding_id, 'ticker': ticker, 'quantity': qty,
            'market_value': round(qty * float(price), 2), 'cost_basis': cost,
            'weight': 0, 'daily_pnl': 0,
        })

    total_mv = round(sum(p.get('market_value', 0) or 0 for p in base), 2)
    total_cb = round(sum(p.get('cost_basis', 0) or 0 for p in base), 2)
    total_dp = round(sum(p.get('daily_pnl', 0) or 0 for p in base), 2)
    for p in base:
        p['weight'] = round((p.get('market_value', 0) or 0) / total_mv * 100, 2) if total_mv else 0

    total_deposits, total_withdrawals = _cumulative_cashflows(date)
    return create_snapshot(
        date=date,
        total_market_value=total_mv,
        total_cost_basis=total_cb,
        total_daily_pnl=total_dp,
        positions=base,
        total_deposits=round(total_deposits, 2),
        total_withdrawals=round(total_withdrawals, 2),
    )


def get_latest_snapshot():
    """Get the most recent snapshot."""
    table = get_table(PORTFOLIO_SNAPSHOTS)
    all_snaps = table.all()
    if not all_snaps:
        return None
    return max(all_snaps, key=lambda s: s['date'])


def list_snapshots(start_date=None, end_date=None):
    """List snapshots within a date range."""
    table = get_table(PORTFOLIO_SNAPSHOTS)
    S = Query()
    if start_date and end_date:
        results = table.search((S.date >= start_date) & (S.date <= end_date))
    elif start_date:
        results = table.search(S.date >= start_date)
    elif end_date:
        results = table.search(S.date <= end_date)
    else:
        results = table.all()
    return sorted(results, key=lambda s: s['date'])


def generate_snapshot_from_prices(date, daily_prices_list, import_id=None):
    """Generate a portfolio snapshot from a list of daily price records.

    Args:
        date: ISO date string
        daily_prices_list: list of daily_price records for this date
        import_id: optional import doc_id
    """
    total_value = 0
    total_cost = 0
    total_daily_pnl = 0
    positions = []

    for dp in daily_prices_list:
        qty = dp.get('quantity', 0)
        if qty <= 0:
            continue
        mv = dp.get('market_value', 0)
        cb = dp.get('cost_basis', 0)
        dpnl = dp.get('daily_pnl', 0)

        total_value += mv
        total_cost += cb
        total_daily_pnl += dpnl

        positions.append({
            'holding_id': dp.get('holding_id'),
            'ticker': dp.get('ticker'),
            'quantity': qty,
            'market_value': mv,
            'cost_basis': cb,
            'weight': 0,  # calculated after totals
            'daily_pnl': dpnl,
        })

    # Calculate weights
    for pos in positions:
        pos['weight'] = round(pos['market_value'] / total_value * 100, 2) if total_value else 0

    total_deposits, total_withdrawals = _cumulative_cashflows(date)

    return create_snapshot(
        date=date,
        total_market_value=round(total_value, 2),
        total_cost_basis=round(total_cost, 2),
        total_daily_pnl=round(total_daily_pnl, 2),
        positions=positions,
        import_id=import_id,
        total_deposits=round(total_deposits, 2),
        total_withdrawals=round(total_withdrawals, 2),
    )
