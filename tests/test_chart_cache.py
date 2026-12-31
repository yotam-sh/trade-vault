"""Page cache: exact invalidation on writes, memoization, nothing persisted."""

from app.connection import get_db, get_table, CHART_CACHE
from app.settings import init_default_settings
from app.holdings import add_holding
from app.snapshots import create_snapshot
from app.analytics.chart_cache import data_version, cached


def _snap(date, mv=5000):
    create_snapshot(date, total_market_value=mv, total_cost_basis=4000,
                    total_daily_pnl=0, positions=[], total_deposits=4000,
                    total_withdrawals=0)


def _seed():
    get_db(); init_default_settings()
    add_holding(tase_id=10, tase_symbol='נ', name_he='נקסטקום',
                security_type='stock', currency='ILS', ticker='NXTM.TA')
    _snap('2026-02-02')


def test_data_version_changes_when_data_changes():
    _seed()
    v1 = data_version()
    _snap('2026-02-03')          # new snapshot → count + latest date change
    v2 = data_version()
    assert v1 != v2


def test_cached_memoizes_until_version_changes():
    _seed()
    calls = {'n': 0}

    def builder():
        calls['n'] += 1
        return [{'value': calls['n']}]

    first = cached('t', builder)
    second = cached('t', builder)               # served from cache, builder NOT re-run
    assert calls['n'] == 1
    assert first == second == [{'value': 1}]

    _snap('2026-02-03')                          # version changes → recompute
    third = cached('t', builder)
    assert calls['n'] == 2
    assert third == [{'value': 2}]


def test_cached_payload_matches_fresh_compute():
    _seed()
    fresh = sorted([3, 1, 2])
    assert cached('sortlist', lambda: sorted([3, 1, 2])) == fresh


def test_any_write_invalidates():
    """Edits that change neither row counts nor the latest value still refresh the cache."""
    _seed()
    from app.holdings import list_holdings, update_holding
    assert cached('name', lambda: list_holdings()[0]['name_he']) == 'נקסטקום'
    update_holding(list_holdings()[0].doc_id, name_he='שם חדש')
    assert cached('name', lambda: list_holdings()[0]['name_he']) == 'שם חדש'


def test_cache_is_not_written_to_the_database():
    _seed()
    before = data_version()
    cached('a', lambda: [1])
    assert data_version() == before
    assert len(get_table(CHART_CACHE)) == 0


def test_payload_built_during_a_change_is_not_reused():
    """If data changes while a payload is being built, the next request rebuilds it."""
    _seed()

    def builder():
        _snap('2026-02-03')
        return 'old'

    assert cached('racy', builder) == 'old'
    assert cached('racy', lambda: 'new') == 'new'
