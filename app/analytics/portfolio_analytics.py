"""Portfolio overview analytics - current value and P&L summary."""

from app.holdings import get_holding
from app.snapshots import get_latest_snapshot
from app.transactions import get_total_deposits, get_total_withdrawals, get_total_dividends

from app.utils.data_enrichment import enrich_position_with_holding


def get_portfolio_value():
    """Get current portfolio value and key metrics (securities only — cash is not tracked).

    ``net_invested`` is deposits − withdrawals and ``unrealized_pnl`` the total gain (open
    and realized), both as defined in ``app.analytics.series``.
    """
    from app.analytics.series import performance_series, gain_pct, daily_changes

    snap = get_latest_snapshot()
    if not snap:
        return None

    # Enrich positions with holding names
    positions = []
    for pos in snap['positions']:
        enriched = enrich_position_with_holding(pos)
        positions.append(enriched)

    perf = performance_series()
    latest = perf[-1] if perf else {
        'date': snap['date'], 'value': 0, 'invested': 0, 'gain': 0, 'twr': 1.0}
    deposits = get_total_deposits()
    if deposits:
        # Current total, including a deposit made after the latest snapshot.
        latest = {**latest, 'invested': round(deposits - get_total_withdrawals(), 2)}
    return {
        'date': snap['date'],
        'total_value': latest['value'],
        'net_invested': latest['invested'],
        'unrealized_pnl': latest['gain'],
        'unrealized_pnl_pct': gain_pct(latest),
        'daily_pnl': daily_changes(start_date=latest['date']).get(latest['date'], {}).get('daily_pnl', 0),
        'num_positions': snap['num_positions'],
        'positions': positions,
    }


# Security-type → (he label, en label, hex color from the Comet series palette).
_TYPE_META = {
    'stock':       ('מניות', 'Stocks', '#a382f7'),
    'etf':         ('תעודות סל', 'ETFs', '#5cc8ff'),
    'mutual_fund': ('קרנות', 'Funds', '#ff9d6b'),
    'bond':        ('אג"ח', 'Bonds', '#46cf83'),
    'other':       ('אחר', 'Other', '#f0ab3e'),
}


def _display_name(pos, lang):
    """Pick the best display name/symbol for a position in the active language."""
    if lang == 'en':
        name = pos.get('name_en') or pos.get('name_yf_short') or pos.get('name_tase_en') or pos.get('name_he')
        symbol = pos.get('symbol_en') or pos.get('ticker') or pos.get('symbol')
    else:
        name = pos.get('name_he') or pos.get('name_tase_he') or pos.get('name_en')
        symbol = pos.get('symbol') or pos.get('ticker')
    return name or '', symbol or ''


def _realized_ytd():
    """Sum realized P&L from sell transactions dated in the current calendar year."""
    from datetime import date
    from app.transactions import list_transactions
    start = f'{date.today().year}-01-01'
    total = 0.0
    for t in list_transactions(type_='sell', start_date=start):
        for d in (t.get('sell_lot_details') or []):
            total += d.get('realized_pnl', 0) or 0
    return round(total, 2)


def _realized_total():
    """All-time realized P&L across every sell — partial and full closes.

    Reuses the canonical per-sell realizer (``_realized_pnl_from_lots``) so it matches
    the trade-history / closed-position figures.
    """
    from app.transactions import list_transactions
    from app.analytics.trade_analytics import _realized_pnl_from_lots
    total = sum(_realized_pnl_from_lots(t.get('sell_lot_details') or [])
                for t in list_transactions(type_='sell'))
    return round(total, 2)


def _deposit_snapshot_dates(dates):
    """Snapshot dates on which a deposit first shows (deposit day, or the next snapshot)."""
    from bisect import bisect_left
    from app.transactions import list_transactions
    marked = set()
    for t in list_transactions(type_='deposit'):
        i = bisect_left(dates, t['date'][:10])
        if i < len(dates):
            marked.add(dates[i])
    return marked


