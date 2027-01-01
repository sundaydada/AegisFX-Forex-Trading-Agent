"""The journal, the price cache, the price reader and the critic."""

import re
import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from brokers.oanda_market_data import OandaMarketData
from execution.council.critic import (
    describe_shift, explain_loss, judge_apprentice, judge_edge, judge_execution, style,
    write_review,
)
from execution.council.history import PriceHistory, empty, join, usual_spread
from execution.council.inventor import Invention
from execution.council.journal import Journal
from execution.council.replay import by_year, figures, pack, unpack, worst_fall
from execution.council.settings import load_settings
from tests.council.helpers import made_up_candles, rows_of

NOW = datetime(2026, 3, 4, 15, 0, 4, tzinfo=timezone.utc)
TRADE = dict(
    mode="watch", market="SPX500_USD:US", pair="SPX500/USD", side=1, units=0.5,
    asked_price=6000.0, open_price=6000.0, stop_price=5960.0, risk_fraction=0.003,
    risk_amount=300.0, broker_trade_id="",
)


@pytest.fixture
def journal(tmp_path):
    book = Journal(tmp_path / "journal.db")
    yield book
    book.close()


def _trade(journal, name, **changes):
    return journal.open_trade(
        why={"loss_per_unit": 1.0}, opened=NOW, day=NOW.date(),
        **{**TRADE, "request_id": name, **changes},
    )


def _close(journal, trade_id, profit, *, hours=1, reason="stop"):
    journal.close_trade(
        trade_id, closed=NOW + timedelta(hours=hours), close_price=5960.0,
        profit=profit, result_r=profit / 300, close_reason=reason,
    )


# The journal

def test_a_trade_is_written_once_and_closed_once(journal):
    first = _trade(journal, "a")
    with pytest.raises(sqlite3.IntegrityError):
        _trade(journal, "a")
    assert [t["id"] for t in journal.open_trades("watch")] == [first]
    assert journal.open_trades("practice") == []
    _close(journal, first, -300.0)
    _close(journal, first, 999.0)  # a second close changes nothing
    assert journal.open_trades("watch") == []
    assert [t["profit"] for t in journal.finished("watch")] == [-300.0]


def test_one_decision_per_mark_and_mode(journal):
    options = dict(
        moment=NOW, market="A", day="2026-03-04", slot=3, support=0.1, wanted=0,
        action="waits", reason="calm", price=1.0,
    )
    journal.decide(mode="watch", **options)
    journal.decide(mode="watch", **{**options, "reason": "written twice"})
    assert [d["reason"] for d in journal.decisions()] == ["calm"]
    assert journal.was_decided("watch", "A", "2026-03-04", 3)
    assert not journal.was_decided("practice", "A", "2026-03-04", 3)


def test_births_come_back_exactly_and_are_kept_forever(journal):
    seats = [np.arange(10) / 7, np.arange(10) / 3]
    eve = pd.Timestamp("2026-01-05")
    births = [Invention(seat=s, born=eve, row=9) for s in seats]
    assert journal.save_births("A", births) == 2
    other = [Invention(seat=seats[1], born=eve, row=9)]
    assert journal.save_births("A", other) == 0  # that day is already written
    back = journal.known_births("A")[eve.date()]
    np.testing.assert_array_equal(back, seats)


def test_only_days_with_a_review_count_as_days_at_work(journal):
    for day in ("2026-03-04", "2026-03-05"):
        journal.decide(
            mode="watch", moment=NOW, market="A", day=day, slot=1, support=0,
            wanted=0, action="waits", reason="", price=1,
        )
    journal.save_review("2026-03-04", written=NOW, story="", facts={"gaps": {}})
    assert journal.days_at_work("watch") == ["2026-03-04"]
    assert journal.days_at_work("practice") == []


def test_a_reader_cannot_write(journal):
    reader = Journal(journal.path, read_only=True)
    with pytest.raises(sqlite3.OperationalError):
        reader.set_fact("x", 1)
    reader.close()


# The price cache

