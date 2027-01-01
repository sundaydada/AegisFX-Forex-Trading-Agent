"""The month end idea: its rule, its evening work on paper, and its yields."""

import urllib.error
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from execution.council import month_end
from execution.council.critic import judge_apprentice
from execution.council.day_table import Candles
from execution.council.journal import Journal
from execution.council.replay import unpack
from execution.council.settings import load_settings
from market_data.ten_year_yield import read_yields
from services.worker.council_month_end import (
    MODE, STAKE, MonthEndApprentice, month_ends, past_record, verdict,
)
from tests.council.helpers import made_up_candles

MARKETS = month_end.MARKETS
CANDLES = made_up_candles(5, start="2023-01-02", end="2024-08-10")
_DAYS = pd.bdate_range("2022-12-01", "2024-08-09")
YIELDS = pd.Series(
    4 + np.cumsum(np.random.default_rng(2).normal(0, 0.05, len(_DAYS))), _DAYS
)
TRADES = month_end.replay(CANDLES, YIELDS)


def utc(text: str) -> int:
    return int(pd.Timestamp(text, tz="UTC").timestamp())


def changed(candles: Candles, where, **factors) -> Candles:
    """The same candles with some prices multiplied."""
    fields = {
        name: np.where(where, getattr(candles, name) * factors.get(name, 1), getattr(candles, name))
        for name in ("open", "high", "low", "close", "spread")
    }
    return Candles(time=candles.time, **fields)


# When it is at work

def test_it_works_on_the_last_five_looks_before_the_final_one():
    worked = sorted({str(day.date()) for day in TRADES.day if str(day.date()) > "2024-05"})
    assert worked == [
        # Memorial Day, the 27th of May, is no full session and is not counted.
        "2024-05-23", "2024-05-24", "2024-05-28", "2024-05-29", "2024-05-30",
        "2024-06-21", "2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27",
        "2024-07-24", "2024-07-25", "2024-07-26", "2024-07-29", "2024-07-30",
    ]


@pytest.mark.parametrize(
    "month, days",
    [
        ("2026-11", "19 20 23 24 25 30"),   # Thanksgiving and the day after it
        ("2026-12", "22 23 28 29 30 31"),   # Christmas Eve and Christmas
        ("2027-01", "22 25 26 27 28 29"),
    ],
)
def test_holidays_are_left_out_of_the_count(month, days):
    sessions = month_end.sessions(f"{month}-01", pd.Period(month).end_time.normalize())
    assert " ".join(f"{day:%d}" for day in sessions[-6:]) == days


@pytest.mark.parametrize(
    "today, first, last",
    [
        (date(2026, 12, 31), date(2026, 12, 22), date(2026, 12, 31)),  # its last day
        (date(2027, 1, 1), date(2027, 1, 22), date(2027, 1, 29)),
        (date(2027, 1, 30), date(2027, 2, 19), date(2027, 2, 26)),     # a Saturday
    ],
)
def test_the_next_turn(today, first, last):
    assert month_end.next_turn(today) == (first, last)


def test_nothing_is_held_over_a_weekend_and_nothing_begins_on_friday_evening():
    opened = pd.to_datetime(TRADES.opened, unit="s")
    closed = pd.to_datetime(TRADES.closed, unit="s")
    for start, end in zip(opened, closed):
        friday = start.normalize() + pd.Timedelta(days=(4 - start.dayofweek) % 7)
        assert end <= friday + pd.Timedelta(hours=20) or start.dayofweek in (5, 6)
        assert not (start.dayofweek == 4 and start.hour >= 16)
    # After a look on a Friday it waits for the first price of the new week.
    fridays = TRADES[TRADES.day.dt.dayofweek == 4]
    assert len(fridays) >= 3
    assert (pd.to_datetime(fridays.opened, unit="s").dt.dayofweek == 0).all()


def test_the_weekend_after_thanksgiving_is_cut_out_too():
    """The look on that Wednesday is followed by the one on Monday."""
    start, end = utc("2024-11-27 20:30"), utc("2024-12-02 20:30")
    assert month_end._stretches(start, end, False) == [
        [start, utc("2024-11-29 20:00"), "weekend"],
        [utc("2024-12-01 23:00"), end, "next look"],
    ]
    friday = utc("2024-11-22 20:30")
    assert month_end._stretches(friday, utc("2024-11-25 20:30"), False) == [
        [utc("2024-11-24 23:00"), utc("2024-11-25 20:30"), "next look"],
    ]