def get_overview(lang='he'):
    """Assemble everything the redesigned Overview (dashboard) needs in one call.

    Reuses the canonical series/value helpers so the dashboard agrees with every
    other view. Returns None when there is no snapshot yet.
    """
    from app.analytics.series import performance_series, daily_changes

    pv = get_portfolio_value()
    if not pv:
        return None

    # Today's change % (canonical, includes the manual/US derivation).
    dc = daily_changes().get(pv['date'], {})
    daily_pct = round(dc.get('change_pct', 0), 2)

    # Value chart: net invested + gain vs net invested, marking deposit days. ``value`` (the
    # securities alone) is for the tooltip.
    perf = performance_series()
    deposit_dates = _deposit_snapshot_dates([r['date'] for r in perf])
    series = [{'date': r['date'], 'value': r['value'], 'total': r['total'], 'invested': r['invested'],
               'deposit': r['date'] in deposit_dates} for r in perf]

    # Allocation by security type (totals to the portfolio value).
    by_type = {}
    for p in pv['positions']:
        mv = p.get('market_value', 0) or 0
        if mv <= 0:
            continue
        by_type[p.get('security_type', 'other')] = by_type.get(p.get('security_type', 'other'), 0) + mv
    total_alloc = sum(by_type.values()) or 1
    allocation = []
    for tkey, val in sorted(by_type.items(), key=lambda kv: kv[1], reverse=True):
        he, en, color = _TYPE_META.get(tkey, (tkey, tkey, '#f070c4'))
        allocation.append({'key': tkey, 'label': en if lang == 'en' else he,
                           'value': round(val, 2), 'weight': round(val / total_alloc * 100, 1),
                           'color': color})

    # Today's and previous trading day's prices. Read daily_prices directly to use
    # the canonical price_change_pct (instead of re-deriving it from market_value).
    from app.daily_prices import get_prices_by_date, list_dates
    today_px = {}
    for r in get_prices_by_date(pv['date']):
        if (r.get('quantity', 0) or 0) > 0:
            today_px[r.get('holding_id')] = r
    prior = [d for d in list_dates() if d < pv['date']]
    prev_px = {}
    if prior:
        for r in get_prices_by_date(max(prior)):
            if (r.get('quantity', 0) or 0) > 0:
                prev_px[r.get('holding_id')] = r

    def _day_change(p, mv, dpnl):
        """(day_pnl, day_pct) for a position. Read canonical price_change_pct from
        today's daily_prices. Fall back to deriving from market_value/prior-day for
        legacy data or manual/US books where price_change_pct may be missing."""
        today_rec = today_px.get(p.get('holding_id'))
        stored_pct = today_rec.get('price_change_pct') if today_rec else None
        if stored_pct is not None:
            return dpnl, round(stored_pct, 2)
        # Fallback: re-derive (for legacy data gaps or manual/US books w/o price_change_pct)
        if dpnl:
            morning = mv - dpnl
            return dpnl, (dpnl / morning * 100 if morning else 0)
        prev = prev_px.get(p.get('holding_id'))
        qty = p.get('quantity', 0) or 0
        if not prev or qty <= 0:
            return 0.0, 0.0
        pq = prev.get('quantity', 0) or 0
        if pq <= 0:
            return 0.0, 0.0
        today_pps = mv / qty                 # ILS per share (market_value basis)
        prev_pps = (prev.get('market_value', 0) or 0) / pq
        if prev_pps <= 0:
            return 0.0, 0.0
        return round(qty * (today_pps - prev_pps), 2), round((today_pps / prev_pps - 1) * 100, 2)

    # Holdings + movers, with language-resolved display name/symbol.
    holdings = []
    for p in pv['positions']:
        if (p.get('quantity', 0) or 0) <= 0:
            continue
        name, symbol = _display_name(p, lang)
        mv = p.get('market_value', 0) or 0
        cost = p.get('cost_basis', 0) or 0
        dpnl, dpct = _day_change(p, mv, p.get('daily_pnl', 0) or 0)
        holdings.append({
            'holding_id': p.get('holding_id'), 'name': name,
            # Raw enriched name/symbol fields so templates can honor display_prefs.
            # 'symbol' stays the raw tase symbol (a display_prefs value) — disp_sym reads it.
            'symbol': p.get('symbol') or symbol,
            **{k: p.get(k) for k in (
                'name_he', 'name_en', 'name_tase_he', 'name_tase_en',
                'name_yf_long', 'name_yf_short', 'symbol_en', 'ticker')},
            'security_type': p.get('security_type', 'other'),
            'quantity': p.get('quantity', 0), 'market_value': round(mv, 2),
            'cost_basis': round(cost, 2),
            'pnl': round(mv - cost, 2),
            'pnl_pct': round((mv - cost) / cost * 100, 2) if cost else 0,
            'day_pnl': round(dpnl, 2),
            'day_pct': round(dpct, 2),
            'weight': round(p.get('weight', 0) or 0, 2),
        })
    holdings.sort(key=lambda h: h['market_value'], reverse=True)

    movers = sorted([h for h in holdings], key=lambda h: h['day_pct'])
    gainers = [h for h in reversed(movers) if h['day_pct'] > 0][:3]
    # Reversed so the hardest faller renders last (at the bottom of the list).
    losers = list(reversed([h for h in movers if h['day_pct'] < 0][:3]))

    return {
        'portfolio': pv,
        'daily_pct': daily_pct,
        'realized_ytd': _realized_ytd(),
        'realized_pnl': _realized_total(),
        'series': series,
        'allocation': allocation,
        'holdings': holdings,
        'gainers': gainers,
        'losers': losers,
    }


