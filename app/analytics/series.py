"""Canonical portfolio time-series — one definition shared by every chart/view.

The portfolio is the *securities only*. A cash balance is deliberately not part of any
figure: the broker files don't report it, and deriving it from transactions drifts (fees,
missing deposits), which showed up as fake volatility. The concepts, defined once here:

1. Portfolio value  -> ``total_market_value`` of the snapshot (what the securities are worth).
2. Net invested     -> deposits − withdrawals up to a date: what the owner put in. Selling or
                       receiving a dividend never moves it. This is the figure shown to the user.
3. Capital          -> net money placed in securities, used only to work out the gain:
                       buys (+commission) − sells (−commission) − dividends received (net of tax).
4. Gain             -> value − capital. Buying or selling at market price leaves it unchanged,
                       so it moves only when prices move. It is NOT value − net invested: money
                       waiting to be reinvested isn't in the value and would read as a loss.
5. Total            -> net invested + gain: the line of the value charts. It moves only with
                       prices, deposits and withdrawals, so a sale doesn't look like a loss, and
                       its distance from the net-invested line is the gain. It is above the
                       portfolio value while money from sales or deposits waits to be invested.
6. Performance path -> time-weighted return (TWR): each period's Δgain over the capital at work,
                       chained. Used for drawdown and monthly returns, because it isn't
                       distorted by how much money was added or taken out. The cumulative
                       return shown to the user is gain over net invested (``gain_pct``).
7. Daily market %   -> ``daily_pnl / prior-close market value``.
8. Per-day positions (allocation & by-type) -> the snapshot's stored ``positions``, so
                       allocation totals == by-type totals == snapshot market value.
"""

from app.snapshots import list_snapshots

SECURITY_TYPES = ('stock', 'mutual_fund', 'etf', 'bond', 'other')

_QTY_TOLERANCE = 0.01


def is_number(value):
    """True for a real, finite number (rejects None and NaN/inf from bad price feeds)."""
    return isinstance(value, (int, float)) and value - value == 0


def _num(value):
    return value if is_number(value) else 0


def valid_snapshots():
    """Snapshots by date, without those whose market value is unusable (missing/NaN)."""
    return [s for s in list_snapshots() if is_number(s.get('total_market_value'))]


def transaction_flow(txn):
    """Money moved into (+) or out of (−) securities by one transaction."""
    amount = _num(txn.get('total_amount'))
    kind = txn.get('type')
    if kind == 'buy':
        return amount + _num(txn.get('commission'))
    if kind == 'sell':
        return -(amount - _num(txn.get('commission')))
    if kind == 'dividend':
        return -(amount - _num(txn.get('tax')))
    return 0


def _flows_by_snapshot(snaps):
    """Net money into securities per snapshot index, aligned to ``snaps``.

    A transaction counts from the first snapshot on/after its date. When that snapshot
    doesn't show the new share count yet (a back-dated manual trade, or a trade file dated
    a day before the daily file reflects it) it counts from the first later snapshot that
    does — otherwise the gap would read as a one-day loss followed by a one-day gain.

    Shares already held in the first snapshot with no buy on record enter at cost basis.
    """
    from bisect import bisect_left
    from app.transactions import list_transactions

    dates = [s['date'] for s in snaps]
    flows = [0.0] * len(snaps)
    qty_by_snap = [
        {p.get('holding_id'): _num(p.get('quantity')) for p in (s.get('positions') or [])}
        for s in snaps
    ]

    trades_by_holding = {}
    for t in list_transactions():
        if t.get('type') == 'dividend':
            i = bisect_left(dates, t['date'][:10])
            if i < len(snaps):
                flows[i] += transaction_flow(t)
        elif t.get('type') in ('buy', 'sell'):
            trades_by_holding.setdefault(t.get('holding_id'), []).append(t)

    def _signed_shares(t):
        return _num(t.get('shares')) * (1 if t['type'] == 'buy' else -1)

    opening = {}
    for p in snaps[0].get('positions') or []:
        hid, qty = p.get('holding_id'), _num(p.get('quantity'))
        recorded = sum(_signed_shares(t) for t in trades_by_holding.get(hid, [])
                       if t['date'][:10] <= dates[0])
        missing = qty - recorded
        if qty > 0 and missing > _QTY_TOLERANCE:
            opening[hid] = missing
            flows[0] += _num(p.get('cost_basis')) * missing / qty

    for hid, trades in trades_by_holding.items():
        # Share count the transaction log implies at each snapshot.
        steps = [0.0] * (len(snaps) + 1)
        for t in trades:
            steps[bisect_left(dates, t['date'][:10])] += _signed_shares(t)
        matches, running = [], opening.get(hid, 0)
        for i in range(len(snaps)):
            running += steps[i]
            matches.append(abs(qty_by_snap[i].get(hid, 0) - running) <= _QTY_TOLERANCE)
        for t in trades:
            i = bisect_left(dates, t['date'][:10])
            if i >= len(snaps):
                continue  # newer than the latest snapshot: not in the value yet either
            shown = next((j for j in range(i, len(snaps)) if matches[j]), i)
            flows[shown] += transaction_flow(t)
    return flows