class _Prices:
    """Answers like the price reader, at most 1000 candles at a time."""

    def __init__(self, candles):
        self.rows = rows_of(candles)
        self.rows[-1] = (*self.rows[-1][:6], False)  # still in progress

    def candles(self, instrument, *, start):
        first = start.timestamp()
        return [row for row in self.rows if row[0] >= first][:1000]


def test_the_cache_fills_grows_and_survives(tmp_path):
    candles = made_up_candles(end="2024-04-01")
    history = PriceHistory(tmp_path)
    assert len(history.load("X")) == 0
    first = datetime(2024, 1, 1, tzinfo=timezone.utc)
    filled = history.update("X", _Prices(candles), first_day=first)
    assert len(filled) == len(candles) - 1  # the unfinished candle is left out
    again = PriceHistory(tmp_path).load("X")
    np.testing.assert_array_equal(again.close, candles.close[:-1])
    np.testing.assert_array_equal(again.spread, candles.spread[:-1])


def test_stored_candles_are_never_rewritten():
    candles = made_up_candles(end="2024-01-05")
    rows = rows_of(candles)
    stored = join(empty(), rows[:50])
    revised = [(row[0], 1.0, 1.0, 1.0, 1.0, 0.0, True) for row in rows[:50]]
    assert join(stored, revised) is stored
    assert len(join(stored, rows[45:60])) == 60
    with pytest.raises(ValueError, match="in order"):
        join(stored, [rows[70], rows[60]])


def test_spread_is_measured_inside_the_session_and_with_care():
    session = load_settings().market("SPX500_USD:US").session
    candles = made_up_candles(end="2024-06-01")
    local = pd.to_datetime(candles.time, unit="s", utc=True).tz_convert("America/New_York")
    candles.spread[:] = 0.01                                       # night
    day = (local.hour >= 10) & (local.hour < 15)
    candles.spread[day] = 0.0001
    assert usual_spread(candles, session) < 0.003
    late = np.asarray(day) & (candles.time > candles.time[-1] - 10 * 86400)
    before = usual_spread(candles, session)
    candles.spread[late] = 0.0009                                  # lately dearer
    assert usual_spread(candles, session) > before


# The price reader

class _Reader(OandaMarketData):
    def __init__(self, reply):
        super().__init__(api_key="k", account_id="a")
        self.reply, self.asked = reply, []

    def _get(self, path, **query):
        self.asked.append((path, query))
        return self.reply


def test_the_price_reader_has_no_way_to_trade(monkeypatch):
    methods = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"instruments": []}'

    def fake(request, timeout):
        methods.append((request.get_method(), request.full_url, request.data))
        return Reply()

    monkeypatch.setattr("urllib.request.urlopen", fake)
    OandaMarketData(api_key="k", account_id="a").instrument_rules()
    assert methods == [
        ("GET", "https://api-fxpractice.oanda.com/v3/accounts/a/instruments", None)
    ]
    names = " ".join(dir(OandaMarketData)).lower()
    assert not any(word in names for word in ("order", "close", "buy", "sell", "post"))


def test_candles_are_read_and_checked():
    side = dict(o="99.9", h="101.9", l="97.9", c="100.9")
    candle = {
        "time": "2026-03-04T14:30:00.000000000Z", "complete": True,
        "mid": dict(o="100", h="102", l="98", c="101"),
        "bid": side, "ask": {**side, "c": "101.1"},
    }
    reader = _Reader({"candles": [candle]})
    (row,) = reader.candles("SPX500_USD", start=NOW)
    assert row[1:5] == (100, 102, 98, 101) and row[6] is True
    assert row[5] == pytest.approx(0.2 / 101)
    assert reader.asked[0][1]["from"] == "2026-03-04T15:00:04Z"
    candle["mid"]["h"] = "99"
    with pytest.raises(ValueError, match="does not add up"):
        reader.candles("SPX500_USD", start=NOW)


def test_prices_and_home_rates():
    reader = _Reader(
        {
            "prices": [
                {"instrument": "DE30_EUR", "time": "2026-03-04T15:00:00.1Z",
                 "bids": [{"price": "19999"}], "asks": [{"price": "20001"}], "tradeable": True},
                {"instrument": "HK33_HKD", "time": "2026-03-04T15:00:00.1Z", "bids": [], "asks": []},
            ],
            "homeConversions": [{"currency": "EUR", "accountLoss": "1.6", "accountGain": "1.5"}],
        }
    )
    prices, rates = reader.prices(["DE30_EUR", "HK33_HKD"])
    assert set(prices) == {"DE30_EUR"}  # no price, no entry
    assert prices["DE30_EUR"].spread == pytest.approx(0.0001)
    assert rates == {"EUR": 1.6}


