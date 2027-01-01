"""The second apprentice's idea: bet against the month in its last days.

Pension funds and mixed funds keep fixed shares of stocks and bonds. When
stocks have run ahead of bonds during a month, these funds sell stocks at
its end to get back to their shares. When stocks have fallen behind, they
buy. They do it at any price, and that pushes the price. Harvey, Mazzoleni
and Melone described this in 2025.

The rule was written down before it was tested on the years 2024 to 2026:

* Look at 15:30 New York time, half an hour before the close there. Add up
  what the index has gained on a ten year bond since the month began. That
  is its lead.
* At each of the last five looks before the final one of the month, take a
  position against the lead and hold it until the next look. A bigger lead
  means a bigger position.
* Hold nothing over a weekend, and give every position a stop.

replay() is used for past prices and for the live trial, so what was tested
is what trades.
"""

from functools import lru_cache

import numpy as np
import pandas as pd

from execution.council.calendar import is_full_session
from execution.council.day_table import BAR_SECONDS, Candles
from execution.trading_session import (
    FRIDAY_ENTRY_CUTOFF_HOUR_UTC,
    FRIDAY_FLATTEN_HOUR_UTC,
    SUNDAY_REOPEN_HOUR_UTC,
)

MARKETS = (
    "SPX500_USD:US", "NAS100_USD:US", "US30_USD:US", "US2000_USD:US",
    "DE30_EUR:DE", "EU50_EUR:DE", "FR40_EUR:DE", "UK100_GBP:LON",
)
TIMEZONE = "America/New_York"
CHOSEN_UP_TO = 2023      # later years were the exam, looked at only once
LOOK_HOUR = 15.5
LAST_LOOKS = 5
BIGGEST_LEAD = 2.0       # times the usual one, from here on size stays full
STOP_DISTANCE = 3.0      # normal days
# OANDA's markup for holding a position, as a share of its value. Interest and
# dividends are left out. They cost one side what they bring the other, and
# with them the results are almost the same.
YEARLY_COST = 0.025
BOND_LOSS = 8.2          # percent, when a ten year yield rises by one point
PUBLISHED_AFTER = 2      # looks until everybody can read a day's yield
_LEAD_DAYS, _LEAST_LEAD_DAYS = 250, 120   # to learn what lead is usual
_NORMAL_DAYS, _LEAST_NORMAL_DAYS = 30, 20  # to learn what day is normal
_HALF_A_MONTH = 15       # trading days over which the usual lead builds up

COLUMNS = (
    "day", "opened", "side", "size", "lead", "normal_day", "open_price",
    "stop_price", "closed", "close_price", "result_r", "reason",
)
_COSTS = ("spread_in", "spread_out", "nights")


def sessions(first, last) -> pd.DatetimeIndex:
    """Days on which New York trades from morning to evening."""
    return pd.DatetimeIndex(
        [day for day in pd.date_range(first, last) if is_full_session("us", day.date())]
    )


@lru_cache(maxsize=None)      # the app asks again every few seconds
def turn(month) -> pd.DatetimeIndex:
    """The looks of one month end. It trades at all of them but the last."""
    month = pd.Period(month, "M")
    return sessions(month.start_time, month.end_time.normalize())[-LAST_LOOKS - 1:]


def next_turn(today) -> tuple:
    """First and last day of the month end that is under way or comes next."""
    month = pd.Period(today, "M")
    while turn(month)[-1].date() < today:
        month += 1
    days = turn(month)
    return days[0].date(), days[-1].date()


def _seconds(days: pd.DatetimeIndex, hour: float, zone: str) -> np.ndarray:
    local = (days + pd.Timedelta(hours=hour)).tz_localize(zone)
    return local.tz_convert("UTC").asi8 // 10**9