def _net_invested(dates, capital):
    """Deposits minus withdrawals up to each date, aligned to ``dates``.

    A portfolio with no deposit on record (a manual one where only trades were entered)
    gets the smallest deposits that could have paid for its purchases, so there too a sale
    doesn't lower the figure. ``capital`` is the net money in securities at each date.
    """
    from bisect import bisect_left
    from app.transactions import list_transactions

    def _cumulative(type_):
        steps = [0.0] * (len(dates) + 1)
        for t in list_transactions(type_=type_):
            steps[bisect_left(dates, t['date'][:10])] += _num(t.get('total_amount'))
        out, running = [], 0.0
        for step in steps[:-1]:
            running += step
            out.append(running)
        return out, any(steps)

    deposits, recorded = _cumulative('deposit')
    withdrawals, _ = _cumulative('withdrawal')
    if not recorded:
        deposits, needed = [], 0.0
        for cap, out in zip(capital, withdrawals):
            needed = max(needed, cap + out)
            deposits.append(needed)
    return [d - w for d, w in zip(deposits, withdrawals)]


def performance_series(start_date=None, end_date=None):
    """The canonical value/return series, sorted by date.

    Each row: ``{date, value, invested, total, capital, flow, gain, twr}`` — ``invested``
    is deposits − withdrawals, ``total`` invested + gain, ``capital`` the net money in securities, ``flow`` the money that
    entered securities since the previous row, ``twr`` the cumulative time-weighted return
    as a growth factor (1.0 on the first snapshot).
    """
    snaps = valid_snapshots()
    if not snaps:
        return []

    flows = _flows_by_snapshot(snaps)
    rows = []
    capital, index = 0.0, 1.0
    prev_value = prev_gain = None
    for snap, flow in zip(snaps, flows):
        value = snap['total_market_value']
        capital += flow
        gain = value - capital
        if prev_value is not None:
            # New money works from the start of the period; withdrawn money worked until its end.
            base = prev_value + max(flow, 0)
            if base > 0:
                index *= max(0.0, 1 + (gain - prev_gain) / base)
        rows.append({
            'date': snap['date'],
            'value': round(value, 2),
            'capital': round(capital, 2),
            'flow': round(flow, 2),
            'gain': round(gain, 2),
            'twr': index,
        })
        prev_value, prev_gain = value, gain

    for row, invested in zip(rows, _net_invested([r['date'] for r in rows],
                                                 [r['capital'] for r in rows])):
        row['invested'] = round(invested, 2)
        row['total'] = round(invested + row['gain'], 2)

    return [r for r in rows
            if (not start_date or r['date'] >= start_date) and (not end_date or r['date'] <= end_date)]


def gain_pct(row):
    """Total return % of a performance row: gain over net invested.

    Once everything that was put in has been withdrawn there is no base left to divide by,
    so the time-weighted return is used instead.
    """
    if row['invested'] > 0:
        return row['gain'] / row['invested'] * 100
    return (row['twr'] - 1) * 100