def test_every_month_ends_by_plan_also_on_a_friday_in_winter():
    """Found on January 1, 2027: the last look on such a Friday comes half an
    hour after everything must be closed, and the month never ended."""
    final = TRADES.groupby(TRADES.day.dt.to_period("M")).tail(1)
    assert len(final) >= 12 and set(final.reason) <= {"month end", "stop"}
    (december,) = final[final.day == "2023-12-28"].itertuples()
    assert (december.reason, december.closed) == ("month end", utc("2023-12-29 20:00"))
    assert "month end" not in set(TRADES.drop(final.index).reason)


# What it does

def test_it_bets_against_the_lead_and_more_on_a_bigger_one():
    assert (TRADES.side == -np.sign(TRADES.lead)).all()
    assert TRADES["size"].between(0, 1).all() and TRADES["size"].max() > 0.5
    day = TRADES.day.iloc[-1]
    rising = CANDLES.time >= utc("2024-07-15")
    higher = month_end.replay(
        changed(CANDLES, rising, open=1.2, high=1.2, low=1.2, close=1.2), YIELDS
    )
    after = higher[higher.day == day].iloc[0]
    assert after.side == -1 and after["size"] == 1.0   # never more than a full stake
    assert after.lead == pytest.approx(TRADES[TRADES.day == day].iloc[0].lead + 0.2, abs=0.03)


def test_the_lead_by_hand():
    day = pd.Timestamp("2024-07-25")
    looks = month_end.sessions("2024-06-20", "2024-07-25")
    prices = {
        look: CANDLES.open[
            CANDLES.time == int((look + pd.Timedelta(hours=15.5)).tz_localize("America/New_York").timestamp())
        ][0]
        for look in looks
    }
    july = [look for look in looks if look.month == 7]
    before = dict(zip(looks[1:], looks))
    gained = sum(prices[look] / prices[before[look]] - 1 for look in july)
    # Every yield is known two looks later, so the bond runs from June 26 to July 23.
    known = [looks[list(looks).index(look) - 2] for look in [before[july[0]], *july]]
    level = [YIELDS[look] / 100 for look in known]
    bond = sum(-8.2 * (b - a) + a / 252 for a, b in zip(level, level[1:]))
    assert TRADES[TRADES.day == day].iloc[0].lead == pytest.approx(gained - bond, abs=1e-9)


def test_a_bond_loses_when_its_yield_rises():
    days = month_end.sessions("2024-03-04", "2024-03-15")
    yields = pd.Series([4.0] * 4 + [5.0] * 6, days)
    moves = month_end.bond_moves(yields, days).diff()
    jump = days[4 + month_end.PUBLISHED_AFTER]     # the 5% are published two looks later
    assert moves[jump] == pytest.approx(-0.082 + 0.04 / 252)
    assert moves[days[3 + 2]] == pytest.approx(0.04 / 252)
    late = month_end.bond_moves(yields.iloc[:6], days)
    assert late.notna().tolist() == [False] * 3 + [True] * 5 + [False] * 2


def test_the_replay_never_uses_the_future():
    moment = utc("2024-06-26 19:30")       # a look in the middle of the work
    earlier = TRADES[TRADES.opened <= moment]
    later = CANDLES.time > moment
    other = month_end.replay(
        changed(CANDLES, later, open=0.9, high=0.9, low=0.9, close=0.9),
        # That day's yield and the one before are published later still.
        YIELDS.where(YIELDS.index < "2024-06-25", 9.0),
    )
    other = other[other.opened <= moment]
    decided = ["day", "opened", "side", "size", "lead", "normal_day", "open_price", "stop_price"]
    pd.testing.assert_frame_equal(earlier[decided], other[decided])
    assert len(earlier) > 50
    ended = earlier.closed <= moment
    np.testing.assert_allclose(
        earlier.result_r[ended][:-1], other.result_r[ended][:-1]
    )


def test_every_entry_is_a_price_that_existed_at_that_moment():
    """Found on January 1, 2027: a first version bought on Sunday evening at
    Friday's closing price, because European markets still sleep then."""
    hour = pd.to_datetime(CANDLES.time, unit="s").hour
    sleeps_at_night = CANDLES.take((hour >= 7) & (hour < 21))
    trades = month_end.replay(sleeps_at_night, YIELDS)
    opening = dict(zip(sleeps_at_night.time, sleeps_at_night.open))
    assert all(opening[t.opened] == t.open_price for t in trades.itertuples())
    mondays = trades[trades.day.dt.dayofweek == 4]
    assert len(mondays) >= 3
    opened = pd.to_datetime(mondays.opened, unit="s")
    assert (opened.dt.dayofweek == 0).all() and (opened.dt.hour == 7).all()


