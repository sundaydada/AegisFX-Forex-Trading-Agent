"""The price desk must be sparing: OANDA is asked seldom, also when it fails."""

from datetime import timedelta

import pytest

from dashboard.live.prices import CANDLES_LAST, FAILURE_LASTS, QUOTES_LAST, PriceDesk
from execution.council.day_table import BAR_SECONDS
from tests.council.helpers import made_up_candles, seen_at
from tests.live.helpers import utc

OPENS = utc(2024, 5, 22, 13, 30)


class Broker:
    def __init__(self, clock):
        self.clock, self.calls, self.broken = clock, [], False
        self.whole = made_up_candles(5)

    def prices(self, instruments):
        self.calls.append(tuple(instruments))
        if self.broken:
            raise RuntimeError("OANDA answered 503")
        return {"price": len(self.calls)}, {}

    def candles(self, instrument, *, start, size="M30", count=None):
        self.calls.append((size, count))
        if size == "M30":
            return [row for row in seen_at(self.whole, self.clock()) if row[0] >= start.timestamp()]
        first = int(start.timestamp())
        times = range(first, first + 300 * count, 300)
        return [
            (t, 100.0 + i, 0, 0, 101.0 + i, 0, True)
            for i, t in enumerate(times) if t <= self.clock().timestamp()
        ]


class History:
    def __init__(self, whole):
        self.whole = whole

    def load(self, instrument):
        return self.whole.before(OPENS)


@pytest.fixture
def desk():
    class Time:
        now = OPENS + timedelta(minutes=70)

    broker = Broker(lambda: Time.now)
    made = PriceDesk(History(broker.whole), broker, ["B", "A", "A"], clock=lambda: Time.now)
    made.time, made.broker = Time, broker
    return made


def test_quotes_are_shared_for_a_few_seconds(desk):
    first = desk.quotes()
    assert desk.quotes() is first and desk.broker.calls == [("A", "B")]
    desk.time.now += timedelta(seconds=QUOTES_LAST)
    assert desk.quotes() is not first and len(desk.broker.calls) == 2


def test_a_failure_is_kept_too_and_then_forgotten(desk):
    desk.broker.broken = True
    for _ in range(3):
        with pytest.raises(RuntimeError, match="OANDA answered 503"):
            desk.quotes()
    assert len(desk.broker.calls) == 1
    desk.broker.broken = False
    desk.time.now += timedelta(seconds=FAILURE_LASTS)
    assert desk.quotes()


def test_half_hours_are_asked_again_right_after_a_mark(desk):
    """An answer from just before a mark would show the old half hour."""
    desk.time.now = OPENS + timedelta(seconds=BAR_SECONDS - 2)
    before = desk.half_hours("A")
    desk.time.now += timedelta(seconds=3)
    after = desk.half_hours("A")
    assert int(after.time[-1]) - int(before.time[-1]) == BAR_SECONDS
    desk.time.now += timedelta(seconds=CANDLES_LAST - 1)
    assert desk.half_hours("A") is after


def test_the_track_starts_at_the_open_and_ends_now(desk):
    closes = OPENS + timedelta(hours=6.5)
    track = desk.track("A", OPENS, closes)
    assert track[0] == (OPENS.timestamp(), 100.0)
    assert track[1] == (OPENS.timestamp() + 300, 101.0)
    assert track[-1][0] == desk.time.now.timestamp()
    assert all(a[0] <= b[0] for a, b in zip(track, track[1:]))


def test_the_track_of_a_finished_day_is_asked_once(desk):
    closes = OPENS + timedelta(hours=1)
    first = desk.track("A", OPENS, closes)
    assert first[-1][0] == closes.timestamp()  # nothing after the close
    desk.time.now += timedelta(hours=3)
    assert desk.track("A", OPENS, closes) is first
