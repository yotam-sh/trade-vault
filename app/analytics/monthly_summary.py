"""Monthly summary computation and transaction log views."""

import calendar
from datetime import date
from app.transactions import list_transactions, get_total_deposits, get_total_withdrawals, get_total_dividends
from app.utils.trading_calendar import active_non_trading_day_fn


def _count_trading_days(year, month):
    """Count trading days in a month for the active portfolio's market calendar."""
    not_trading = active_non_trading_day_fn()
    _, num_days = calendar.monthrange(year, month)
    return sum(
        1 for day in range(1, num_days + 1)
        if not not_trading(f'{year}-{month:02d}-{day:02d}')
    )


def _compute_monthly_summaries():
    """Compute monthly summaries on-the-fly from the canonical performance series.

    ``cost_change_*`` is the total return on the money invested in securities up to
    month-end; ``monthly_standalone_pct`` is that month's own (time-weighted) return.
    Months with incomplete trading-day coverage are flagged.
    """
    from app.analytics.series import performance_series, gain_pct, monthly_returns

    perf = performance_series()
    if not perf:
        return []

    by_month = {}
    for row in perf:
        by_month.setdefault(row['date'][:7], []).append(row)

    result = []
    for ret in monthly_returns(perf):
        month_key = ret['month']
        rows = by_month[month_key]
        last = rows[-1]

        # Trading day completeness
        year, month = int(month_key[:4]), int(month_key[5:7])
        expected = _count_trading_days(year, month)
        actual = len(rows)

        today = date.today()
        is_current_month = (year == today.year and month == today.month)
        is_partial = is_current_month or (actual < expected * 0.8)

        result.append({
            'date': last['date'],
            'balance': last['value'],
            'cost_change_ils': last['gain'],
            'cost_change_pct': gain_pct(last) / 100,
            'monthly_standalone_pct': ret['pct'] / 100,
            'is_partial': is_partial,
            'trading_days': actual,
            'expected_days': expected,
        })

    return result


def get_transaction_log():
    """View 1: Transaction log (כללי) - deposits + computed month-end summaries.

    Deposits come from the transactions table.
    Monthly summaries are computed on-the-fly from portfolio snapshots.
    """
    all_txns = list_transactions()
    log = []

    for txn in all_txns:
        # Skip stored month_summary records — we compute these now
        if txn['type'] == 'month_summary':
            continue

        entry = {
            'date': txn['date'],
            'action': txn['type'],
            'amount': txn['total_amount'],
            'notes': txn.get('notes', ''),
        }

        entry['balance'] = None
        entry['cost_change_pct'] = txn.get('cost_change_pct')
        entry['cost_change_ils'] = txn.get('cost_change_ils')

        if txn['type'] == 'deposit':
            entry['action_key'] = 'action_deposit'
            if txn.get('notes') and '250' in str(txn.get('notes', '')):
                entry['action_key'] = 'action_initial_transfer'
        elif txn['type'] == 'withdrawal':
            entry['action_key'] = 'action_withdrawal'
        elif txn['type'] == 'dividend':
            entry['action_key'] = 'action_dividend'
            entry['ticker'] = txn.get('ticker') or ''
            entry['tax'] = txn.get('tax') or 0
        else:
            entry['action_key'] = txn['type']

        log.append(entry)

    # Inject computed monthly summaries
    for ms in _compute_monthly_summaries():
        log.append({
            'date': ms['date'],
            'action': 'month_summary',
            'action_key': 'action_month_summary',
            'amount': None,
            'balance': ms['balance'],
            'cost_change_pct': ms['cost_change_pct'],
            'cost_change_ils': ms['cost_change_ils'],
            'notes': '',
            'is_partial': ms['is_partial'],
            'trading_days': ms['trading_days'],
            'expected_days': ms['expected_days'],
        })

    log.sort(key=lambda e: e['date'])
    return log


def get_monthly_chart_data():
    """Return monthly summaries for charting (portfolio value + return % over time)."""
    return _compute_monthly_summaries()


def get_transaction_summary():
    """Right-panel aggregate metrics for transactions view.

    Computed entirely from live DB data — no dependency on IBI.xlsx imports.
    """
    total_deposits = get_total_deposits()
    total_withdrawals = get_total_withdrawals()
    from app.analytics.portfolio_analytics import get_portfolio_value
    portfolio = get_portfolio_value() or {}

    return {
        'total_deposits': total_deposits,
        'total_withdrawals': total_withdrawals,
        'total_dividends': get_total_dividends(),
        'net_invested': portfolio.get('total_cost', 0),
        'cost_change_ils': portfolio.get('unrealized_pnl', 0),
        'cost_change_pct': portfolio.get('unrealized_pnl_pct', 0) / 100,
    }