# How it ends

def _one(side=1, normal=0.01, jump=None):
    """A trade from Tuesday's look to Wednesday's in a flat market."""
    time = np.arange(utc("2024-07-30 00:00"), utc("2024-08-01 00:00"), 1800)
    flat = np.full(len(time), 100.0)
    candles = Candles(time, flat.copy(), flat.copy(), flat.copy(), flat.copy(), np.full(len(time), 0.0002))
    if jump:
        where, price, opens_there = jump
        bar = np.searchsorted(time, utc(where))
        for name in ("low", "high", "close") + (("open",) if opens_there else ()):
            getattr(candles, name)[bar] = price
    return month_end._hold(
        candles, utc("2024-07-30 19:30"), utc("2024-07-31 19:30"), "next look", side, normal
    )


def test_a_stop_ends_the_trade_and_a_jump_costs_more():
    calm = _one()
    assert (calm["reason"], calm["close_price"], calm["nights"]) == ("next look", 100.0, 1)
    touched = _one(jump=("2024-07-31 09:00", 96.0, False))
    assert touched["stop_price"] == pytest.approx(97.0)      # three normal days of 1%
    assert touched["close_price"] == pytest.approx(97.0)
    assert touched["reason"] == "stop" and touched["closed"] == utc("2024-07-31 09:00")
    jumped = _one(jump=("2024-07-31 09:00", 96.0, True))
    assert jumped["close_price"] == 96.0
    above = _one(side=-1, jump=("2024-07-31 09:00", 104.0, True))
    assert above["stop_price"] == pytest.approx(103.0) and above["close_price"] == 104.0


def test_a_position_that_goes_on_pays_only_for_what_changes():
    day = pd.Timestamp("2024-07-29")
    trades = pd.DataFrame(
        {
            "day": [day, day, day], "opened": [0, 10, 20], "closed": [10, 20, 30],
            "side": [1, 1, -1], "size": [0.5, 0.8, 0.4], "lead": 0.0, "normal_day": 0.01,
            "open_price": 100.0, "stop_price": 97.0, "close_price": 100.0, "reason": "",
            "spread_in": 0.0002, "spread_out": 0.0002, "nights": 0,
        }
    )
    results = month_end._settle(trades).result_r
    half_spread = 0.0001 / 0.03                           # in R
    assert results[0] == pytest.approx(-half_spread)      # in, and then it goes on
    # Three tenths more are bought, then all is sold, because the side changes.
    assert results[1] == pytest.approx(-half_spread * (0.3 + 0.8) / 0.8)
    assert results[2] == pytest.approx(-half_spread * 2)


def test_a_trade_still_running_has_no_end():
    now = CANDLES.before(datetime(2024, 7, 25, 21, 40, tzinfo=timezone.utc))
    running = month_end.replay(now, YIELDS).iloc[-1]
    assert str(running.day.date()) == "2024-07-25"
    assert pd.isna(running.closed) and np.isnan(running.result_r)


def test_too_little_history_means_no_trades():
    short = made_up_candles(1, start="2024-05-01", end="2024-07-31")
    assert month_end.replay(short, YIELDS).empty


# The evening work

class _Prices:
    def prices(self, instruments):
        return {}, {"USD": 1.4, "EUR": 1.5, "GBP": 1.7}


class _Account:
    def snapshot(self):
        return type("Snapshot", (), {"nav": 100_000.0})()


class _Stored:
    """The prices on disk on one evening, the same in every market."""

    def __init__(self, now):
        self.seen = CANDLES.before(now)

    def load(self, instrument):
        return self.seen


@pytest.fixture
def trial(tmp_path, monkeypatch):
    """Evenings with the prices and yields of that moment, in one market."""
    journal = Journal(tmp_path / "journal.db")
    monkeypatch.setattr(month_end, "MARKETS", month_end.MARKETS[:1])

    def evening(day, *, yields=None):
        now = datetime.fromisoformat(f"{day}T21:40:00+00:00")
        published = YIELDS[YIELDS.index.date < now.date()]
        MonthEndApprentice(
            settings=load_settings(), journal=journal, history=_Stored(now),
            market_data=_Prices(), account=_Account(), say=lambda words: None,
            yields=yields or (lambda first_day: published[published.index.date >= first_day]),
        ).catch_up(now)

    yield journal, evening
    journal.close()


@pytest.fixture
def all_markets(trial, monkeypatch):
    monkeypatch.setattr(month_end, "MARKETS", MARKETS)
    return trial


