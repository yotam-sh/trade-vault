"""In-process cache for computed page payloads.

Overview, Analytics and the daily pages recompute heavy analytics from the whole history on
every request, on a single gunicorn worker. The data changes about once a day, so results
are kept in memory against an exact data-version token: any write to the portfolio's
database — import, trade edit, rename, price fix — changes the token, and older results
are simply never served again. Nothing is stored on disk and no mutation needs a hook.

Cached payloads are shared between requests: treat them as read-only.
"""

import logging
import threading
from collections import OrderedDict

from app.connection import data_revision

logger = logging.getLogger(__name__)

_MAX_ENTRIES = 64
_entries = OrderedDict()   # (portfolio path, name) -> (version, payload)
_lock = threading.Lock()


def data_version():
    """Token for the active portfolio's current data (changes on every write).

    Includes today's date because some figures ("this year", days held) depend on it.
    """
    from app.schemas import today_iso
    return (*data_revision(), today_iso())


def cached(name, builder):
    """Return builder() for `name`, reused until the active portfolio's data changes."""
    version = data_version()
    key = (version[0], name)
    with _lock:
        hit = _entries.get(key)
        if hit is not None and hit[0] == version:
            _entries.move_to_end(key)
            return hit[1]

    payload = builder()
    with _lock:
        # Stamped with the version read *before* building: if data changed meanwhile, the
        # next request rebuilds instead of keeping a half-old result.
        _entries[key] = (version, payload)
        _entries.move_to_end(key)
        while len(_entries) > _MAX_ENTRIES:
            _entries.popitem(last=False)
    return payload


def overview(lang):
    """Cached Overview payload (also feeds Holdings and the Quick-Add lookup)."""
    from app.analytics.portfolio_analytics import get_overview
    return cached(f'overview:{lang}', lambda: get_overview(lang))


def analytics(lang):
    """Cached Analytics payload."""
    from app.analytics.portfolio_analytics import get_analytics
    return cached(f'analytics:{lang}', lambda: get_analytics(lang))


def activity(lang):
    """Cached Activity timeline."""
    from app.analytics.trade_analytics import get_activity
    return cached(f'activity:{lang}', lambda: get_activity(lang))


def closed_positions():
    from app.analytics.trade_analytics import get_closed_positions
    return cached('closed_positions', get_closed_positions)


def warm_charts(lang='he'):
    """Compute the main pages' payloads ahead of the next visit.

    Best-effort — runs in a background thread after a data change.
    """
    builders = (overview, analytics, activity, lambda _lang: closed_positions())
    for builder in builders:
        try:
            builder(lang)
        except Exception:
            logger.exception('warming a page payload failed')
