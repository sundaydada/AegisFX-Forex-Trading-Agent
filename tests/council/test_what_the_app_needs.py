"""Small additions to the engine that the app leans on."""

import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from execution.council.calendar import closed_all_day
from execution.council.journal import Journal
from execution.council.replay import pack_trust
from services.worker import council_wiring
from services.worker.council_books import result_at
from services.worker.council_night import NightShift
from tests.council.helpers import small_settings

NOW = datetime(2026, 12, 31, 15, tzinfo=timezone.utc)


@pytest.fixture
def journal(tmp_path):
    journal = Journal(tmp_path / "journal.db")
    yield journal
    journal.close()


# Holidays


@pytest.mark.parametrize(
    "calendar, day, name",
    [
        ("us", date(2027, 1, 1), "New Year's Day"),
        ("us", date(2023, 1, 2), "New Year's Day"),       # January 1 was a Sunday
        ("us", date(2022, 1, 1), "New Year's Day"),       # a Saturday is not moved
        ("us", date(2021, 12, 31), None),
        ("us", date(2026, 4, 3), "Good Friday"),
        ("us", date(2021, 12, 24), "Christmas Day"),      # December 25 was a Saturday
        ("us", date(2026, 4, 6), None),
        ("europe", date(2026, 4, 6), "Easter Monday"),
        ("europe", date(2026, 5, 1), "Labor Day"),
        ("us", date(2026, 5, 1), None),
        ("us", date(2026, 12, 31), None),
    ],
)
def test_the_app_knows_when_a_market_is_closed_all_day(calendar, day, name):
    assert closed_all_day(calendar, day) == name


# The journal


def test_decisions_can_be_asked_by_market_mode_and_day(journal):
    for slot, (mode, market, day) in enumerate(
        [("watch", "A", "2026-12-30"), ("watch", "A", "2026-12-31"),
         ("watch", "B", "2026-12-31"), ("apprentice", "A", "2026-12-31")]
    ):
        journal.decide(mode=mode, moment=NOW, market=market, day=day, slot=slot, support=0.1,
                       wanted=0, action="waits", reason="", price=1.0)

    def slots(**wanted):
        return [row["slot"] for row in journal.decisions(**wanted)]

    assert slots() == [3, 2, 1, 0]  # the latest first
    assert slots(limit=2) == [3, 2]
    assert slots(market="A") == [3, 1, 0]
    assert slots(mode="watch", market="A") == [1, 0]
    assert slots(mode="watch", market="A", day=pd.Timestamp("2026-12-31")) == [1]


def test_trades_can_be_asked_the_same_way(journal):
    for i, (mode, market) in enumerate([("watch", "A"), ("watch", "B"), ("apprentice", "A")]):
        journal.open_trade(
            mode=mode, market=market, pair="X/Y", day="2026-12-31", side=1, units=1,
            opened=NOW, asked_price=1, open_price=1, stop_price=0.9, risk_fraction=0.1,
            risk_amount=1, request_id=str(i), broker_trade_id="", why={},
        )
    assert [t["request_id"] for t in journal.trades()] == ["2", "1", "0"]
    assert [t["request_id"] for t in journal.trades(mode="watch")] == ["1", "0"]
    assert [t["request_id"] for t in journal.trades(mode="watch", market="A")] == ["0"]
    assert journal.trades(day="2026-12-30") == []


def test_the_days_with_a_plan_come_latest_first(journal):
    assert journal.plan_days() == []
    for day in ("2026-12-30", "2027-01-04", "2026-12-31"):
        journal.save_plan(day, {"A": {}, "B": {}})
    assert journal.plan_days() == ["2027-01-04", "2026-12-31", "2026-12-30"]


# Trust and results


def test_trust_is_averaged_by_month_for_markets_that_had_some():
    days = pd.to_datetime(["2026-11-02", "2026-11-03", "2026-12-01"])
    trust = pd.DataFrame({"A": [0.2, 0.4, 0.0], "B": [0.01, 0.02, 0.03]}, index=days)
    assert pack_trust(trust) == {"months": ["2026-11", "2026-12"], "trust": {"A": [0.3, 0.0]}}


@pytest.mark.parametrize("side, price, result", [(1, 105.0, 30.0), (1, 95.0, -30.0), (-1, 95.0, 30.0)])
def test_the_result_of_a_trade_at_a_price(side, price, result):
    trade = {
        "side": side, "units": 3.0, "open_price": 100.0, "asked_price": 100.0,
        "stop_price": 100.0 - side * 10, "why": '{"loss_per_unit": 20.0}',
    }
    assert result_at(trade, price) == pytest.approx(result)


# Progress and the lock


def test_learning_tells_how_far_it_is(journal):
    night = NightShift.__new__(NightShift)  # only what telling the progress needs
    night.journal, night.settings, night.clock = journal, small_settings("SPX500_USD:US"), lambda: NOW
    night._tell_progress(1)
    assert journal.fact("learning") == {"done": 1, "of": 1, "moment": NOW.isoformat()}


def test_the_lock_can_be_seen_without_taking_it(tmp_path):
    assert not council_wiring.is_council_running(tmp_path)  # no file yet
    lock = council_wiring.OnlyOne(tmp_path / council_wiring.LOCK_NAME)
    assert council_wiring.is_council_running(tmp_path)
    with pytest.raises(SystemExit, match="already running"):
        council_wiring.OnlyOne(tmp_path / council_wiring.LOCK_NAME)
    lock.release()
    assert not council_wiring.is_council_running(tmp_path)
    council_wiring.OnlyOne(tmp_path / council_wiring.LOCK_NAME).release()


def test_a_council_that_was_killed_leaves_no_lock_behind(tmp_path):
    code = (
        "import sys, time; from services.worker.council_wiring import OnlyOne;"
        "lock = OnlyOne(sys.argv[1]); print('held', flush=True); time.sleep(60)"
    )
    path = tmp_path / council_wiring.LOCK_NAME
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(path)], cwd=council_wiring.ROOT, stdout=subprocess.PIPE
    )
    try:
        assert holder.stdout.readline().strip() == b"held"
        assert council_wiring.is_council_running(tmp_path)
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    deadline = datetime.now() + timedelta(seconds=5)
    while council_wiring.is_council_running(tmp_path) and datetime.now() < deadline:
        pass
    assert not council_wiring.is_council_running(tmp_path)
