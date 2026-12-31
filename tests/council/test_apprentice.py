"""The idea on trial: its rule, its live work on paper, and its judge."""

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from brokers.oanda_market_data import LivePrice
from execution.council import weak_close
from execution.council.critic import judge_apprentice
from execution.council.day_table import Candles, build_day_table
from execution.council.history import PriceHistory
from execution.council.journal import Journal
from execution.council.settings import load_settings
from execution.instrument_rules import InstrumentRules
from services.worker.council_apprentice import MODE, Apprentice
from services.worker.council_prices import LiveCandles
from tests.council.helpers import made_up_candles, seen_at

SETTINGS = load_settings()
SESSION = SETTINGS.market("SPX500_USD:US").session
CANDLES = made_up_candles(5, end="2024-08-01")


# The rule

@pytest.mark.parametrize(
    "day, ahead",
    [
        (date(2026, 3, 4), 1),     # an ordinary Wednesday
        (date(2026, 3, 6), 3),     # Friday
        (date(2026, 4, 2), 4),     # Thursday before Good Friday
        (date(2026, 11, 25), 5),   # Thanksgiving and the short day after it
        (date(2026, 12, 23), 5),   # a short Christmas Eve, then Friday Christmas
        (date(2026, 12, 31), 4),   # New Year's Day is a Friday
        (date(2021, 12, 22), 5),   # Christmas on a Saturday is kept on Friday
        (date(2022, 12, 30), 4),   # New Year's Day on a Sunday is kept on Monday
    ],
)
def test_days_to_the_next_full_session(day, ahead):
    assert weak_close.days_to_next_session(day) == ahead


@pytest.mark.parametrize(
    "strength, held, ahead, action",
    [
        (0.19, False, 1, "buy"), (0.2, False, 1, "wait"), (0.19, False, 3, "wait"),
        (0.19, True, 1, "hold"), (0.8, True, 1, "hold"), (0.81, True, 1, "sell"),
        (0.5, True, 3, "sell"), (0.9, False, 1, "wait"),
    ],
)
def test_the_published_rule(strength, held, ahead, action):
    assert weak_close.decide(strength, held=held, days_ahead=ahead) == action


def test_closing_strength_by_hand():
    table = build_day_table(CANDLES, SESSION)
    strength = weak_close.closing_strength(table)
    row = 30
    low, high = table.low[row].min(), table.high[row].max()
    assert strength[row] == pytest.approx((table.close[row, -1] - low) / (high - low))
    short = table.days.get_loc(pd.Timestamp("2024-07-03"))
    assert np.isnan(strength[short])