def _drawdown(perf):
    """Decline from the most recent all-time high of the time-weighted return.

    ``path`` runs from that high to today and is empty when the portfolio is at its high.
    ``max`` is the deepest decline over the whole history.
    """
    peak, peak_i, deepest = 0.0, 0, 0.0
    for i, r in enumerate(perf):
        if r['twr'] >= peak:
            peak, peak_i = r['twr'], i
        elif peak:
            deepest = min(deepest, r['twr'] / peak - 1)
    path = [{'date': r['date'], 'value': round((r['twr'] / peak - 1) * 100, 2) if peak else 0}
            for r in perf[peak_i:]]
    current = path[-1]['value']
    return {
        'peak_date': perf[peak_i]['date'],
        'current': current,
        'max': round(deepest * 100, 2),
        'path': path if current < 0 else [],
    }


def get_analytics(lang='he'):
    """Aggregate the statistics deep-dive (Analytics page). Reuses canonical series.

    Returns summary stats + chart-ready series, or None when there is no history.
    """
    from datetime import date
    from app.analytics.series import performance_series, daily_changes, monthly_returns, gain_pct
    from app.analytics.daily_analytics import get_historical_performance, month_name

    perf = performance_series()
    if not perf:
        return None

    # Gain over net invested, the same figure as the Overview's total return. The index lines
    # beside it get the same deposits (``get_benchmark_returns``), hence ``invested``.
    ret_path = [{'date': r['date'], 'value': round(gain_pct(r), 2), 'invested': r['invested']}
                for r in perf]
    drawdown = _drawdown(perf)

    monthly = monthly_returns(perf)
    month_pcts = [m['pct'] for m in monthly]
    best_month = max(month_pcts) if month_pcts else 0
    worst_month = min(month_pcts) if month_pcts else 0

    # Average return per calendar month (all Januaries together, and so on), like the
    # weekday chart. ``months`` lists what went into each bar.
    by_calendar_month = {}
    for m in monthly:
        by_calendar_month.setdefault(int(m['month'][5:7]), []).append(m)
    month_avg = [{
        'label': month_name(num, lang),
        'pct': round(sum(m['pct'] for m in items) / len(items), 2),
        'months': [{'year': m['month'][:4], 'pct': m['pct']} for m in items],
    } for num, items in sorted(by_calendar_month.items())]

    # Win rate from canonical daily changes.
    changes = daily_changes()
    day_items = sorted(changes.items())
    wins = sum(1 for _, c in day_items if (c.get('change_pct') or 0) > 0)
    losses = sum(1 for _, c in day_items if (c.get('change_pct') or 0) < 0)
    win_rate = round(wins / (wins + losses) * 100, 1) if (wins + losses) else 0

    # Annualized time-weighted return. Extrapolating a few days to a year is
    # meaningless, so it needs at least a month of history.
    span = (date.fromisoformat(perf[-1]['date']) - date.fromisoformat(perf[0]['date'])).days
    annualized = None
    if span >= 30:
        annualized = round((perf[-1]['twr'] ** (365.0 / span) - 1) * 100, 2)

    # P&L by position: top 5 winners + bottom 5 losers (dedup when ≤10 holdings).
    ov = get_overview(lang) or {'holdings': []}
    ranked = sorted(
        [{'name': _display_name(h, lang)[0], 'symbol': _display_name(h, lang)[1],
          'pnl': h['pnl'], 'pnl_pct': h['pnl_pct']} for h in ov['holdings']],
        key=lambda x: x['pnl'], reverse=True)
    if len(ranked) > 10:
        pnl_by_pos = ranked[:5] + ranked[-5:]
    else:
        pnl_by_pos = ranked

    # Weekday performance.
    weekday = [{'label': (w['label_en'] if lang == 'en' else w['label_he']), 'pct': w['avg_pct']}
               for w in get_historical_performance().get('by_day', [])]

    # Allocation over time, recolored to the Comet type palette (matches the donut).
    alloc_history = get_allocation_history()

    return {
        'summary': {
            'total_return_pct': round(gain_pct(perf[-1]), 2),
            'annualized': annualized,
            'best_month': best_month,
            'worst_month': worst_month,
            'max_drawdown': drawdown['max'],
            'win_rate': win_rate,
        },
        'return_path': ret_path,
        'drawdown': drawdown,
        'monthly': month_avg,
        'pnl_by_pos': pnl_by_pos,
        'weekday': weekday,
        'alloc_history': alloc_history,
        'treemap': ov['holdings'],
        'date_range': {'start': perf[0]['date'], 'end': perf[-1]['date']},
    }