# The critic

def test_the_critic_brakes_only_on_large_and_unlikely_shortfalls():
    noise = np.random.default_rng(0).normal(0, 0.05, 60)
    assert judge_execution(noise).brake == 1
    assert judge_execution([-1.0] * 9).brake == 1       # too few to judge
    assert judge_execution(noise - 0.5).brake == 0      # clearly broken
    assert judge_execution(noise - 0.05).brake == 1     # small, ordinary friction
    assert judge_execution(noise + 5.0).brake == 1      # never above the plan
    shaky = np.tile([-1.2, 0.8, -0.6, 0.1], 4)
    assert judge_execution(shaky).brake in (0.5, 1)


def _record(*averages):
    """Daily results, two years for each average, with the same ups and downs."""
    noise = np.random.default_rng(0).normal(0, 0.005, 522)
    noise -= noise.mean()
    results = np.concatenate([noise + average for average in averages])
    return pd.Series(results, pd.bdate_range(end="2026-12-30", periods=len(results)))


def test_the_critic_asks_whether_the_edge_is_still_alive():
    good, bad = 0.0004, -0.0004
    assert judge_edge(_record(good, good)) is None  # too few years to compare
    assert judge_edge(_record(good)[:0]) is None

    steady = judge_edge(_record(good, good, good, good))
    assert steady.chance == pytest.approx(0.5, abs=0.05) and not steady.fading
    assert "within the usual ups and downs" in steady.words

    weaker = judge_edge(_record(good, good, good, 0))
    assert weaker.fading and weaker.recent == pytest.approx(0, abs=0.01)
    assert "bad luck, or the edge is fading" in weaker.words

    dead = judge_edge(_record(good, good, good, bad))
    assert "less than once in 100" in dead.words and "A person should decide" in dead.words


def test_a_healthy_edge_is_rarely_called_dead():
    random = np.random.default_rng(1)
    days = pd.bdate_range("2012-01-02", "2026-12-30")
    chances = np.array([
        judge_edge(pd.Series(random.normal(0.0003, 0.0045, len(days)), days)).chance
        for _ in range(400)
    ])
    assert np.mean(chances < 0.025) < 0.05


def test_a_loss_is_explained_from_facts():
    one = [{"side": 1, "close_reason": "stop"}]
    faded = [{"side": 1, "close_reason": "the votes no longer support it"}]
    both = [{"side": 1, "close_reason": "stop"}, {"side": -1, "close_reason": "stop"}]
    assert "both ways" in explain_loss(both, gap=0, calm=1)
    assert "stop" in explain_loss(one, gap=0, calm=1)
    assert "gap" in explain_loss(faded, gap=1.4, calm=1)
    assert "quiet" in explain_loss(faded, gap=0.1, calm=0.5)
    assert "normal cost" in explain_loss(faded, gap=0.1, calm=1)


def test_a_change_of_style_is_put_into_words():
    seats = np.array([[7, 1.0, 0] + [0] * 7, [60, 2.0, 2] + [0] * 7], float)
    quick, slow = style(seats, np.array([1, 0])), style(seats, np.array([0, 1]))
    assert "further back" in describe_shift(quick, slow)
    assert "recent" in describe_shift(slow, quick)
    assert describe_shift(quick, quick) == ""


def _row(**changes):
    look = {"look": 20, "band": 1.5, "fade_exit": 0.3, "average_exit": 0.3, "hold_exit": 0.4}
    return {"risk": 0.003, "trust": 0.5, "style": look, **changes}


def _review(**changes):
    options = dict(
        day=NOW, names={"A": "Alpha", "B": "Beta"}, trades=[], replayed={}, weather={},
        before={"A": _row(), "B": _row()}, after={"A": _row(), "B": _row(risk=0, trust=0.1)},
        newcomers={}, verdict=judge_execution([]), edge=None,
        apprentices={"One buys": judge_apprentice([]), "One bets": judge_apprentice([])},
        currency="CAD", drawdown=0.05, mode="watch",
    )
    return write_review(**{**options, **changes})


