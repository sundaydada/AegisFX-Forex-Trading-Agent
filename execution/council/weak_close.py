"""The apprentice's idea: buy a US stock index after a weak close.

When an index closes in the lowest fifth of its day, frightened sellers
have often pushed it too far, and it tends to recover over the next days.
Alexey Pagonidis published this in 2013. It is the opposite of what the
council trades, so the two rarely win or lose on the same day.

The rule, unchanged since it was published:

* buy at the close when the close lies in the lowest fifth of the day
* sell at the first close that lies in the highest fifth of its day

This project adds a protective stop, and nothing is held over a weekend or
any other break of three days. decide() is used both by the replay and by
the live apprentice, so what was tested is what trades.
"""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from execution.council.calendar import short_hours
from execution.council.day_table import Candles, DayTable, build_day_table
from execution.council.settings import Session
from execution.trading_session import FRIDAY_FLATTEN_HOUR_UTC

MARKETS = ("SPX500_USD:US", "NAS100_USD:US", "US30_USD:US", "US2000_USD:US")
BUY_BELOW = 0.2
SELL_ABOVE = 0.8
STOP_DISTANCE = 2.5      # normal days
NORMAL_DAYS = 30         # days that say how much a normal day moves
LONG_BREAK = 3           # days without trading, holding stops before it
_LEAST_DAYS = 25


@dataclass(frozen=True)
class ClosingView:
    strength: float      # where the close lies in the day, 0 low to 1 high
    normal_day: float    # normal move from close to close, share of price
    price: float


def full_days(table: DayTable) -> np.ndarray:
    """True on days with a whole session. Short days are left out, as the
    council also stands aside on them."""
    return (table.last_real_slot == table.slots - 1) & ~table.stand_aside


def closing_strength(table: DayTable) -> np.ndarray:
    """0 when a day closed at its low, 1 when it closed at its high."""
    full = full_days(table)
    strength = np.full(len(table.days), np.nan)
    if full.any():
        low = np.nanmin(table.low[full], axis=1)
        high = np.nanmax(table.high[full], axis=1)
        width = np.where(high > low, high - low, np.nan)
        strength[full] = np.nan_to_num(
            (table.close[full, -1] - low) / width, nan=0.5
        )
    return strength


def normal_day(table: DayTable) -> np.ndarray:
    """How much the index normally moves from one close to the next."""
    full = full_days(table)
    change = pd.Series(np.log(table.close[full, -1])).diff()
    known = np.full(len(table.days), np.nan)
    known[full] = change.rolling(NORMAL_DAYS, min_periods=_LEAST_DAYS).std()
    return known


def _easter(year: int) -> date:
    """Easter Sunday, by the method of Butcher."""
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    f = d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114
    return date(year, f // 31, f % 31 + 1)


def _is_full_session(day: date) -> bool:
    """False on weekends, holidays and days with short hours in New York."""
    if day.weekday() >= 5 or short_hours("us", day):
        return False
    new_year = date(day.year, 1, 1)
    if new_year.weekday() == 6:
        new_year += timedelta(days=1)
    christmas = date(day.year, 12, 25)
    christmas += timedelta(days={5: -1, 6: 1}.get(christmas.weekday(), 0))
    good_friday = _easter(day.year) - timedelta(days=2)
    return day not in (new_year, christmas, good_friday)


def days_to_next_session(day: date) -> int:
    """Calendar days until the next full US session after this day."""
    ahead = 1
    while not _is_full_session(day + timedelta(days=ahead)):
        ahead += 1
    return ahead


def decide(strength: float, *, held: bool, days_ahead: int) -> str:
    """What to do at the close: "buy", "sell", "hold" or "wait"."""
    if held:
        done = strength > SELL_ABOVE or days_ahead >= LONG_BREAK
        return "sell" if done else "hold"
    return "buy" if strength < BUY_BELOW and days_ahead < LONG_BREAK else "wait"


def closing_view(candles: Candles, session: Session, day: pd.Timestamp) -> ClosingView:
    """The day that has just closed. Raises ValueError when it is incomplete."""
    table = build_day_table(candles, session)
    if not len(table.days) or table.days[-1] != day:
        raise ValueError("there are no prices for today")
    if not full_days(table)[-1]:
        raise ValueError("today was not a full session")
    view = ClosingView(
        float(closing_strength(table)[-1]),
        float(normal_day(table)[-1]),
        float(table.close[-1, -1]),
    )
    if not np.isfinite(view.normal_day):
        raise ValueError("not enough history yet")
    return view


def replay(
    candles: Candles, session: Session, *, cost: float, yearly_rate: float
) -> pd.DataFrame:
    """Trade the rule through history. One row per trade, results in R.

    1 R is the loss at the stop. cost is the price of getting in and out
    once and yearly_rate the financing charged while holding, both as
    shares of price.
    """
    table = build_day_table(candles, session)
    strength, normal = closing_strength(table), normal_day(table)
    real = np.flatnonzero(np.isfinite(strength))
    local = pd.to_datetime(candles.time, unit="s", utc=True)
    closes = (
        (table.days + pd.Timedelta(hours=session.close_hour))
        .tz_localize(session.timezone).tz_convert("UTC").asi8 // 10**9
    )
    at_close = np.searchsorted(candles.time, closes)  # first bar after each close
    flat = np.asarray(
        (local.dayofweek == 4) & (local.hour >= FRIDAY_FLATTEN_HOUR_UTC)
    )

    trades, held = [], None
    for today, following in zip(real[:-1], real[1:]):
        ahead = (table.days[following] - table.days[today]).days
        price = table.close[today, -1]
        action = decide(strength[today], held=held is not None, days_ahead=ahead)
        if action == "sell":
            reason = "strong close" if ahead < LONG_BREAK else "long break"
            trades.append(
                _finish(held, price, table.days[today], reason, cost, yearly_rate)
            )
            held = None
        elif action == "buy" and np.isfinite(normal[today]):
            risk = STOP_DISTANCE * normal[today]
            held = {
                "opened": table.days[today],
                "entry": price,
                "risk": risk,
                "stop": price * (1 - risk),
            }
        if held is None:
            continue
        until_next = slice(at_close[today], at_close[following])
        opened, low = candles.open[until_next], candles.low[until_next]
        stopped = np.flatnonzero(low <= held["stop"])
        weekend = np.flatnonzero(flat[until_next])
        if len(weekend) and (not len(stopped) or weekend[0] <= stopped[0]):
            end, reason = opened[weekend[0]], "weekend"
        elif len(stopped):
            # After a gap the price can already be below the stop.
            end, reason = min(held["stop"], opened[stopped[0]]), "stop"
        else:
            continue
        trades.append(
            _finish(held, end, table.days[following], reason, cost, yearly_rate)
        )
        held = None
    return pd.DataFrame(trades)


def _finish(held, price, day, reason, cost, rate) -> dict:
    nights = (day - held["opened"]).days
    gain = price / held["entry"] - 1 - cost - rate * nights / 365
    return {
        "opened": held["opened"], "closed": day, "nights": nights,
        "result_r": gain / held["risk"], "reason": reason,
    }

