"""美股交易日:股票早報靠這裡判斷昨晚美股有沒有開盤。

股票合約 24 小時都能交易,但價格跟著美股走,休市時幾乎不動。
"""

import pandas as pd
from pandas.tseries.holiday import (
    AbstractHolidayCalendar,
    GoodFriday,
    Holiday,
    USLaborDay,
    USMartinLutherKingJr,
    USMemorialDay,
    USPresidentsDay,
    USThanksgivingDay,
    nearest_workday,
    sunday_to_monday,
)

EXCHANGE_TIMEZONE = "America/New_York"
CLOSE_HOUR = 16


class NYSEHolidays(AbstractHolidayCalendar):
    """紐約證交所每年固定的休市日。臨時休市(例如總統國葬)不在內,隔天的早報會照發。"""

    rules = [
        Holiday("元旦", month=1, day=1, observance=sunday_to_monday),   # 遇到週六不補假
        USMartinLutherKingJr,
        USPresidentsDay,
        GoodFriday,
        USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, observance=nearest_workday),
        Holiday("獨立紀念日", month=7, day=4, observance=nearest_workday),
        USLaborDay,
        USThanksgivingDay,
        Holiday("聖誕節", month=12, day=25, observance=nearest_workday),
    ]


def last_close(now: pd.Timestamp) -> pd.Timestamp:
    """now 之前(含)最近一次美股收盤的時間。提早收盤的日子(感恩節隔天等)也當成 16:00。"""
    today = now.tz_convert(EXCHANGE_TIMEZONE).tz_localize(None).normalize()
    holidays = NYSEHolidays().holidays(today - pd.Timedelta(days=10), today)
    day = today
    while True:
        close = (day + pd.Timedelta(hours=CLOSE_HOUR)).tz_localize(EXCHANGE_TIMEZONE)
        if day.weekday() < 5 and day not in holidays and close <= now:
            return close.tz_convert(now.tz)
        day -= pd.Timedelta(days=1)


def traded_last_night(now: pd.Timestamp) -> bool:
    """台灣早上看,昨晚美股有沒有開盤。週日、週一和美股假日隔天的早上為 False。"""
    return now - last_close(now) < pd.Timedelta(hours=12)