def _compare(journal, since, until):
    """The journal's trades next to those of the replay."""
    live = pd.DataFrame(journal.finished(MODE))
    replayed = TRADES[(TRADES.opened >= utc(since)) & (TRADES.closed <= utc(until))]
    return live.sort_values("opened").reset_index(drop=True), replayed.reset_index(drop=True)


def test_evening_after_evening_it_makes_the_trades_of_the_replay(trial):
    journal, evening = trial
    for day in pd.bdate_range("2024-05-20", "2024-07-01"):
        evening(day.date())
    live, replayed = _compare(journal, "2024-05-20 21:40", "2024-07-01 21:40")
    assert len(live) == len(replayed) == 10
    assert live.day.tolist() == [str(day.date()) for day in replayed.day]
    assert live.close_reason.tolist() == replayed.reason.tolist()
    np.testing.assert_allclose(live.result_r, replayed.result_r, atol=1e-6)
    np.testing.assert_allclose(live.risk_fraction, STAKE * replayed["size"], rtol=1e-9)
    np.testing.assert_allclose(live.profit, live.result_r * live.risk_amount)
    assert not journal.open_trades(MODE)


def test_a_computer_that_was_off_changes_nothing(trial):
    journal, evening = trial
    evening(date(2024, 5, 20))
    evening(date(2024, 6, 25))     # back after five weeks, in the middle of a month end
    assert len(journal.open_trades(MODE)) == 1
    evening(date(2024, 6, 25))     # and started once more on the same evening
    evening(date(2024, 8, 9))
    live, replayed = _compare(journal, "2024-05-20 21:40", "2024-08-09 21:40")
    np.testing.assert_allclose(live.result_r, replayed.result_r, atol=1e-6)
    assert len(live) == len(replayed)


def test_the_trial_counts_only_what_comes_after_its_first_evening(trial):
    journal, evening = trial
    evening(date(2024, 6, 25))
    assert not journal.finished(MODE) and not journal.open_trades(MODE)
    evening(date(2024, 6, 26))
    assert {t["day"] for t in journal.open_trades(MODE)} == {"2024-06-26"}


def test_without_yields_nothing_is_written_and_the_next_evening_catches_up(trial):
    journal, evening = trial

    def silence(first_day):
        raise RuntimeError("the bond yields could not be read")

    evening(date(2024, 6, 20))
    with pytest.raises(RuntimeError, match="bond yields"):
        evening(date(2024, 6, 24), yields=silence)
    # Or the yields are there, but the newest are missing.
    evening(date(2024, 6, 25), yields=lambda first_day: YIELDS[first_day.isoformat():"2024-06-19"])
    assert {t["day"] for t in journal.open_trades(MODE) + journal.finished(MODE)} == {"2024-06-21"}
    evening(date(2024, 6, 26))
    days = {t["day"] for t in journal.open_trades(MODE) + journal.finished(MODE)}
    assert days == {"2024-06-21", "2024-06-24", "2024-06-25", "2024-06-26"}


def test_all_markets_together_stay_inside_the_approved_risk(all_markets):
    journal, evening = all_markets
    evening(date(2024, 7, 23))
    evening(date(2024, 7, 29))
    held = journal.open_trades(MODE)
    assert len(held) == 8
    assert sum(trade["risk_fraction"] for trade in held) <= 0.012 + 1e-9
    for trade in held:
        rate = {"USD": 1.4, "EUR": 1.5, "GBP": 1.7}[trade["pair"][-3:]]
        loss = abs(trade["open_price"] - trade["stop_price"]) * rate * trade["units"]
        assert loss == pytest.approx(trade["risk_amount"], rel=0.05)


def test_a_month_is_told_in_one_row(all_markets):
    journal, evening = all_markets
    assert month_ends(journal) == []
    evening(date(2024, 6, 20))
    evening(date(2024, 6, 26))
    (row,) = month_ends(journal)
    assert (row["month"], row["ended"], row["bought"] + row["sold"]) == ("2024-06", None, 8)
    evening(date(2024, 7, 31))
    july, june = month_ends(journal)
    assert (july["month"], june["month"], june["days"]) == ("2024-07", "2024-06", 5)
    assert june["ended"].startswith("2024-06-28")
    mine = [t for t in journal.finished(MODE) if t["day"] < "2024-07"]
    assert june["profit"] == pytest.approx(sum(t["profit"] for t in mine))
    judged = verdict(journal)
    assert judged["days"] == len({t["day"] for t in journal.finished(MODE)})
    assert "too early" in judged["verdict"]


