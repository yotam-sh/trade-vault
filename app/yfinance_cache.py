"""yfinance cache CRUD - stores fetched yfinance data separate from holdings.

Per-portfolio: keyed by the holding's doc_id, which is unique only within a
portfolio's DB, so the cache lives in the active portfolio's database (not the
shared store). This keeps a Yahoo refresh in one portfolio from overwriting
another's cached data.
"""

from tinydb import Query
from app.connection import get_table, YFINANCE_CACHE


def get_yfinance_cache(holding_id):
    """Get cached yfinance data for a holding. Returns dict or empty dict."""
    table = get_table(YFINANCE_CACHE)
    C = Query()
    results = table.search(C.holding_id == holding_id)
    return results[0] if results else {}


def get_company_info(holding_id, yfinance_symbol):
    """Cached data for a holding, or {} when it describes a different company.

    Old builds shared this cache between portfolios, so an entry can belong to another
    portfolio's holding with the same id.
    """
    cached = get_yfinance_cache(holding_id)
    cached_symbol = cached.get('symbol')
    if cached_symbol and yfinance_symbol and cached_symbol.upper() != yfinance_symbol.upper():
        return {}
    return cached


def upsert_yfinance_cache(holding_id, data):
    """Create or fully replace the yfinance cache entry for a holding."""
    table = get_table(YFINANCE_CACHE)
    C = Query()
    record = {'holding_id': holding_id, **data}
    existing = table.search(C.holding_id == holding_id)
    if existing:
        table.remove(C.holding_id == holding_id)
    table.insert(record)
