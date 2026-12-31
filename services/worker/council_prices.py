"""Live prices joined to stored history, for everyone who looks at a market."""

from datetime import datetime, timedelta, timezone

from execution.council.day_table import Candles
from execution.council.history import join
from execution.council.live import recent_tail

_ASK_BACK = timedelta(days=5)  # covers a long weekend


class LiveCandles:
    def __init__(self, history, market_data):
        self._history = history
        self._market_data = market_data
        self._tails = {}

    def forget(self) -> None:
        """Start from stored history again, once a day after it has grown."""
        self._tails = {}

    def upto(self, instrument: str, now: datetime) -> Candles:
        """Recent months up to now. The last candle can be in progress."""
        if instrument not in self._tails:
            self._tails[instrument] = recent_tail(
                self._history.load(instrument), now
            )
        start, tail = now - _ASK_BACK, self._tails[instrument]
        if len(tail):  # after weeks switched off, ask from where history ends
            start = min(start, datetime.fromtimestamp(int(tail.time[-1]), timezone.utc))
        rows = self._market_data.candles(instrument, start=start)
        finished = [row for row in rows if row[6]]
        self._tails[instrument] = join(self._tails[instrument], finished)
        return join(self._tails[instrument], rows)
