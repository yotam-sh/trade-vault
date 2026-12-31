"""Run slow work (Yahoo Finance calls) off the request thread, one job per key.

The production server handles one request at a time, so a page that waits for the network
blocks every other page. Such pages render with what is already known and let a job here
fetch the rest.
"""

import logging
import threading

logger = logging.getLogger(__name__)

_running = set()
_lock = threading.Lock()


def is_running(key):
    with _lock:
        return key in _running


def run_once(key, func):
    """Start ``func`` in a daemon thread unless a job with ``key`` is still running.

    The caller's active portfolio carries over. Returns True if a job was started.
    """
    from app.connection import current_portfolio_id, using_portfolio
    with _lock:
        if key in _running:
            return False
        _running.add(key)
    pid = current_portfolio_id()

    def _worker():
        try:
            with using_portfolio(pid):
                func()
        except Exception:
            logger.exception('background job %s failed', key)
        finally:
            with _lock:
                _running.discard(key)

    threading.Thread(target=_worker, daemon=True, name=f'bg-{key}').start()
    return True