def test_the_review_tells_the_truth_about_a_bad_day():
    trades = [
        {"market": "A", "profit": -300.0, "result_r": -1.0, "side": 1, "close_reason": "stop"}
    ]
    edge = judge_edge(_record(0.0004, 0.0004, 0.0004, 0))
    story, facts = _review(trades=trades, replayed={"A": -0.98, "B": 0.5}, edge=edge)
    assert "I made 1 trade on paper, without real orders, for a result of -300.00 CAD." in story
    assert "Alpha: 1 trade lost 300.00 CAD, 100% of what a trade risks." in story
    assert "Alpha: the breakout failed" in story
    assert "Beta: I missed a trade the replay made (+50% of what a trade risks)." in story
    assert "Beta: I trust it less, 50% to 10%" in story
    assert "On the next trading day I may trade Alpha." in story
    assert "5.0% below its highest value" in story
    assert facts["gaps"] == {"A": pytest.approx(-0.02), "B": pytest.approx(-0.5)}
    assert edge.words in story
    assert facts["profit"] == -300.0 and facts["edge_chance"] == edge.chance


def test_the_review_of_a_quiet_day_claims_nothing():
    story, facts = _review()
    assert "I made no trades today." in story
    assert "nothing to compare yet" in story and "too few years to say" in story
    assert facts["trades"] == 0 and facts["gaps"] == {}


def test_the_review_needs_no_dictionary():
    trades = [
        {"market": "B", "profit": 150.0, "result_r": 0.5, "side": 1, "close_reason": "x"},
        {"market": "B", "profit": -30.0, "result_r": -0.1, "side": 1, "close_reason": "x"},
    ]
    practised = [{"day": f"2026-10-{n:02}", "result_r": 0.2} for n in range(1, 13)]
    story, facts = _review(
        trades=trades, replayed={"B": 0.75}, verdict=judge_execution([-0.02, 0.0]),
        after={"A": _row(risk=0.001), "B": _row(risk=0.003)},
        apprentices={"One buys": judge_apprentice(practised), "One bets": judge_apprentice([])},
    )
    assert "I made 2 trades on paper" in story and "+120.00 CAD" in story
    assert "Beta: 2 trades gained 120.00 CAD, 40% of what a trade risks." in story
    assert "Beta: worse than the replay by 35% of what a trade risks." in story
    assert "Over 2 comparisons with the replay the average difference is -1% of" in story
    assert "One buys. After 12 trades its average day brought +20% of what a trade risks" in story
    assert "One bets. It has not finished a trade yet." in story
    assert not re.search(r"\d R\b", story)   # a unit that only traders know
    # The day after this one can be a holiday or the weekend.
    assert "tomorrow" not in story.lower()
    # The market with the most money comes first.
    assert "On the next trading day I may trade Beta and Alpha." in story
    assert facts["funded"] == ["B", "A"]

    better, _ = _review(trades=trades, replayed={"B": 0.1})
    assert "Beta: better than the replay by 30% of what a trade risks." in better
    nobody, _ = _review(after={"A": _row(risk=0), "B": _row(risk=0)})
    assert "No market has earned any money to trade with." in nobody


# Figures

def test_figures_match_a_count_by_hand():
    days = pd.to_datetime(["2025-12-30", "2025-12-31", "2026-01-02", "2026-01-05"])
    record = pack(pd.Series([0.10, -0.20, 0.05, 0.01], days))
    pd.testing.assert_series_equal(
        unpack(record), pd.Series([0.10, -0.20, 0.05, 0.01], days), check_freq=False
    )
    first, second = by_year(record)
    assert first["result"] == pytest.approx(1.1 * 0.8 - 1)
    assert first["worst_fall"] == pytest.approx(0.2)
    assert second["worst_fall"] == 0
    assert figures(record)["worst_fall"] == pytest.approx(0.2)
    assert worst_fall(pd.Series([-0.1, 0.5])) == pytest.approx(0.1)
