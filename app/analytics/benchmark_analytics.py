"""Benchmark index prices for the cumulative-return comparison.

Closing prices come from Yahoo Finance and are kept in the shared store (market facts, the
same for every portfolio). Reading never touches the network: callers get what is stored,
and when that is old or doesn't cover the requested dates a background job refreshes it.
Each index is refreshed on its own, so one that fails keeps its last good prices.
"""

from bisect import bisect_right
from datetime import datetime, timedelta, timezone

_SYMBOLS = {
    'ta125':     '^TA125.TA',
    'ta35':      'TA35.TA',
    'sp500':     '^GSPC',
    'ndq':       '^NDX',      # Nasdaq-100 (what QQQ tracks)
    'nikkei':    '^N225',
    'kospi200':  '^KS200',
    'eurostoxx': '^STOXX50E',  # EURO STOXX 50
}

_REFRESH_AFTER = timedelta(hours=24)
_RETRY_AFTER = timedelta(hours=1)     # after a failed fetch
_SETTINGS_KEY = 'benchmark_cache_v5'  # {index: {prices, start, fetched_at | failed_at}}
_JOB = 'benchmarks'


def _now():
    return datetime.now(timezone.utc)


def _age(stamp):
    try:
        return _now() - datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return timedelta.max


def _load_cache():
    from app.settings import get_shared_setting
    return get_shared_setting(_SETTINGS_KEY) or {}


def _save_cache(data):
    from app.settings import set_shared_setting
    set_shared_setting(_SETTINGS_KEY, data)


def _fetch_history(symbol, start_date, end_date):
    """Fetch daily closing prices from yfinance. Returns {date_str: close}, {} on failure."""
    try:
        import yfinance as yf
        hist = yf.Ticker(symbol).history(start=start_date, end=end_date, interval='1d',
                                         auto_adjust=True)
        result = {}
        for ts, row in hist.iterrows():
            close = row.get('Close')
            if close is not None and close == close:  # NaN check
                result[ts.strftime('%Y-%m-%d')] = round(float(close), 4)
        return result
    except Exception:
        return {}


def _needs_refresh(entry, start):
    entry = entry or {}
    if _age(entry.get('failed_at')) < _RETRY_AFTER:
        return False
    return start < entry.get('start', '9999') or _age(entry.get('fetched_at')) > _REFRESH_AFTER


def refresh_benchmarks(start):
    """Fetch every index that is stale or starts later than ``start``, and store them."""
    cache = dict(_load_cache())
    end = (_now() + timedelta(days=1)).strftime('%Y-%m-%d')  # end is exclusive
    for key, symbol in _SYMBOLS.items():
        entry = cache.get(key) or {}
        if not _needs_refresh(entry, start):
            continue
        since = min(start, entry.get('start', start))
        prices = _fetch_history(symbol, since, end)
        if prices:
            cache[key] = {'prices': prices, 'start': since, 'fetched_at': _now().isoformat()}
        else:
            cache[key] = {**entry, 'failed_at': _now().isoformat()}
    _save_cache(cache)


def _align(prices, dates):
    """Price on each date, or the last one before it (markets close on different days)."""
    known = sorted(prices)
    out = []
    for d in dates:
        i = bisect_right(known, d)
        out.append(prices[known[i - 1]] if i else None)
    return out


def get_benchmark_data(snapshot_dates):
    """Stored closing prices aligned to ``snapshot_dates`` (sorted ISO dates), per index.

    Never waits for the network; see ``get_benchmark_returns`` for the refresh status.
    """
    cache = _load_cache()
    if snapshot_dates and any(_needs_refresh(cache.get(k), snapshot_dates[0]) for k in _SYMBOLS):
        from app.background import run_once
        start = snapshot_dates[0]
        run_once(_JOB, lambda: refresh_benchmarks(start))
    return {k: _align((cache.get(k) or {}).get('prices') or {}, snapshot_dates) for k in _SYMBOLS}


def _return_on_invested(prices, invested):
    """Gain % over net invested, had every deposit bought the index that day (and every
    withdrawal sold it). Money waits uninvested until the index has a first price."""
    out, units, waiting, before = [], 0.0, 0.0, 0.0
    for price, total in zip(prices, invested):
        waiting += total - before
        before = total
        if not price:
            out.append(None)
            continue
        units += waiting / price
        waiting = 0.0
        out.append(round((units * price / total - 1) * 100, 2) if total > 0 else None)
    return out


def get_benchmark_returns(rows):
    """``{'series': {index: [return % | None]}, 'pending': bool}``, aligned to ``rows``.

    ``rows`` are ``{date, invested}`` dicts by date. Each index gets the portfolio's own
    deposits and withdrawals on the same days, so its line compares with
    ``app.analytics.series.gain_pct``. ``pending`` means a refresh is running and a later
    call will have newer data.
    """
    from app.background import is_running
    invested = [r['invested'] for r in rows]
    series = {key: _return_on_invested(prices, invested)
              for key, prices in get_benchmark_data([r['date'] for r in rows]).items()}
    return {'series': series, 'pending': is_running(_JOB)}
