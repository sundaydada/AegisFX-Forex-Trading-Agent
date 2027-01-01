"""Made up prices and small designs, so the tests need no network or files."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd

from execution.council.day_table import BAR_SECONDS, Candles
from execution.council.settings import CONFIG_PATH, load_settings


def small_settings(*keys, **inventor):
    """The real design with fewer markets and a quicker inventor."""
    settings = load_settings()
    markets = tuple(settings.market(key) for key in keys) or settings.markets
    rules = {**settings.inventor, "first_after_days": 60, "every_days": 20,
             "tries": 12, "newcomers": 3, "seats": 6, **inventor}
    return replace(settings, markets=markets, inventor=rules)


def made_up_candles(
    seed=1, *, start="2024-01-02", end="2024-08-01", drift=0.0, price=5000.0,
    move=0.002, spread=0.0001,
) -> Candles:
    """A random walk of half hour candles, around the clock on weekdays.

    Each day leans one way at random, so there are real trends to catch.
    """
    random = np.random.default_rng(seed)
    time = pd.date_range(start, end, freq="30min", tz="UTC", inclusive="left")
    time = time[time.dayofweek < 5]
    lean = random.normal(drift, move / 3, len(set(time.date)))
    day = pd.factorize(time.normalize())[0]
    steps = random.normal(0, move, len(time)) + lean[day]
    close = price * np.exp(np.cumsum(steps))
    opened = np.r_[price, close[:-1]] * np.exp(random.normal(0, move / 20, len(time)))
    wick = np.abs(random.normal(0, move / 2, (2, len(time))))
    return Candles(
        time=(time.asi8 // 10**9).astype(np.int64),
        open=opened,
        high=np.maximum(opened, close) * (1 + wick[0]),
        low=np.minimum(opened, close) * (1 - wick[1]),
        close=close,
        spread=np.full(len(time), spread),
    )


def rows_of(candles: Candles, *, finished=True) -> list:
    """Candles in the form the price reader returns them."""
    return [
        (int(t), o, h, l, c, s, finished)
        for t, o, h, l, c, s in zip(
            candles.time, candles.open, candles.high, candles.low,
            candles.close, candles.spread,
        )
    ]


def seen_at(candles: Candles, moment) -> list:
    """What the broker would answer at this moment, in half finished form.

    The bar in progress shows only its opening price.
    """
    now = moment.timestamp()
    rows = []
    for row in rows_of(candles):
        if row[0] + BAR_SECONDS <= now:
            rows.append(row)
        elif row[0] <= now:
            opened = row[1]
            rows.append((row[0], opened, opened, opened, opened, row[5], False))
    return rows


def known_at(candles: Candles, moment) -> Candles:
    """The same for candles that are already joined to history."""
    known = candles.take(candles.time <= moment.timestamp())
    for name in ("high", "low", "close"):
        getattr(known, name)[-1] = known.open[-1]
    return known


def raw_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
