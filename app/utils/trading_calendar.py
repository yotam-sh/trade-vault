"""TASE trading calendar: weekends + Israeli public holidays."""

from datetime import datetime, timedelta
from functools import lru_cache

import holidays as holidays_lib
from holidays.constants import PUBLIC, OPTIONAL

from app.utils.date_utils import is_tase_weekend

# Special TASE closures not covered by the holidays library
MANUAL_CLOSURES = {
    '2026-01-04',  # First Sunday under Mon-Fri schedule — TASE closed for transition
    '2026-10-27',  # Knesset election day
}

# Substrings of OPTIONAL holiday names that TASE fully closes for
_TASE_OPTIONAL_KEYWORDS = (
    'פורים',         # Purim
    'יום הזיכרון',   # Memorial Day (Yom HaZikaron)
    'תשעה באב',      # Tisha B'Av
)

# TASE closes on the eve (day before) of each PUBLIC holiday.
# This covers: Erev Pesach, Erev Shavuot, Erev Rosh Hashana,
# Erev Yom Kippur, Erev Sukkot, Erev Shmini Atzeret.

# TASE also closes on a Friday when the Sunday after it is a holiday or the eve of one
# (e.g. 2026-09-18, two days before Erev Yom Kippur). Before the Mon-Fri week began on
# 2026-01-05 every Friday was a weekend anyway.


@lru_cache(maxsize=20)
def _il_public(year):
    return holidays_lib.IL(years=year, categories=(PUBLIC,))


@lru_cache(maxsize=20)
def _il_optional(year):
    return holidays_lib.IL(years=year, categories=(OPTIONAL,))


def _is_holiday_or_eve(dt):
    """Return True if dt is a holiday TASE closes for, or the eve of a PUBLIC one."""
    if dt in _il_public(dt.year):
        return True

    # The day before a public holiday (the eve) is closed too
    tomorrow = dt + timedelta(days=1)
    if tomorrow in _il_public(tomorrow.year):
        return True

    # Selected optional holidays that TASE closes for
    opt_name = _il_optional(dt.year).get(dt, '')
    return any(kw in opt_name for kw in _TASE_OPTIONAL_KEYWORDS)


def is_tase_holiday(date_str):
    """Return True if TASE is closed due to a holiday on this date.

    Covers:
    - All Israeli PUBLIC holidays (Passover, Rosh Hashana, etc.)
    - Eves of PUBLIC holidays (TASE closes the day before each major holiday)
    - Selected OPTIONAL holidays: Purim, Memorial Day, Tisha B'Av
    - The Friday before a Sunday that is a holiday or its eve
    - Manual closures (e.g. 2026-01-04 schedule transition)

    Checked against TASE's published vacation schedules for 2026-2028:
    https://www.tase.co.il/en/content/knowledge_center/trading_vacation_schedule

    Args:
        date_str: ISO date string like "2026-04-01"

    Returns:
        True if TASE is closed due to a holiday
    """
    if date_str in MANUAL_CLOSURES:
        return True

    dt = datetime.strptime(date_str, '%Y-%m-%d').date()
    if _is_holiday_or_eve(dt):
        return True

    is_friday = dt.weekday() == 4
    return is_friday and _is_holiday_or_eve(dt + timedelta(days=2))


def is_non_trading_day(date_str):
    """Return True if TASE is closed on this date (weekend or holiday).

    Args:
        date_str: ISO date string like "2026-04-01"

    Returns:
        True if TASE does not trade on this date
    """
    return is_tase_weekend(date_str) or is_tase_holiday(date_str)


# ── US (NYSE) trading calendar ────────────────────────────────────────────────

@lru_cache(maxsize=20)
def _nyse(year):
    """NYSE market-holiday calendar for a year, or None if unavailable."""
    try:
        return holidays_lib.NYSE(years=year)
    except Exception:
        return None


def is_us_weekend(date_str):
    """Return True if the date falls on a US weekend (Saturday or Sunday)."""
    dt = datetime.strptime(date_str, '%Y-%m-%d').date()
    return dt.weekday() >= 5  # Mon=0 … Sat=5, Sun=6


def is_us_non_trading_day(date_str):
    """Return True if US (NYSE) markets are closed on this date.

    Weekend or NYSE market holiday. Falls back to weekend-only if the installed
    ``holidays`` library does not expose an NYSE calendar.
    """
    if is_us_weekend(date_str):
        return True
    dt = datetime.strptime(date_str, '%Y-%m-%d').date()
    cal = _nyse(dt.year)
    return bool(cal) and dt in cal


def active_non_trading_day_fn():
    """Return the non-trading-day predicate for the active portfolio's market.

    TASE (``is_non_trading_day``) for an ILS book, NYSE (``is_us_non_trading_day``)
    otherwise. Falls back to TASE if the portfolio/currency can't be resolved. Use this
    so per-day views mute the right market's weekends/holidays (e.g. a US book trades
    Mon–Fri and is closed on NYSE holidays like Juneteenth, not Israeli ones).
    """
    try:
        from app.connection import current_portfolio_id
        from app import portfolios
        cur = (portfolios.get_currency(current_portfolio_id()) or 'ILS').upper()
    except Exception:
        cur = 'ILS'
    return is_non_trading_day if cur == 'ILS' else is_us_non_trading_day
