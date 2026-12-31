"""A dress rehearsal: the real worker relives past days on real prices.

It needs the council's own price history on this computer, which one run of
"python council.py watch" downloads. It takes about two minutes to begin and
one more for every day, so it runs only when asked. In PowerShell:

    $env:COUNCIL_REHEARSAL = "2026-12-14:2026-12-18"
    python -m pytest tests/council/test_rehearsal.py -q -s

Nothing leaves this computer. Prices come from the stored history, and
trades and reviews go into a temporary folder.
"""

import os
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from brokers.broker_interface import AccountSnapshot
from brokers.oanda_market_data import LivePrice
from execution.council.day_table import BAR_SECONDS
from execution.council.history import PriceHistory
from execution.council.journal import Journal
from execution.council.settings import load_settings
from execution.instrument_rules import InstrumentRules
from services.worker.council_apprentice import Apprentice
from services.worker.council_books import PaperBook
from services.worker.council_night import NightShift
from services.worker.council_wiring import PaperAccount
from services.worker.council_worker import CouncilWorker
from tests.council.helpers import seen_at

DAYS = os.getenv("COUNCIL_REHEARSAL", "")
SETTINGS = load_settings()
INDICES = tuple(m for m in SETTINGS.markets if m.group == "index")
# What one unit of each currency is worth at home. Only sizes depend on it.
RATES = {"USD": 1.4, "EUR": 1.55, "GBP": 1.85, "AUD": 0.92, "HKD": 0.18}


class Past:
    """Stored prices, but never more than was known at the simulated moment."""

    def __init__(self):
        self.store, self.known, self.now = PriceHistory(), {}, None
        self.folder = self.store.folder

    def _all(self, name):
        if name not in self.known:
            self.known[name] = self.store.load(name)
        return self.known[name]

    def update(self, name, market_data):
        """The history is only read here, never changed."""

    def load(self, name):
        candles = self._all(name)
        return candles.take(candles.time + BAR_SECONDS <= self.now.timestamp())

    def candles(self, name, *, start):
        candles = self._all(name)
        recent = (candles.time >= start.timestamp()) & (candles.time <= self.now.timestamp())
        return seen_at(candles.take(recent), self.now)

    def prices(self, names):
        prices = {}
        for name in names:
            candles = self._all(name)
            bar = np.searchsorted(candles.time, self.now.timestamp(), "right") - 1
            fresh = self.now.timestamp() - candles.time[bar] < BAR_SECONDS
            middle = candles.open[bar]
            half = middle * candles.spread[bar - 1] / 2  # as the last bar ended
            prices[name] = LivePrice(name, middle - half, middle + half, self.now, bool(fresh))
        return prices, RATES


@pytest.mark.skipif(not DAYS, reason="set COUNCIL_REHEARSAL to first:last day")
def test_the_worker_relives_past_days_like_the_replay(tmp_path):
    first, last = DAYS.split(":")
    settings = replace(SETTINGS, markets=INDICES)
    past, journal = Past(), Journal(tmp_path / "journal.db")
    account = PaperAccount(journal, lambda: AccountSnapshot(1e5, 1e5, "CAD", 1e5))
    slippage = settings.costs["stop_slippage"]
    rules = {m.instrument: InstrumentRules(m.pair, 2, 1, 0.01, 1e4, 0.05, -0.05) for m in INDICES}

    def say(words):
        print(f"{past.now:%Y-%m-%d} {words}", flush=True)

    night = NightShift(
        settings=settings, history=past, market_data=past, journal=journal,
        account=account, mode="watch", clock=lambda: past.now, say=lambda words: None,
    )
    worker = CouncilWorker(
        settings=settings, market_data=past, history=past, journal=journal,
        book=PaperBook(stop_slippage=slippage, nav_when_day_began=account.nav_when_day_began),
        account=account, learn=night.learn, review=night.review, rules=rules,
        clock=lambda: past.now, say=say,
    )
    worker.apprentice = Apprentice(
        settings=settings, journal=journal, market_data=past, candles=worker.candles,
        rules=rules, account=account, stop_slippage=slippage, say=say,
    )

    looks = pd.date_range(first, f"{last} 23:30", freq="30min", tz="UTC")
    evenings = pd.date_range(f"{first} 21:40", f"{last} 21:40", freq="D", tz="UTC")
    for moment in sorted([*looks, *evenings]):
        past.now = (moment + pd.Timedelta(seconds=5)).to_pydatetime()
        worker.tick(past.now)  # an error in any look fails the rehearsal

    reviews = journal.reviews(limit=1000)
    print("\n" + reviews[0]["story"])
    assert not journal.open_trades("watch")
    assert not [n["words"] for n in journal.notes(limit=1000) if n["level"] == "problem"]
    assert len(reviews) == len(pd.bdate_range(first, last))

    # Every day and market that was traded ended like the replay of that day.
    study, traded = worker.mind.studies, {}
    for trade in journal.finished("watch"):
        spot = (trade["market"], pd.Timestamp(trade["day"]))
        traded[spot] = traded.get(spot, 0.0) + trade["result_r"]
    gaps = [
        real - study[key].results[study[key].days.get_loc(day)]
        for (key, day), real in traded.items()
    ]
    print(f"{len(gaps)} results compared, average difference {np.mean(gaps):+.3f} R")
    assert gaps and max(map(abs, gaps)) < 0.1
    journal.close()
