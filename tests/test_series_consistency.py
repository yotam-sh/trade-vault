"""Charts that read the same data now pull it the same way (single source)."""

from app.connection import get_db
from app.settings import init_default_settings
from app.holdings import add_holding
from app.snapshots import create_snapshot
from app.analytics.portfolio_analytics import get_allocation_history
from app.analytics.daily_analytics import get_daily_type_chart_data, get_daily_summary


def _seed():
    get_db(); init_default_settings()
    s_id = add_holding(tase_id=1, tase_symbol='S', name_he='מניה', security_type='stock',
                       currency='ILS', ticker='S.TA')
    e_id = add_holding(tase_id=2, tase_symbol='E', name_he='סל', security_type='etf',
                       currency='ILS', ticker='E.TA')
    positions = [
        {'holding_id': s_id, 'ticker': 'S.TA', 'quantity': 10, 'market_value': 6000,
         'cost_basis': 5000, 'daily_pnl': 100, 'weight': 0},
        {'holding_id': e_id, 'ticker': 'E.TA', 'quantity': 20, 'market_value': 4000,
         'cost_basis': 4200, 'daily_pnl': -50, 'weight': 0},
    ]
    create_snapshot('2026-02-02', total_market_value=10000, total_cost_basis=9200,
                    total_daily_pnl=50, positions=positions,
                    total_deposits=8000, total_withdrawals=0)


def test_allocation_and_bytype_and_snapshot_totals_agree():
    _seed()
    alloc = get_allocation_history()[0]
    bytype = get_daily_type_chart_data()[0]

    # By-type total_value == snapshot market value == sum of allocation type bands.
    assert bytype['total_value'] == 10000
    assert alloc['stock'] + alloc['etf'] + alloc['mutual_fund'] + alloc['bond'] + alloc['other'] == 10000

    # Allocation value bands come from the same positions as the by-type change bands.
    assert alloc['stock'] == 6000 and alloc['etf'] == 4000
    assert bytype['stock'] == 100 and bytype['etf'] == -50


def test_daily_summary_change_pct_uses_canonical_basis():
    _seed()
    # First snapshot has no prior close -> morning = mv - pnl = 9950; pct = 50/9950.
    row = get_daily_summary()[0]
    assert row['morning_value'] == 9950
    assert row['change_pct'] == round(50 / 9950 * 100, 2)


def test_overview_holdings_carry_raw_name_fields():
    """get_overview holdings must keep the raw enriched name/symbol fields so templates
    can honor display_prefs (the per-context name-source preference)."""
    _seed()
    from app.analytics.portfolio_analytics import get_overview
    h = get_overview('he')['holdings'][0]
    for k in ('name_he', 'name_en', 'name_tase_he', 'name_tase_en', 'symbol', 'symbol_en', 'ticker', 'security_type'):
        assert k in h, f'missing raw field {k}'


def test_overview_has_no_cash():
    """The portfolio is the securities only: its value and allocation agree and hold no
    uninvested deposits. Only the chart's line (net invested + gain) includes them."""
    _seed()
    from app.transactions import add_deposit
    from app.analytics.portfolio_analytics import get_overview
    add_deposit('2026-02-01', 50000)
    ov = get_overview('he')
    assert ov['portfolio']['total_value'] == 10000
    assert ov['series'][-1]['value'] == 10000
    assert ov['series'][-1]['total'] == ov['series'][-1]['invested'] + ov['portfolio']['unrealized_pnl']
    assert sum(a['value'] for a in ov['allocation']) == 10000
    assert 'cash' not in {a['key'] for a in ov['allocation']}
    assert 'cash' not in get_allocation_history()[0]


def test_uninvested_deposits_are_not_a_loss():
    """The gain comes from the trades; its % is over net invested (the deposits)."""
    get_db(); init_default_settings()
    from app.transactions import add_deposit
    from app.manual_portfolio import record_trade
    from app.snapshots import materialize_position_in_snapshot
    from app.analytics.portfolio_analytics import get_portfolio_value

    hid = add_holding(name_he='S', ticker='S', security_type='stock', currency='USD')
    add_deposit('2026-02-01', 1000, currency='USD')
    record_trade(hid, 'buy', '2026-02-02', shares=10, price=60)   # 600 of the 1000 invested
    materialize_position_in_snapshot(hid, 59.0)                   # now worth 590

    pv = get_portfolio_value()
    assert pv['net_invested'] == 1000
    assert pv['unrealized_pnl'] == -10
    assert round(pv['unrealized_pnl_pct'], 4) == round(-10 / 1000 * 100, 4)


def test_daily_pnl_derived_when_snapshot_pnl_zero():
    """Manual/US snapshots store total_daily_pnl=0; the daily change is derived from the
    change in gain Δ(value − capital) instead of reading a flat 0."""
    get_db(); init_default_settings()
    from app.transactions import add_deposit
    from app.manual_portfolio import record_trade
    from app.snapshots import materialize_position_in_snapshot
    from app.analytics.series import daily_changes

    hid = add_holding(name_he='S', ticker='S', security_type='stock', currency='USD')
    add_deposit('2026-06-17', 1000, currency='USD')
    record_trade(hid, 'buy', '2026-06-17', shares=10, price=60)
    materialize_position_in_snapshot(hid, 60.0, date='2026-06-17')   # worth 600, gain 0
    materialize_position_in_snapshot(hid, 59.0, date='2026-06-18')   # worth 590, gain −10

    dc = daily_changes()
    assert dc['2026-06-17']['daily_pnl'] == 0                        # first day, no prior
    assert dc['2026-06-18']['daily_pnl'] == -10.0                    # derived, not 0


def test_daily_summary_excludes_non_trading_days():
    """A snapshot landing on a non-trading day (e.g. a Saturday manual refresh) must not
    appear as a daily-summary row."""
    _seed()  # 2026-02-02 (Monday)
    create_snapshot('2026-02-07', total_market_value=10000, total_cost_basis=9200,
                    total_daily_pnl=0, positions=[], total_deposits=8000, total_withdrawals=0)
    dates = [r['date'] for r in get_daily_summary()]
    assert '2026-02-02' in dates
    assert '2026-02-07' not in dates                                 # Saturday filtered
