"""Half hour prices arranged as a table: one row per trading day.

Prices are middle prices, halfway between buy and sell. Slot 0 is the
first half hour of the session. "Mark k" is the moment slot k begins, and
it is the only moment at which the council may act.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from execution.council.calendar import short_hours
from execution.council.settings import Session

BAR_SECONDS = 1800


@dataclass(frozen=True)
class Candles:
    """Half hour candles in time order. time is seconds since 1970, UTC."""

    time: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    spread: np.ndarray  # sell price minus buy price, as a share of price

    def __len__(self) -> int:
        return len(self.time)

    def before(self, moment: datetime) -> "Candles":
        keep = self.time < moment.astimezone(timezone.utc).timestamp()
        return self.take(keep)

    def take(self, keep) -> "Candles":
        return Candles(
            **{name: getattr(self, name)[keep] for name in CANDLE_FIELDS}
        )


CANDLE_FIELDS = ("time", "open", "high", "low", "close", "spread")


@dataclass(frozen=True)
class DayTable:
    days: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    average: np.ndarray  # average price of the day so far, at each mark
    mark: np.ndarray  # price at each mark; the last column is the close
    stand_aside: np.ndarray  # True on days with known short hours
    last_real_slot: np.ndarray  # last slot that holds a real bar, else -1
    _usual: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def slots(self) -> int:
        return self.open.shape[1]

    def usual_move(self, look: int) -> np.ndarray:
        """usual_move for this table, worked out once per look back."""
        if look not in self._usual:
            self._usual[look] = usual_move(self.mark, look)
        return self._usual[look]

    @property
    def previous_close(self) -> np.ndarray:
        return np.r_[np.nan, self.close[:-1, -1]]


def build_day_table(candles: Candles, session: Session) -> DayTable:
    """Arrange candles by local session day and half hour slot.

    A missing bar inside a day carries the last known price forward, so a
    day that ends early is valued at the last price that was really there.
    """
    local = pd.to_datetime(candles.time, unit="s", utc=True).tz_convert(
        session.timezone
    )
    hour = local.hour + local.minute / 60
    inside = (
        (hour >= session.open_hour)
        & (hour < session.close_hour)
        & (local.dayofweek < 5)
    )
    local = local[inside]
    row, days = pd.factorize(local.normalize())
    slot = np.round((local.hour + local.minute / 60 - session.open_hour) * 2)
    slot = np.asarray(slot).astype(int)
    shape = (len(days), session.slots)

    grids = {}
    for name in ("open", "high", "low", "close"):
        grid = np.full(shape, np.nan)
        grid[row, slot] = getattr(candles, name)[inside]
        grids[name] = grid

    real = np.isfinite(grids["close"])
    last_real = np.where(
        real.any(1), session.slots - 1 - real[:, ::-1].argmax(1), -1
    )

    close = pd.DataFrame(grids["close"]).ffill(axis=1).values
    carried = np.c_[grids["open"][:, :1], close[:, :-1]]
    opened = np.where(np.isnan(grids["open"]), carried, grids["open"])

    typical = (grids["high"] + grids["low"] + close) / 3
    total = np.nancumsum(typical, axis=1)
    count = np.cumsum(np.isfinite(typical), axis=1)
    average = np.c_[
        np.full(shape[0], np.nan), total / np.maximum(count, 1)
    ]

    index = pd.DatetimeIndex(days).tz_localize(None)
    aside = np.array(
        [short_hours(session.calendar, day.date()) is not None for day in index],
        dtype=bool,
    )
    return DayTable(
        days=index,
        open=opened,
        high=grids["high"],
        low=grids["low"],
        close=close,
        average=average,
        mark=np.c_[opened, close[:, -1]],
        stand_aside=aside,
        last_real_slot=last_real,
    )


def usual_move(mark: np.ndarray, look: int) -> np.ndarray:
    """How far price usually is from the open, at each time of day.

    Row d uses only the look days before day d, never day d itself.
    """
    days, marks = mark.shape
    distance = np.abs(mark / mark[:, :1] - 1)
    known = np.isfinite(distance)
    total = np.zeros((days + 1, marks))
    count = np.zeros((days + 1, marks))
    np.cumsum(np.where(known, distance, 0.0), axis=0, out=total[1:])
    np.cumsum(known, axis=0, out=count[1:])

    usual = np.full((days, marks), np.nan)
    if days > look:
        n = count[look:days] - count[: days - look]
        s = total[look:days] - total[: days - look]
        enough = n >= max(3, look // 2)
        usual[look:][enough] = s[enough] / n[enough]
    usual[:, 0] = np.nan
    return usual