def test_the_replay_never_uses_the_future():
    whole = weak_close.replay(CANDLES, SESSION, cost=1e-4, yearly_rate=0.05)
    cut = whole.closed.iloc[len(whole) // 2]
    later = CANDLES.time >= pd.Timestamp(cut, tz="America/New_York").timestamp() + 86400
    changed = {
        name: np.where(later, getattr(CANDLES, name) * 0.9, getattr(CANDLES, name))
        for name in ("open", "high", "low", "close")
    }
    other = weak_close.replay(
        Candles(time=CANDLES.time, spread=CANDLES.spread, **changed), SESSION,
        cost=1e-4, yearly_rate=0.05,
    )
    mine, theirs = whole[whole.closed <= cut], other[other.closed <= cut]
    pd.testing.assert_frame_equal(mine, theirs)
    assert len(mine) > 5


def test_nothing_is_held_over_a_weekend():
    trades = weak_close.replay(CANDLES, SESSION, cost=1e-4, yearly_rate=0.05)
    assert (trades.nights <= 4).all()
    assert (trades.opened.dt.dayofweek < 4).all()
    assert set(trades.reason) >= {"strong close", "stop"}
    assert trades.result_r.min() > -1.8  # a gap can cost more than the stop


# At work on paper

class _World:
    now, spread, tradeable = None, 1e-4, True

    def candles(self, instrument, *, start):
        return [r for r in seen_at(CANDLES, self.now) if r[0] >= start.timestamp()]

    def prices(self, instruments):
        begun = np.flatnonzero(CANDLES.time <= self.now.timestamp())[-1]
        price = CANDLES.open[begun]
        half = price * self.spread / 2
        quote = LivePrice(instruments[0], price - half, price + half, self.now, self.tradeable)
        return {instruments[0]: quote}, {"USD": 1.4}


class _Account:
    def snapshot(self):
        return type("Snapshot", (), {"nav": 100_000.0})()


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setattr(weak_close, "MARKETS", ("SPX500_USD:US",))
    world, journal = _World(), Journal(tmp_path / "journal.db")
    history = PriceHistory(tmp_path / "prices")
    history.save("SPX500_USD", CANDLES.before(datetime(2024, 5, 1, tzinfo=timezone.utc)))

    def hire():
        return Apprentice(
            settings=SETTINGS, journal=journal, market_data=world,
            candles=LiveCandles(history, world),
            rules={"SPX500_USD": InstrumentRules("SPX500/USD", 2, 1, 0.01, 1e3, 0.12, -0.05)},
            account=_Account(), stop_slippage=5e-5, say=lambda words: None,
        )

    yield world, journal, hire
    journal.close()


def _work(world, apprentice, first, last):
    """A look every half hour, day and night, and one just after it."""
    for moment in pd.date_range(first, last, freq="30min", tz="UTC"):
        world.now = (moment + pd.Timedelta(seconds=5)).to_pydatetime()
        apprentice.look(world.now)


def test_live_paper_trades_equal_the_replay(trial):
    world, journal, hire = trial
    _work(world, hire(), "2024-05-06", "2024-07-20")
    live = pd.DataFrame(journal.finished(MODE))
    replayed = weak_close.replay(CANDLES, SESSION, cost=1e-4, yearly_rate=0.05)
    replayed = replayed[(replayed.opened >= "2024-05-06") & (replayed.closed <= "2024-07-19")]
    assert len(replayed) >= 6
    assert live.day.tolist() == [str(d.date()) for d in replayed.opened]
    # In summer the Friday close and the weekend rule fall on the same minute.
    same = {"long break": "weekend"}
    assert live.close_reason.replace(same).tolist() == replayed.reason.replace(same).tolist()
    np.testing.assert_allclose(live.result_r, replayed.result_r, atol=0.02)


def test_an_apprentice_that_was_away_over_the_weekend_goes_flat(trial):
    world, journal, hire = trial
    apprentice = hire()
    start = pd.Timestamp("2024-05-06", tz="UTC")
    while not journal.open_trades(MODE):
        _work(world, apprentice, start.tz_localize(None), (start + pd.Timedelta(hours=23)).tz_localize(None))
        start += pd.Timedelta(days=1)
    (trade,) = journal.open_trades(MODE)
    opened = datetime.fromisoformat(trade["opened"])
    monday = opened + timedelta(days=7 - opened.weekday())
    world.now = monday.replace(hour=1, minute=0)
    hire().look(world.now)
    assert not journal.open_trades(MODE)
    assert journal.finished(MODE)[-1]["close_reason"] == "weekend"


def test_no_price_means_no_trade_and_a_shut_market_is_tried_again(trial):
    world, journal, hire = trial
    world.tradeable = False
    _work(world, hire(), "2024-05-06", "2024-06-01")
    assert not journal.open_trades(MODE) and not journal.finished(MODE)
    assert {d["action"] for d in journal.decisions()} == {"waits"}


# Its judge

def _record(results):
    return [{"day": i, "result_r": r} for i, r in enumerate(results)]


def test_the_judge_waits_and_then_decides():
    good = np.random.default_rng(0).normal(0.5, 1, 130)
    assert "too early" in judge_apprentice(_record(good[:59]))["verdict"]
    assert "convincing" in judge_apprentice(_record(good))["verdict"]
    assert "does not work" in judge_apprentice(_record(-good))["verdict"]
    assert judge_apprentice([])["trades"] == 0


def test_four_trades_on_one_day_are_one_bet():
    trades = [{"day": day, "result_r": 1.0} for day in range(20) for _ in range(4)]
    verdict = judge_apprentice(trades)
    assert (verdict["trades"], verdict["days"]) == (80, 20)
    assert "too early" in verdict["verdict"]


def test_a_worthless_idea_is_rarely_called_convincing():
    """Judged every evening for two years, across 400 worthless ideas."""
    random, fooled = np.random.default_rng(1), 0
    for _ in range(400):
        record = _record(random.normal(0, 1, 480))
        fooled += any(
            "convincing" in judge_apprentice(record[:count])["verdict"]
            for count in (60, 119, 120, 239, 240, 479, 480)
        )
    assert fooled / 400 < 0.10
