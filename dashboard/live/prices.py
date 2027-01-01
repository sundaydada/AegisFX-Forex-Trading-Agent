"""Prices for the app, asked for seldom, however many pages are open."""

import threading
from datetime import datetime

from execution.council.day_table import BAR_SECONDS, Candles
from execution.trading_session import utc_now
from services.worker.council_prices import LiveCandles

QUOTES_LAST = 4        # seconds an answer may be shown again
CANDLES_LAST = 10
PAST_DAY_LASTS = 86_400
FAILURE_LASTS = 15
FINE = "M5"            # five minute candles, only for drawing
FINE_SECONDS = 300


class PriceDesk:
    def __init__(self, history, market_data, instruments, *, clock=utc_now):
        self._history = history
        self._market_data = market_data
        self._instruments = sorted(set(instruments))
        self._clock = clock
        self._live = LiveCandles(history, market_data)
        self._answers = {}
        self._one_at_a_time = threading.Lock()

    def _keep(self, name, seconds, ask):
        """The answer to a question, asked again only when it is too old.

        A failure is kept for a while too. Otherwise every look at the page
        would wait for a broken connection again.
        """
        with self._one_at_a_time:
            now = self._clock().timestamp()
            until, answer, failure = self._answers.get(name, (0, None, None))
            if now >= until:
                try:
                    until, answer, failure = now + seconds, ask(), None
                except Exception as exc:
                    until, answer, failure = now + FAILURE_LASTS, None, exc
                self._answers[name] = until, answer, failure
            if failure is not None:
                raise RuntimeError(str(failure)) from failure
            return answer

    def quotes(self) -> tuple:
        """Live prices of every instrument, see OandaMarketData.prices."""
        return self._keep(
            "quotes", QUOTES_LAST, lambda: self._market_data.prices(self._instruments)
        )

    def rules(self) -> dict:
        """Size and price rules per instrument. They hardly ever change."""
        return self._keep("rules", PAST_DAY_LASTS, self._market_data.instrument_rules)

    def half_hours(self, instrument: str) -> Candles:
        """The candles the council decides with, up to this moment."""
        now = self._clock()
        to_next_mark = BAR_SECONDS - now.timestamp() % BAR_SECONDS
        return self._keep(
            ("half hours", instrument),
            min(CANDLES_LAST, to_next_mark),
            lambda: self._live.upto(instrument, now),
        )

    def stored(self, instrument: str) -> Candles:
        """Everything in the price history, for days long ago."""
        return self._history.load(instrument)

    def track(self, instrument: str, opens: datetime, closes: datetime) -> list:
        """The way price went during a session, as (seconds, price) points."""
        now, start = self._clock().timestamp(), opens.timestamp()
        end = closes.timestamp()
        over = now > end + FINE_SECONDS

        def ask():
            rows = self._market_data.candles(
                instrument, start=opens, size=FINE,
                count=int((end - start) // FINE_SECONDS) + 1,
            )
            rows = [row for row in rows if start <= row[0] < end]
            if not rows:
                return []
            first = (start, rows[0][1])
            return [first] + [(min(row[0] + FINE_SECONDS, now), row[4]) for row in rows]

        return self._keep(
            ("track", instrument, start), PAST_DAY_LASTS if over else CANDLES_LAST, ask
        )
