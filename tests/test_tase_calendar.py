"""The TASE calendar must match the exchange's published vacation schedules.

Source: https://www.tase.co.il/en/content/knowledge_center/trading_vacation_schedule
(read 2027-01-02). Only Monday-Friday closures are listed; weekends are always closed.
"""

from datetime import date, timedelta

import pytest

from app.utils.trading_calendar import is_non_trading_day

OFFICIAL_CLOSURES = {
    2026: '03-03 04-01 04-02 04-07 04-08 04-21 04-22 05-21 05-22 07-23 '
          '09-11 09-18 09-21 09-25 10-02 10-27',
    2027: '03-23 04-21 04-22 04-27 04-28 05-11 05-12 06-10 06-11 08-12 '
          '10-01 10-08 10-11 10-15 10-22',
    2028: '03-10 04-10 04-11 04-14 04-17 05-01 05-02 05-30 05-31 08-01 '
          '09-20 09-21 09-22 09-29 10-04 10-05 10-11 10-12',
}


@pytest.mark.parametrize('year', sorted(OFFICIAL_CLOSURES))
def test_weekday_closures_match_tase_schedule(year):
    # The Monday-Friday week started on 2026-01-05
    day = max(date(year, 1, 1), date(2026, 1, 5))
    closed = []
    while day.year == year:
        if day.weekday() < 5 and is_non_trading_day(day.isoformat()):
            closed.append(day.strftime('%m-%d'))
        day += timedelta(days=1)
    assert closed == OFFICIAL_CLOSURES[year].split()