def get_pnl_summary():
    """Get comprehensive P&L summary."""
    portfolio = get_portfolio_value()
    snap = get_latest_snapshot()
    deposits = get_total_deposits()
    withdrawals = get_total_withdrawals()
    if not snap:
        return {
            'total_deposits': deposits,
            'total_withdrawals': withdrawals,
            'total_dividends': get_total_dividends(),
        }

    return {
        'total_value': snap['total_market_value'],
        'total_cost': snap['total_cost_basis'],
        'unrealized_pnl': snap['total_unrealized_pnl'],
        'unrealized_pnl_pct': snap['total_unrealized_pnl_pct'],
        'realized_pnl': snap.get('total_realized_pnl', 0),
        'total_deposits': deposits,
        'total_withdrawals': withdrawals,
        'net_invested': deposits - withdrawals,
        'total_dividends': get_total_dividends(),
        'total_return': portfolio['unrealized_pnl'] if portfolio else 0,
    }


def get_allocation_history():
    """Return per-date security-type market value breakdown for stacked area chart.

    Built from the canonical per-day position source so the type values sum to the
    snapshot's market value (and match the by-type daily chart).

    Returns list of {date, stock, mutual_fund, etf, bond, other} dicts.
    """
    from app.analytics.series import daily_positions_by_type

    result = []
    for row in daily_positions_by_type():
        v = row['value']
        result.append({
            'date': row['date'],
            'stock': v['stock'],
            'mutual_fund': v['mutual_fund'],
            'etf': v['etf'],
            'bond': v['bond'],
            'other': v['other'],
        })

    return result
