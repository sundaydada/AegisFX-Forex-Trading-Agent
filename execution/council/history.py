"""The council's own copy of half hour price history.

It is a cache and nothing more: delete it and it downloads again. It sits
outside the project folder because it is large and changes every day.
"""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from execution.council.day_table import BAR_SECONDS, CANDLE_FIELDS, Candles

FIRST_DAY = datetime(2010, 1, 1, tzinfo=timezone.utc)
FOLDER_VARIABLE = "AEGISFX_HISTORY_DIR"


def default_folder() -> Path:
    """AEGISFX_HISTORY_DIR when set, else a folder for local app data."""
    chosen = os.getenv(FOLDER_VARIABLE, "").strip()
    if chosen:
        return Path(chosen)
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "AegisFX" / "council"


def empty() -> Candles:
    return Candles(
        time=np.zeros(0, dtype=np.int64),
        **{name: np.zeros(0) for name in CANDLE_FIELDS[1:]},
    )


def join(old: Candles, rows: list) -> Candles:
    """Add rows after the last stored candle. Stored candles never change."""
    last = old.time[-1] if len(old) else -1
    fresh = [row for row in rows if row[0] > last]
    if not fresh:
        return old
    columns = list(zip(*fresh))
    time = np.array(columns[0], dtype=np.int64)
    if (np.diff(time) <= 0).any() or (time % BAR_SECONDS).any():
        raise ValueError("candles must be in order and start on a half hour")
    added = [time] + [np.array(c, dtype=float) for c in columns[1:6]]
    return Candles(
        **{
            name: np.concatenate([getattr(old, name), new])
            for name, new in zip(CANDLE_FIELDS, added)
        }
    )


class PriceHistory:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else default_folder()
        self.folder.mkdir(parents=True, exist_ok=True)

    def _path(self, instrument: str) -> Path:
        return self.folder / f"{instrument}.npz"

    def load(self, instrument: str) -> Candles:
        path = self._path(instrument)
        if not path.exists():
            return empty()
        with np.load(path) as stored:
            return Candles(**{name: stored[name] for name in CANDLE_FIELDS})

    def save(self, instrument: str, candles: Candles) -> None:
        """Write to a second file first, so a crash never leaves half a file."""
        path = self._path(instrument)
        waiting = path.with_suffix(".tmp.npz")
        np.savez_compressed(
            waiting, **{name: getattr(candles, name) for name in CANDLE_FIELDS}
        )
        os.replace(waiting, path)

    def update(self, instrument: str, market_data, *, first_day=FIRST_DAY) -> Candles:
        """Download every finished candle that is not stored yet."""
        candles = self.load(instrument)
        before = len(candles)
        while True:
            start = (
                datetime.fromtimestamp(
                    int(candles.time[-1]) + BAR_SECONDS, timezone.utc
                )
                if len(candles)
                else first_day
            )
            if start > datetime.now(timezone.utc) - timedelta(minutes=30):
                break
            rows = [r for r in market_data.candles(instrument, start=start) if r[6]]
            grown = join(candles, rows)
            if len(grown) == len(candles):
                break
            candles = grown
        if len(candles) > before:
            self.save(instrument, candles)
        return candles


def usual_spread(
    candles: Candles, session, *, before: pd.Timestamp = None, days: int = 150
) -> float:
    """Average spread inside this session, the cautious way.

    Takes the larger of the last five months and the last three weeks, so
    a market that has just become expensive is treated as expensive. Only
    sessions before the day named by before are used, so a restart in the
    middle of a day learns exactly what the evening before it did.
    """
    if not len(candles):
        raise ValueError("there is no price history to measure a spread from")
    recent = candles.take(candles.time >= candles.time[-1] - (days + 10) * 86400)
    local = pd.to_datetime(recent.time, unit="s", utc=True).tz_convert(
        session.timezone
    )
    # A candle's spread is the one at its end, half an hour after its start.
    hour = local.hour + local.minute / 60 + 0.5
    today = local.normalize().tz_localize(None)
    inside = (
        (hour > session.open_hour)
        & (hour < session.close_hour)
        & (local.dayofweek < 5)
    )
    if before is not None:
        inside &= today < before
    inside = np.asarray(inside)
    if not inside.any():
        raise ValueError("there are no prices inside this session")
    spread, day = recent.spread[inside], today[inside]
    last = day.max()
    whole = spread[day > last - pd.Timedelta(days=days)]
    late = spread[day > last - pd.Timedelta(days=21)]
    return float(max(whole.mean(), late.mean()))
