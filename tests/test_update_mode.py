"""Each portfolio updates automatically from Yahoo Finance or only by hand."""

import pytest

import server
from app import backfill, background, manual_portfolio, portfolios, scheduler
from app.connection import get_db, using_portfolio
from app.imports import create_import
from app.settings import init_default_settings
from app.snapshots import create_snapshot, list_snapshots


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv('TOTP_SECRET', raising=False)
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    monkeypatch.setitem(server.app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(server, '_spawn_chart_warm', lambda: None)
    monkeypatch.setattr(backfill, '_last_try', {})
    get_db(); init_default_settings()
    c = server.app.test_client()
    c.set_cookie('lang', 'en')
    return c


@pytest.fixture
def jobs(monkeypatch):
    """Background jobs, collected instead of started."""
    started = {}
    monkeypatch.setattr(background, 'run_once', lambda key, func: started.setdefault(key, func) is func)
    return started


def _import_day(pid, date, status='success'):
    with using_portfolio(pid):
        create_import('f.csv', 'f.csv', date + status, date, 'daily_portfolio', status=status)


def test_mode_without_a_choice_follows_the_imports(client):
    plain, fed, failed = (portfolios.create_portfolio(n, 'USD') for n in ('A', 'B', 'C'))
    _import_day(fed, '2026-12-01')
    _import_day(failed, '2026-12-01', status='failed')
    assert [portfolios.get_update_mode(p) for p in (plain, fed, failed)] == ['auto', 'manual', 'auto']
    assert portfolios.set_update_mode(fed, 'auto') and portfolios.get_update_mode(fed) == 'auto'
    assert portfolios.set_update_mode(plain, 'manual') and portfolios.get_update_mode(plain) == 'manual'
    assert not portfolios.set_update_mode(plain, 'nonsense')


def test_ils_portfolio_is_always_manual(client):
    pid = portfolios.create_portfolio('Shekels', 'ILS')
    assert not portfolios.set_update_mode(pid, 'auto')
    assert portfolios.get_update_mode(pid) == 'manual'
    usd = portfolios.create_portfolio('Dollars', 'USD')
    portfolios.set_update_mode(usd, 'auto')
    portfolios.set_currency(usd, 'ILS')
    assert portfolios.get_update_mode(usd) == 'manual'


def test_choosing_the_mode_on_the_portfolios_page(client, jobs):
    client.post('/portfolio/new', data={'name': 'By hand', 'currency': 'USD', 'updates': 'manual'})
    pid = portfolios.list_portfolios()[-1]['id']
    assert portfolios.get_update_mode(pid) == 'manual'
    client.post('/portfolio/updates', data={'portfolio_id': pid, 'updates': 'auto'})
    assert portfolios.get_update_mode(pid) == 'auto'
    page = client.get('/settings/portfolios').get_data(as_text=True)
    assert 'Automatic (Yahoo)' in page and 'Manual (IBI files)' in page


def test_daily_close_runs_only_for_automatic_portfolios(client, monkeypatch):
    from datetime import date
    from app.connection import current_portfolio_id
    from app.utils import trading_calendar
    auto, manual, fed_today = (portfolios.create_portfolio(n, 'USD') for n in ('A', 'M', 'F'))
    portfolios.set_update_mode(manual, 'manual')
    _import_day(fed_today, date.today().isoformat())
    portfolios.set_update_mode(fed_today, 'auto')
    priced = []
    monkeypatch.setattr(trading_calendar, 'is_us_non_trading_day', lambda d: False)
    monkeypatch.setattr(manual_portfolio, 'refresh_prices_and_snapshot',
                        lambda prefer_session=None: priced.append(current_portfolio_id()))
    scheduler._run_daily_close()
    assert priced == [auto]


def test_opening_the_overview_fills_gaps_once(client, jobs, monkeypatch):
    pid = portfolios.create_portfolio('A', 'USD')
    with client.session_transaction() as s:
        s['portfolio_id'] = pid
    client.get('/')
    assert jobs == {}                                   # nothing held yet
    with using_portfolio(pid):
        create_snapshot('2020-01-02', total_market_value=1, total_cost_basis=1,
                        total_daily_pnl=0, positions=[])
    portfolios.set_update_mode(pid, 'manual')
    client.get('/')
    assert jobs == {}
    portfolios.set_update_mode(pid, 'auto')
    client.get('/')
    assert list(jobs) == [f'auto-update:{pid}']
    jobs.clear()
    client.get('/')
    assert jobs == {}                                   # no retry on every page view


def test_trade_rebuilds_history_but_keeps_imported_days(client, jobs, monkeypatch):
    from app.utils import translation_service as ts
    pid = portfolios.create_portfolio('A', 'USD')
    _import_day(pid, '2026-06-02')
    portfolios.set_update_mode(pid, 'auto')
    with client.session_transaction() as s:
        s['portfolio_id'] = pid
    with using_portfolio(pid):
        create_snapshot('2026-06-02', total_market_value=777, total_cost_basis=1,
                        total_daily_pnl=0, positions=[])
    monkeypatch.setattr(manual_portfolio, '_yahoo_listing', lambda s: {'currency': 'USD', 'type': 'EQUITY'})
    monkeypatch.setattr(ts, 'get_yfinance_history', lambda s: [
        {'date': f'2026-06-0{d}', 'close': 10 + d} for d in (1, 2, 3)])
    monkeypatch.setattr(manual_portfolio, 'refresh_prices_and_snapshot', lambda: None)
    r = client.post('/api/quick-add', json={'kind': 'buy', 'symbol': 'X', 'date': '2026-06-01',
                                            'shares': 2, 'price': 10})
    assert r.get_json()['ok']
    with using_portfolio(pid):
        jobs[f'after-trade:{pid}']()
        values = {s['date']: s['total_market_value'] for s in list_snapshots()}
    assert (values['2026-06-01'], values['2026-06-02'], values['2026-06-03']) == (22, 777, 26)


def test_ils_portfolio_is_never_priced_from_yahoo(client, monkeypatch):
    """Yahoo quotes TASE prices in agorot: refreshing used to multiply the value by 100."""
    monkeypatch.setattr(manual_portfolio, 'refresh_prices_and_snapshot', lambda: pytest.fail('refreshed'))
    page = client.post('/portfolio/refresh-prices', follow_redirects=True).get_data(as_text=True)
    assert 'updated from IBI files' in page
    assert 'action="/portfolio/refresh-prices"' not in page
    r = client.post('/maintenance/rebuild-history', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.get_json() == {'started': False, 'reason': 'prices_from_files'}