def annualized_return(perf):
    """Yearly % that turns the owner's deposits, each from its own day, into today's total.

    The money-weighted return (XIRR) of net invested against ``total``, so it goes with
    ``gain_pct``: money added recently counts only for the time it was in. None with under
    30 days of history (stretching a few days to a year means nothing) or no solution.
    """
    from datetime import date
    days = [date.fromisoformat(r['date'][:10]) for r in perf]
    if not days or (days[-1] - days[0]).days < 30:
        return None
    flows, before = [], 0.0
    for day, row in zip(days, perf):
        if row['invested'] != before:
            flows.append(((days[-1] - day).days / 365.0, row['invested'] - before))
        before = row['invested']

    def _excess(growth):
        """What the deposits would be worth at this yearly growth factor, minus the total."""
        return sum(amount * growth ** years for years, amount in flows) - perf[-1]['total']

    at_zero = _excess(1.0)                      # = −gain
    if abs(at_zero) < 0.005:
        return 0.0
    # Walk away from 0% on the side of the gain until the answer is enclosed, then halve.
    near, step = 1.0, 1.1 if at_zero < 0 else 1 / 1.1
    while _excess(near * step) * at_zero > 0:
        near *= step
        if not 1e-4 < near < 1e4:
            return None
    far = near * step
    for _ in range(60):
        middle = (near + far) / 2
        if _excess(middle) * at_zero > 0:
            near = middle
        else:
            far = middle
    return (near - 1) * 100


def monthly_returns(perf=None):
    """Time-weighted return of each calendar month: ``[{month: 'YYYY-MM', pct}]``.

    A month is measured from the previous month's last snapshot, so its first trading day
    counts. The very first month starts at the first snapshot.
    """
    perf = performance_series() if perf is None else perf
    month_end = {}
    for row in perf:
        month_end[row['date'][:7]] = row['twr']
    out, base = [], (perf[0]['twr'] if perf else 1.0)
    for month in sorted(month_end):
        pct = (month_end[month] / base - 1) * 100 if base else 0
        out.append({'month': month, 'pct': round(pct, 2)})
        base = month_end[month]
    return out


def daily_changes(start_date=None, end_date=None):
    """Canonical daily market performance keyed by date.

    morning_value = prior trading day's close (total_market_value); falls back to
    current market value minus daily P&L for the first day. change_pct = daily_pnl
    / morning_value. Returns {date: {daily_pnl, morning_value, change_pct}}.
    """
    snap_pnl = {s['date']: _num(s.get('total_daily_pnl')) for s in valid_snapshots()}

    result = {}
    prev = None
    for row in performance_series():
        date, pnl = row['date'], snap_pnl.get(row['date'], 0)
        # Manual / US snapshots never populate total_daily_pnl (refresh writes no
        # per-position daily P&L), so it sits at 0 even when value moved. Derive the
        # day's P&L from the change in gain, which excludes trades. IBI snapshots
        # already carry a computed total_daily_pnl, so this only fills genuine zeros.
        if pnl == 0 and prev is not None:
            pnl = round(row['gain'] - prev['gain'], 2)
        morning = prev['value'] if (prev and prev['value'] > 0) else row['value'] - pnl
        prev = row
        if (start_date and date < start_date) or (end_date and date > end_date):
            continue
        result[date] = {
            'daily_pnl': pnl,
            'morning_value': morning,
            'change_pct': (pnl / morning * 100) if morning else 0,
        }
    return result


def daily_positions_by_type(start_date=None, end_date=None):
    """Per-day type breakdown from the snapshot's stored positions.

    Returns [{date, value:{type->mv}, change:{type->daily_pnl}, total_value}]. Using
    the snapshot positions (not a separate daily_prices scan) guarantees the value
    breakdown sums to the snapshot's market value, so allocation and by-type charts
    agree with the portfolio-value chart.
    """
    from app.holdings import get_holding

    snaps = [s for s in valid_snapshots()
             if (not start_date or s['date'] >= start_date) and (not end_date or s['date'] <= end_date)]
    holdings_cache = {}
    rows = []
    for s in snaps:
        value = {t: 0.0 for t in SECURITY_TYPES}
        change = {t: 0.0 for t in SECURITY_TYPES}
        total_value = 0.0
        for pos in s.get('positions', []):
            mv = _num(pos.get('market_value'))
            if mv <= 0:
                continue
            hid = pos.get('holding_id')
            if hid not in holdings_cache:
                holdings_cache[hid] = get_holding(hid)
            holding = holdings_cache.get(hid) or {}
            sec_type = holding.get('security_type', 'other')
            if sec_type not in value:
                sec_type = 'other'
            value[sec_type] += mv
            change[sec_type] += _num(pos.get('daily_pnl'))
            total_value += mv
        rows.append({
            'date': s['date'],
            'value': {t: round(value[t], 2) for t in SECURITY_TYPES},
            'change': {t: round(change[t], 2) for t in SECURITY_TYPES},
            'total_value': round(total_value, 2),
        })
    return rows