def bond_moves(yields: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """What a ten year bond has earned, added up, as known at each look.

    yields holds the published yield in percent by date. It is empty on bond
    holidays. A look whose yield is not published yet gets no value, so
    nobody trades on a guess.
    """
    level = yields.reindex(yields.index.union(days)).ffill().reindex(days) / 100
    level[days > yields.index[-1]] = np.nan
    level = level.shift(PUBLISHED_AFTER)
    return (-BOND_LOSS * level.diff() + level.shift(1) / 252).cumsum()


def _stretches(start: int, end: int, last: bool) -> list:
    """The time from one look to the next without the weekend in between.

    Each stretch comes with the reason why it ends. last tells that the
    month is over at the second look.
    """
    week = pd.Timestamp(start, unit="s").normalize()
    friday = week + pd.Timedelta(days=(4 - week.dayofweek) % 7)
    last_entry, flat, again = (
        int(pd.Timestamp(moment).timestamp())
        for moment in (
            friday + pd.Timedelta(hours=FRIDAY_ENTRY_CUTOFF_HOUR_UTC),
            friday + pd.Timedelta(hours=FRIDAY_FLATTEN_HOUR_UTC),
            friday + pd.Timedelta(days=2, hours=SUNDAY_REOPEN_HOUR_UTC),
        )
    )
    found = []
    if start < last_entry:
        found.append([start, min(end, flat), "weekend" if end > flat else "next look"])
    if end > again:
        found.append([again, end, "next look"])
    if last:
        # In winter a last look on a Friday comes too late, and the month is
        # over when the weekend begins.
        found[-1][2] = "month end"
    return found


def _nights(opened: int, closed: int) -> int:
    """How often it was 17:00 in New York, when holding costs are charged."""
    days = [
        (pd.Timestamp(moment, unit="s", tz=TIMEZONE) + pd.Timedelta(hours=7)).date()
        for moment in (opened, closed)
    ]
    return (days[1] - days[0]).days


def replay(candles: Candles, yields: pd.Series) -> pd.DataFrame:
    """Every trade of the rule in one market, the oldest first.

    Results are in R after costs, where 1 R is the loss at the stop. size is
    the share of a full stake, from 0 to 1. A trade that still runs has no
    closing time.
    """
    begins, ends = pd.to_datetime(candles.time[[0, -1]], unit="s").normalize()
    every = sessions(begins, ends + pd.offsets.MonthEnd(1) + pd.Timedelta(days=1))
    every = every[every <= ends.to_period("M").end_time]
    looks = _seconds(every, LOOK_HOUR, TIMEZONE)
    left = pd.Series(0, every).groupby(every.to_period("M")).cumcount(ascending=False)
    following = np.r_[looks[1:], 0]

    # Only looks at which this market really has a price.
    bar = np.minimum(np.searchsorted(candles.time, looks), len(candles) - 1)
    there = candles.time[bar] == looks
    price = pd.Series(candles.open[bar[there]], every[there])
    change = price.pct_change()
    gained = change - bond_moves(yields, every)[there].diff()
    lead = gained.groupby(price.index.to_period("M")).cumsum()
    usual = gained.rolling(_LEAD_DAYS, min_periods=_LEAST_LEAD_DAYS).std()
    size = -(lead / (usual * np.sqrt(_HALF_A_MONTH))).clip(-BIGGEST_LEAD, BIGGEST_LEAD)
    normal = change.rolling(_NORMAL_DAYS, min_periods=_LEAST_NORMAL_DAYS).std()
    table = pd.DataFrame(
        {
            "lead": lead, "size": size / BIGGEST_LEAD, "normal": normal,
            "look": looks[there], "next": following[there], "left": left[there],
        }
    )
    near = table.left.between(1, LAST_LOOKS) & table[["size", "normal"]].notna().all(axis=1)

    trades = []
    for day, row in table[near & (table["size"] != 0)].iterrows():
        for stretch in _stretches(int(row.look), int(row.next), row.left == 1):
            trade = _hold(candles, *stretch, np.sign(row["size"]), row.normal)
            if trade:
                trades.append(
                    {
                        **trade, "day": day, "size": abs(row["size"]),
                        "lead": row.lead, "normal_day": row.normal,
                    }
                )
    return _settle(pd.DataFrame(trades, columns=COLUMNS + _COSTS))


def _settle(trades: pd.DataFrame) -> pd.DataFrame:
    """Results after costs, in R.

    A position that goes on after a look is not sold and bought again. So
    only what changes pays half the spread, and the rest pays nothing.
    """
    value = trades["size"] / trades.normal_day
    goes_on = (trades.closed == trades.opened.shift(-1)) & (
        trades.side == trades.side.shift(-1)
    )
    kept = np.minimum(value, value.shift(-1)).where(goes_on, 0.0)
    spreads = trades.spread_in * (value - kept.shift(1, fill_value=0.0))
    spreads += trades.spread_out * (value - kept)
    holding = YEARLY_COST * trades.nights / 365
    gain = trades.side * (trades.close_price / trades.open_price - 1)
    risk = STOP_DISTANCE * trades.normal_day
    trades["result_r"] = (gain - spreads / 2 / value - holding) / risk
    return trades[list(COLUMNS)]


def _hold(
    candles: Candles, start: int, end: int, plan: str, side: float, normal: float
):
    """One position from the first price after start to the last before end.

    plan is the reason it ends for when no stop comes first. Returns None
    when the market has no price in between.
    """
    first = np.searchsorted(candles.time, start)
    last = np.searchsorted(candles.time, end)   # the bar that begins at the end
    if first >= last:
        return None
    entry = candles.open[first]
    stop = entry * (1 - side * STOP_DISTANCE * normal)
    trade = {
        "opened": int(candles.time[first]), "side": int(side), "open_price": entry,
        "stop_price": stop, "closed": None, "close_price": np.nan, "reason": "",
        "spread_in": candles.spread[first], "spread_out": np.nan, "nights": np.nan,
    }
    bars = slice(first, last)
    touched = candles.low[bars] <= stop if side > 0 else candles.high[bars] >= stop
    if touched.any():
        # After a jump the price can already be beyond the stop.
        out = first + int(touched.argmax())
        worst = min if side > 0 else max
        price, closed = worst(stop, candles.open[out]), candles.time[out]
        reason = "stop"
    elif last == len(candles):
        return trade   # still running
    else:
        reason = plan
        if candles.time[last] == end:
            out, price, closed = last, candles.open[last], end
        else:          # the market shut before the planned moment
            out = last - 1
            price, closed = candles.close[out], candles.time[out] + BAR_SECONDS
    return {
        **trade, "closed": int(closed), "close_price": price, "reason": reason,
        "spread_out": candles.spread[out],
        "nights": _nights(trade["opened"], int(closed)),
    }
