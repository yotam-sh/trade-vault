"""The canonical performance series: money invested, gain, time-weighted return, drawdown."""

import pytest

from app.connection import get_db
from app.settings import init_default_settings
from app.holdings import add_holding
from app.snapshots import create_snapshot
from app.transactions import add_buy, add_sell, add_deposit, add_withdrawal, add_dividend
from app.analytics.series import performance_series, monthly_returns, daily_changes, gain_pct, annualized_return
from app.analytics.portfolio_analytics import get_analytics


@pytest.fixture
def hid():
    get_db(); init_default_settings()
    return add_holding(tase_id=1, tase_symbol='S', name_he='מניה', security_type='stock',
                       currency='ILS', ticker='S.TA')


def _snap(hid, date, shares, price, cost=None):
    value = shares * price
    positions = [{'holding_id': hid, 'ticker': 'S.TA', 'quantity': shares, 'market_value': value,
                  'cost_basis': value if cost is None else cost, 'daily_pnl': 0, 'weight': 100}]
    create_snapshot(date, total_market_value=value, total_cost_basis=positions[0]['cost_basis'],
                    total_daily_pnl=0, positions=positions if shares else [])


def _history(hid, prices, start_shares=10):
    """Buy 10 shares at the first price, then one snapshot per (date, price)."""
    dates = list(prices)
    add_buy('S.TA', hid, dates[0], start_shares, prices[dates[0]])
    for d in dates:
        _snap(hid, d, start_shares, prices[d])


def test_trades_at_market_price_do_not_change_gain(hid):
    add_buy('S.TA', hid, '2026-03-02', 10, 100)
    _snap(hid, '2026-03-02', 10, 100)
    add_buy('S.TA', hid, '2026-03-03', 10, 100)
    _snap(hid, '2026-03-03', 20, 100)
    add_sell('S.TA', hid, '2026-03-04', 15, 100)
    _snap(hid, '2026-03-04', 5, 100)
    perf = performance_series()
    assert [r['capital'] for r in perf] == [1000, 2000, 500]
    assert [r['gain'] for r in perf] == [0, 0, 0]
    assert [r['twr'] for r in perf] == [1, 1, 1]


