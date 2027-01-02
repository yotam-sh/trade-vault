"""Quick-Add: buying a security the portfolio has never held, found on Yahoo Finance."""

import pytest

import server
from app import manual_portfolio, portfolios
from app.connection import get_db, using_portfolio
from app.holdings import list_holdings
from app.settings import init_default_settings
from app.transactions import list_transactions

LISTINGS = {'PLTR': {'currency': 'USD', 'type': 'EQUITY'}, 'VOO': {'currency': 'USD', 'type': 'ETF'},
            'VOD.L': {'currency': 'GBp', 'type': 'EQUITY'}, 'ES=F': {'currency': 'USD', 'type': 'FUTURE'},
            'SAP.DE': {'currency': 'EUR', 'type': 'EQUITY'}}


@pytest.fixture
def book(monkeypatch):
    """(client, portfolio id) factory for a new portfolio in the given currency."""
    monkeypatch.delenv('TOTP_SECRET', raising=False)
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    monkeypatch.setitem(server.app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(server, '_spawn_chart_warm', lambda: None)
    monkeypatch.setattr(manual_portfolio, '_yahoo_listing', LISTINGS.get)
    get_db(); init_default_settings()

    def make(currency='USD'):
        pid = portfolios.create_portfolio('Test', currency)
        client = server.app.test_client()
        with client.session_transaction() as s:
            s['portfolio_id'] = pid
        client.set_cookie('lang', 'en')
        return client, pid
    return make


def _buy(client, **fields):
    return client.post('/api/quick-add', json={
        'kind': 'buy', 'date': '2026-12-01', 'shares': 3, 'price': 100, **fields})


def test_buying_a_new_symbol_adds_the_security_once(book):
    client, pid = book()
    assert _buy(client, symbol='pltr', name='Palantir <b>').get_json()['ok']
    assert _buy(client, symbol='PLTR', name='Palantir').get_json()['ok']
    assert _buy(client, symbol='VOO', name='Vanguard S&P 500').get_json()['ok']
    with using_portfolio(pid):
        held = {h['ticker']: h for h in list_holdings()}
        assert set(held) == {'PLTR', 'VOO'}
        assert held['PLTR']['name_en'] == 'Palantir b' and held['PLTR']['currency'] == 'USD'
        assert held['PLTR']['is_active'] and held['VOO']['security_type'] == 'etf'
        assert [t['shares'] for t in list_transactions(type_='buy')] == [3, 3, 3]
    lookup = {h['symbol'] for h in client.get('/api/holdings-lookup').get_json()}
    assert lookup == {'PLTR', 'VOO'}


@pytest.mark.parametrize('fields, message', [
    ({'symbol': 'NOPE'}, "Couldn't verify NOPE"),
    ({'symbol': 'ES=F'}, "Couldn't verify ES=F"),
    ({'symbol': 'VOD.L'}, 'VOD.L trades in GBp, but this portfolio is in USD'),
    ({'symbol': 'PLTR', 'shares': 0}, 'Enter shares, price and date'),
    ({'symbol': 'PLTR', 'price': ''}, 'Enter shares, price and date'),
    ({'symbol': 'PLTR', 'kind': 'sell'}, 'Pick a symbol'),
    ({}, 'Pick a symbol'),
])
def test_a_refused_trade_leaves_nothing_behind(book, fields, message):
    client, pid = book()
    r = _buy(client, **fields)
    assert r.status_code == 400 and message in r.get_json()['error']
    with using_portfolio(pid):
        assert list_holdings() == [] and list_transactions() == []


def test_other_currencies_work(book):
    client, _pid = book('EUR')
    assert _buy(client, symbol='SAP.DE', name='SAP').get_json()['ok']


def test_ils_portfolio_takes_new_securities_from_its_files(book, monkeypatch):
    client, _pid = book('ILS')
    monkeypatch.setattr(manual_portfolio, '_yahoo_search', lambda q: pytest.fail('searched Yahoo'))
    assert client.get('/api/quick-add/search?q=teva').get_json() == []
    assert _buy(client, symbol='TEVA.TA').status_code == 400
    assert 'data-search-new' not in client.get('/').get_data(as_text=True)


def test_search_lists_only_what_can_be_held(book, monkeypatch):
    client, _pid = book()
    monkeypatch.setattr(manual_portfolio, '_yahoo_search', lambda q: [
        {'symbol': 'PLTR', 'quoteType': 'EQUITY', 'longname': 'Palantir', 'exchDisp': 'NASDAQ'},
        {'symbol': 'SPLTR=F', 'quoteType': 'FUTURE'}, {'quoteType': 'EQUITY'}])
    assert client.get('/api/quick-add/search?q=pal').get_json() == [
        {'symbol': 'PLTR', 'name': 'Palantir', 'exchange': 'NASDAQ'}]
    assert 'data-search-new' in client.get('/').get_data(as_text=True)

    def offline(q):
        raise OSError('offline')
    monkeypatch.setattr(manual_portfolio, '_yahoo_search', offline)
    assert client.get('/api/quick-add/search?q=pal').get_json() == []
