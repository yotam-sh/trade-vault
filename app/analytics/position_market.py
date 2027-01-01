"""Yahoo Finance data for the position page, loaded without making the page wait.

The page renders at once from what is already stored; ``get_market_data`` starts a
background job when something is missing or old, and the page polls until it is done.
"""

import time

from app.background import is_running, run_once

_CHECK_EVERY = 3600      # seconds before looking for newer prices / company info
_RETRY_AFTER = 300       # after a failed price fetch
_CHART_POINTS = 180

_history = {}            # yahoo symbol -> (next check time, [{date, close}])
_info_checked = {}       # (db path, holding id, lang) -> next check time


def _symbol_for(holding):
    from app.utils.translation_service import get_yfinance_mapping
    return get_yfinance_mapping(holding.get('tase_id')) or holding.get('ticker')


def get_market_data(holding, lang='he'):
    """Return ``{'symbol', 'info', 'prices', 'pending'}`` for a holding, instantly."""
    from app.connection import active_db_path
    from app.yfinance_cache import get_company_info

    symbol = _symbol_for(holding)
    info = get_company_info(holding.doc_id, symbol)
    if not symbol:
        return {'symbol': None, 'info': info, 'prices': [], 'pending': False}

    info_key = (active_db_path(), holding.doc_id, lang)
    job = f'position:{info_key}'
    next_check, prices = _history.get(symbol, (0, []))
    now = time.time()
    if now >= next_check or now >= _info_checked.get(info_key, 0):
        run_once(job, lambda: _refresh(holding, symbol, lang, info_key))
    return {'symbol': symbol, 'info': info, 'prices': prices, 'pending': is_running(job)}


def _refresh(holding, symbol, lang, info_key):
    from app.connection import flush_db
    from app.utils.translation_service import (
        ensure_hebrew_translations_cached, ensure_yfinance_info_cached, get_yfinance_history,
    )
    now = time.time()
    next_check, prices = _history.get(symbol, (0, []))
    if now >= next_check:
        fetched = get_yfinance_history(symbol)[-_CHART_POINTS:]
        if fetched:
            prices = [{'date': h['date'], 'close': h['close']} for h in fetched]
        _history[symbol] = (now + (_CHECK_EVERY if fetched else _RETRY_AFTER), prices)

    _info_checked[info_key] = now + _CHECK_EVERY
    ensure_yfinance_info_cached(holding)        # keeps its own 7-day / retry schedule
    if lang == 'he':
        ensure_hebrew_translations_cached(holding)
    flush_db()