def test_a_month_that_ends_on_a_friday_in_winter_is_over_too(trial):
    journal, evening = trial
    evening(date(2023, 12, 18))
    evening(date(2023, 12, 28))
    assert month_ends(journal)[0]["ended"] is None
    evening(date(2023, 12, 29))
    (december,) = month_ends(journal)
    assert december["ended"] == "2023-12-29T20:00:00+00:00"


def test_a_month_is_over_when_its_last_trade_is_closed_and_not_before(trial):
    journal, _ = trial

    def moment(text):
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

    def write(market, day, closed=None):
        number = journal.open_trade(
            mode=MODE, market=market, pair="", day=day, side=1, units=1.0,
            opened=moment(f"{day} 19:30"), asked_price=100.0, open_price=100.0,
            stop_price=97.0, risk_fraction=STAKE, risk_amount=10.0,
            request_id=f"{market}-{day}", broker_trade_id="", why={"lead": -0.01},
        )
        if closed:
            stop(number, closed)
        return number

    def stop(number, closed):
        journal.close_trade(
            number, closed=moment(closed), close_price=97.0, profit=-10.0,
            result_r=-1.0, close_reason="stop",
        )

    write(MARKETS[0], "2024-06-26", closed="2024-06-27 08:00")
    assert month_ends(journal)[0]["ended"] is None       # one more look will be traded
    write(MARKETS[0], "2024-06-27", closed="2024-06-28 10:00")
    late = write(MARKETS[4], "2024-06-27")
    assert month_ends(journal)[0]["ended"] is None       # its market has no price yet
    stop(late, "2024-06-28 09:00")
    assert month_ends(journal)[0]["ended"] == "2024-06-28T10:00:00+00:00"


def test_the_past_record_is_the_replay_of_all_markets_at_this_stake(monkeypatch):
    monkeypatch.setattr(month_end, "MARKETS", MARKETS[:2])   # both with the same prices
    stored = _Stored(datetime(2024, 8, 9, tzinfo=timezone.utc))
    record = unpack(past_record(load_settings(), stored, lambda first_day: YIELDS))
    assert str(record.index[-1].date()) == "2024-07-31"      # August is under way
    earned = (TRADES["size"] * TRADES.result_r).groupby(TRADES.day).sum()
    np.testing.assert_allclose(record[earned.index], 2 * STAKE * earned, atol=1e-7)
    assert (record.drop(earned.index) == 0).all() and len(record) > 200


def test_the_judge_weighs_a_small_bet_as_a_small_one():
    trades = [
        {"day": 1, "result_r": 1.0, "risk_fraction": STAKE},
        {"day": 2, "result_r": -1.0, "risk_fraction": STAKE / 10},
    ]
    assert judge_apprentice(trades, full_risk=STAKE)["average"] == pytest.approx(0.45)
    assert judge_apprentice(trades)["average"] == 0.0


# The yields

def _answer(text):
    return lambda address, timeout: text


def test_yields_are_read_and_bond_holidays_stay_empty():
    asked = []

    def fetch(address, timeout):
        asked.append(address)
        return "observation_date,DGS10\n2026-12-24,5.04\n2026-12-25,\n2026-12-28,5.04\n2026-12-29,.\n"

    found = read_yields(date(2026, 12, 24), fetch=fetch)
    assert asked == ["https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd=2026-12-24"]
    assert found.index[-1] == pd.Timestamp("2026-12-29")
    assert found.dropna().tolist() == [5.04, 5.04]


@pytest.mark.parametrize(
    "text",
    [
        "", "<html>Sorry</html>", "observation_date,DGS10\n", "observation_date,DGS2\n2026-12-24,5\n",
        "observation_date,DGS10\n2026-12-24,504\n", "observation_date,DGS10\n2026-12-24,high\n",
        "observation_date,DGS10\n2026-12-28,5\n2026-12-24,5\n", "observation_date,DGS10\n24.12.2026,5\n",
    ],
)
def test_an_answer_that_makes_no_sense_is_refused(text):
    with pytest.raises(RuntimeError, match="the bond yields"):
        read_yields(date(2026, 12, 24), fetch=_answer(text))


def test_a_silent_source_is_told_in_plain_words():
    def fetch(address, timeout):
        raise urllib.error.URLError("no route")

    with pytest.raises(RuntimeError, match="could not be read"):
        read_yields(date(2026, 12, 24), fetch=fetch)


def test_the_look_back_reaches_further_than_the_rule():
    from services.worker.council_month_end import _LOOK_BACK

    assert _LOOK_BACK >= timedelta(days=month_end._LEAD_DAYS * 7 / 5 + 120)