def test_deposits_and_withdrawals_move_only_net_invested(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-03': 110})
    before = performance_series()
    add_deposit('2026-03-01', 5000)
    add_deposit('2026-03-03', 99999)
    add_withdrawal('2026-03-03', 5)
    after = performance_series()
    assert [r.pop('invested') for r in after] == [5000, 104994]
    assert [r.pop('total') for r in after] == [5000, 105094]
    for r in before:
        r.pop('invested'), r.pop('total')
    assert after == before


def test_sales_and_dividends_do_not_lower_net_invested(hid):
    add_deposit('2026-03-01', 1500)
    add_buy('S.TA', hid, '2026-03-02', 10, 100)
    _snap(hid, '2026-03-02', 10, 100)
    add_sell('S.TA', hid, '2026-03-03', 5, 120)
    _snap(hid, '2026-03-03', 5, 120)
    add_dividend('2026-03-04', 40, holding_id=hid, tax=10)
    _snap(hid, '2026-03-04', 5, 120)
    perf = performance_series()
    assert [r['invested'] for r in perf] == [1500, 1500, 1500]
    assert [r['gain'] for r in perf] == [0, 200, 230]
    assert gain_pct(perf[-1]) == pytest.approx(230 / 1500 * 100)
    # The chart line follows the gain; the securities' own value halves with the sale.
    assert [r['total'] for r in perf] == [1500, 1700, 1730]
    assert [r['value'] for r in perf] == [1000, 600, 600]


def test_net_invested_without_recorded_deposits(hid):
    """Only trades on record: a sale and a purchase paid for by it leave the figure alone."""
    add_buy('S.TA', hid, '2026-03-02', 10, 100)
    _snap(hid, '2026-03-02', 10, 100)
    add_sell('S.TA', hid, '2026-03-03', 5, 100)
    _snap(hid, '2026-03-03', 5, 100)
    add_buy('S.TA', hid, '2026-03-04', 5, 100)
    _snap(hid, '2026-03-04', 10, 100)
    add_buy('S.TA', hid, '2026-03-05', 3, 100)
    _snap(hid, '2026-03-05', 13, 100)
    assert [r['invested'] for r in performance_series()] == [1000, 1000, 1000, 1300]


def test_deposit_after_the_latest_snapshot_shows_in_the_current_total(hid):
    from app.analytics.portfolio_analytics import get_portfolio_value
    from app.analytics.monthly_summary import get_transaction_summary
    add_deposit('2026-03-01', 1000)
    _history(hid, {'2026-03-02': 100})
    add_deposit('2026-03-09', 500)
    add_withdrawal('2026-03-10', 200)
    assert get_portfolio_value()['net_invested'] == 1300
    assert get_transaction_summary()['net_invested'] == 1300


def test_costs_and_dividends_count(hid):
    add_buy('S.TA', hid, '2026-03-02', 10, 100, commission=5)
    _snap(hid, '2026-03-02', 10, 100)
    add_dividend('2026-03-03', 40, holding_id=hid, tax=10)
    _snap(hid, '2026-03-03', 10, 100)
    perf = performance_series()
    assert [r['capital'] for r in perf] == [1005, 975]
    assert perf[-1]['gain'] == 25            # +30 net dividend − 5 commission


def test_selling_with_profit_keeps_the_profit(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-03': 150})
    add_sell('S.TA', hid, '2026-03-04', 10, 150)
    _snap(hid, '2026-03-04', 0, 150)
    last = performance_series()[-1]
    assert last['value'] == 0 and last['gain'] == 500
    assert last['capital'] == -500           # more came back than went in …
    assert last['invested'] == 1000          # … but nothing was withdrawn
    assert gain_pct(last) == pytest.approx(50)


def test_time_weighted_return_ignores_added_money(hid):
    add_buy('S.TA', hid, '2026-03-02', 10, 100)
    _snap(hid, '2026-03-02', 10, 100)
    _snap(hid, '2026-03-03', 10, 110)                    # +10%
    add_buy('S.TA', hid, '2026-03-04', 90, 110)
    _snap(hid, '2026-03-04', 100, 110)                   # ten times the money, no move
    _snap(hid, '2026-03-05', 100, 99)                    # −10%
    assert performance_series()[-1]['twr'] == pytest.approx(1.1 * 0.9)


def test_backdated_trade_does_not_fake_a_loss(hid):
    """A trade entered today for last week isn't in last week's snapshots. It must count
    from the snapshot that shows the shares, not read as money lost in between."""
    _history(hid, {'2026-03-02': 100, '2026-03-03': 100})
    add_buy('S.TA', hid, '2026-03-03', 5, 100)
    _snap(hid, '2026-03-04', 15, 100)
    assert [r['gain'] for r in performance_series()] == [0, 0, 0]


def test_opening_position_without_a_buy_enters_at_cost(hid):
    _snap(hid, '2026-03-02', 10, 120, cost=1000)
    perf = performance_series()
    assert perf[0]['invested'] == perf[0]['capital'] == 1000 and perf[0]['gain'] == 200


def test_snapshot_with_nan_value_is_skipped(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-04': 110})
    _snap(hid, '2026-03-03', 10, float('nan'))
    assert [r['date'] for r in performance_series()] == ['2026-03-02', '2026-03-04']
    assert daily_changes()['2026-03-04']['daily_pnl'] == 100


def test_month_is_measured_from_the_previous_month_end(hid):
    """The first trading day of a month belongs to that month."""
    _history(hid, {'2026-01-05': 100, '2026-01-30': 110, '2026-02-02': 121, '2026-02-27': 121})
    assert monthly_returns() == [{'month': '2026-01', 'pct': 10.0}, {'month': '2026-02', 'pct': 10.0}]


def test_monthly_chart_averages_by_calendar_month(hid):
    _history(hid, {'2024-12-31': 100, '2025-01-31': 110, '2025-02-28': 110,
                   '2025-12-31': 110, '2026-01-30': 132})
    monthly = get_analytics('en')['monthly']
    assert [m['label'] for m in monthly] == ['January', 'February', 'December']
    assert monthly[0]['pct'] == 15.0          # (10% + 20%) / 2
    assert monthly[0]['months'] == [{'year': '2025', 'pct': 10.0}, {'year': '2026', 'pct': 20.0}]
    assert get_analytics('he')['monthly'][0]['label'] == 'ינואר'


def test_drawdown_starts_at_the_last_peak(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-03': 50, '2026-03-04': 120,
                   '2026-03-05': 108, '2026-03-06': 114})
    dd = get_analytics('en')['drawdown']
    assert dd['peak_date'] == '2026-03-04'
    assert [(p['date'], p['value']) for p in dd['path']] == [
        ('2026-03-04', 0.0), ('2026-03-05', -10.0), ('2026-03-06', -5.0)]
    assert dd['current'] == -5.0
    assert dd['max'] == -50.0                 # the older, deeper fall stays in the summary


def test_no_drawdown_path_at_a_new_high(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-03': 90, '2026-03-04': 130})
    dd = get_analytics('en')['drawdown']
    assert dd['path'] == [] and dd['current'] == 0


def test_annualized_needs_a_month_of_history(hid):
    _history(hid, {'2026-03-02': 100, '2026-03-04': 110})
    assert get_analytics('en')['summary']['annualized'] is None


def _row(date, invested, total):
    return {'date': date, 'invested': invested, 'total': total}


def test_annualized_counts_each_deposit_from_its_day():
    # A year at +20%: 1000 from the start and 1000 that came half-way.
    total = 1000 * 1.2 + 1000 * 1.2 ** (182 / 365)
    perf = [_row('2026-01-01', 1000, 1000), _row('2026-07-03', 2000, 2100), _row('2027-01-01', 2000, total)]
    assert annualized_return(perf) == pytest.approx(20)
    # A large deposit on the last day changes the gain % but not the yearly rate.
    perf.append(_row('2027-01-01', 52000, total + 50000))
    assert annualized_return(perf) == pytest.approx(20)


def test_annualized_with_a_loss_a_withdrawal_or_no_gain():
    assert annualized_return([_row('2026-01-01', 1000, 1000), _row('2027-01-01', 1000, 700)]) == pytest.approx(-30)
    # 500 of 1000 taken out after half a year at +10% a year.
    left = 1000 * 1.1 - 500 * 1.1 ** (184 / 365)
    assert annualized_return([_row('2026-01-01', 1000, 1000), _row('2026-07-01', 500, 548),
                              _row('2027-01-01', 500, left)]) == pytest.approx(10)
    assert annualized_return([_row('2026-01-01', 1000, 1000), _row('2027-01-01', 1000, 1000)]) == 0
    assert annualized_return([_row('2026-01-01', 1000, 1000), _row('2027-01-01', 1000, 0)]) is None


def test_potential_tax_uses_open_positions_only(hid):
    from app.analytics.tax_calculator import compute_potential_tax
    _history(hid, {'2026-03-02': 100})
    add_sell('S.TA', hid, '2026-03-03', 5, 200)          # 500 profit, already realized
    _snap(hid, '2026-03-03', 5, 200, cost=500)
    tax = compute_potential_tax()
    assert tax == {'unrealized_pnl': 500, 'potential_tax': 125.0}


def test_benchmarks_never_wait_for_the_network(monkeypatch):
    from app import background
    from app.analytics import benchmark_analytics as bm
    get_db(); init_default_settings()
    jobs, fetched = [], []
    monkeypatch.setattr(background, 'run_once', lambda key, func: jobs.append(func) or True)

    def fake_fetch(symbol, start, end):
        fetched.append(symbol)
        return {} if symbol == '^KS200' else {'2026-03-02': 100.0, '2026-03-04': 110.0}

    monkeypatch.setattr(bm, '_fetch_history', fake_fetch)
    rows = [{'date': d, 'invested': 1000} for d in ('2026-03-02', '2026-03-03', '2026-03-05')]
    assert bm.get_benchmark_returns(rows)['series']['sp500'] == [None, None, None]
    assert fetched == [] and len(jobs) == 1

    jobs.pop()()                                         # the background refresh
    series = bm.get_benchmark_returns(rows)['series']
    assert series['sp500'] == [0.0, 0.0, 10.0]
    assert series['kospi200'] == [None, None, None]
    assert jobs == []                                    # fresh, and the failure isn't retried yet


def test_index_line_gets_the_same_deposits():
    from app.analytics.benchmark_analytics import _return_on_invested as ret
    # 1000 buys 10 units, 1000 more at 125 buys 8: 18 units at 150 = 2700 on 2000.
    assert ret([100, 125, 150], [1000, 2000, 2000]) == [0, 12.5, 35]
    assert ret([100, 200, 200], [1000, 500, 0]) == [0, 200, None]    # 500 out sells 2.5 units
    assert ret([None, 100, 110], [1000, 1000, 1000]) == [None, 0, 10]


def test_cumulative_return_matches_the_overview(hid):
    from app.analytics.portfolio_analytics import get_overview
    add_deposit('2026-03-01', 1000)
    _history(hid, {'2026-03-02': 100, '2026-03-03': 120})
    add_deposit('2026-03-04', 1000)
    _snap(hid, '2026-03-04', 10, 120)
    a = get_analytics('en')
    assert [r['value'] for r in a['return_path']] == [0, 20, 10]
    assert a['return_path'][-1]['value'] == a['summary']['total_return_pct'] \
        == get_overview('en')['portfolio']['unrealized_pnl_pct']


def test_company_info_of_another_company_is_ignored(hid, monkeypatch):
    from app.holdings import get_holding
    from app.settings import set_setting
    from app.utils import translation_service as ts
    from app.yfinance_cache import get_company_info, get_yfinance_cache, upsert_yfinance_cache
    set_setting('yfinance_map', {'1': 'S.TA'})
    upsert_yfinance_cache(hid, {'symbol': 'AXTI', 'description': 'wrong', 'description_he': 'שגוי',
                                'info_fetched_at': '2999-01-01'})
    assert get_company_info(hid, 'S.TA') == {}
    monkeypatch.setattr(ts, 'fetch_rich_info_from_yfinance',
                        lambda s: {'symbol': s, 'description': 'right', 'info_fetched_at': '2999-01-01'})
    ts.ensure_yfinance_info_cached(get_holding(hid))
    stored = get_yfinance_cache(hid)
    assert stored['description'] == 'right' and 'description_he' not in stored


def test_deleting_a_withdrawal_from_activity_restores_net_invested(hid, monkeypatch):
    import server
    from app.transactions import list_transactions
    monkeypatch.delenv('TOTP_SECRET', raising=False)
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    monkeypatch.setitem(server.app.config, 'WTF_CSRF_ENABLED', False)
    add_deposit('2026-03-01', 1000)
    _history(hid, {'2026-03-02': 100, '2026-03-03': 100})
    add_withdrawal('2026-03-03', 200)
    assert performance_series()[-1]['invested'] == 800
    trades = [t for t in list_transactions() if t['type'] == 'buy']
    wid = list_transactions(type_='withdrawal')[0].doc_id

    client = server.app.test_client()
    page = client.get('/activity').get_data(as_text=True)
    assert f'data-act-id="{wid}"' in page
    assert page.count('data-price-input>') == 1          # only the trade has a price to edit
    assert client.post(f'/api/transactions/{wid}/delete').get_json() == {'success': True}
    assert performance_series()[-1]['invested'] == 1000
    assert [t for t in list_transactions() if t['type'] == 'buy'] == trades
    assert client.post(f'/api/transactions/{wid}/delete').status_code == 404
