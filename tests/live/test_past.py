"""Trades, diary and track record, from a made up journal."""

import json
from dataclasses import replace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from dashboard.live import past
from execution.council.replay import pack
from tests.live.helpers import PAID, START, month_end_at_work, utc


def _plain(answer):
    return json.loads(json.dumps(answer, allow_nan=False))


# Trades


def test_no_journal_is_an_empty_page_and_no_problem(world, tmp_path):
    sources = replace(world.sources(), journal=tmp_path / "nothing.db")
    assert past.trades(sources) == {"headline": "There is no trade yet.", "rows": []}
    assert past.diary(sources)["entries"] == []
    assert past.record(sources) == {"ready": False}


def test_trades_come_latest_first_with_the_apprentice_apart(world):
    world.trade(world.mark(1), closed=world.mark(2), profit=25.0)
    world.trade(world.mark(3))
    world.trade(world.mark(2), closed=world.mark(3), profit=9.0, side=1, mode="apprentice", reason="strong close")
    answer = _plain(past.trades(world.sources()))
    assert answer["headline"] == "One finished trade. It gained 25 CAD. One more is open."
    assert [row["when"] for row in answer["rows"]] == ["today, 11:00 am", "today, 10:30 am", "today, 10:00 am"]
    assert [row["apprentice"] for row in answer["rows"]] == [False, True, False]
    open_row, apprentice, closed = answer["rows"]
    assert open_row["until"] == "" and open_row["close_price"] is None
    assert apprentice["why"] == "The index closed strongly, as hoped."
    assert closed["until"] == "10:30 am" and closed["open_price"] == "5,000.0"
    assert answer["month_ends"] == []


def test_the_second_apprentice_gets_one_row_for_each_month(world):
    month_end_at_work(world)
    answer = _plain(past.trades(world.sources()))
    assert answer["headline"] == "There is no trade yet." and answer["rows"] == []
    may, april = answer["month_ends"]
    assert april == {
        "month": "April 2024", "did": "sold two stock indices and bought one",
        "why": "On average they were 1.0% ahead of a ten year bond.", "result": 90.0, "over": True,
    }
    assert (may["month"], may["did"], may["over"]) == ("May 2024", "bought one stock index", False)
    assert may["why"] == "On average they were 2.1% behind a ten year bond." and may["result"] == 0


# The diary


def test_the_diary_is_cut_into_parts_with_the_latest_evening_first(world):
    for day, story in (("2024-05-20", "What happened\nNothing."), ("2024-05-21", "A\none\n-2\n\nB\nthree")):
        world.journal.save_review(day, written=world.now, story=story, facts={})
    answer = _plain(past.diary(world.sources()))
    assert [entry["date"] for entry in answer["entries"]] == ["Tuesday, May 21, 2024", "Monday, May 20, 2024"]
    assert answer["entries"][0]["parts"] == [
        {"title": "A", "lines": ["one", "\u22122"]}, {"title": "B", "lines": ["three"]},
    ]


@pytest.mark.parametrize(
    "now, due",
    [
        (utc(2024, 5, 22, 15), "today, soon after 5:40 pm"),
        (utc(2024, 5, 22, 22), "tomorrow, soon after 5:40 pm"),
        (utc(2024, 5, 24, 22), "on Monday, soon after 5:40 pm"),
    ],
)
def test_the_next_entry_is_due_on_the_next_evening_of_a_weekday(world, now, due):
    world.now = now
    assert past.diary(world.sources())["next"] == f"The next entry is due {due}."


# The track record


def test_the_expected_range_counts_every_stretch():
    returns = np.array([0.01, -0.02, 0.03, 0.0])
    found = past.expected_range(returns, days=2)
    two_days = [1.01 * 0.98 - 1, 0.98 * 1.03 - 1, 1.03 * 1.0 - 1]
    assert found["middle"][:2] == [0.0, 0.005]
    assert found["middle"][2] == pytest.approx(np.median(two_days), abs=1e-5)
    assert found["low"][2] == pytest.approx(np.percentile(two_days, 5), abs=1e-5)
    assert found["low"][1] <= found["middle"][1] <= found["high"][1]
    assert len(past.expected_range(returns, days=60)["low"]) == 5  # not longer than the replay


def test_the_record_compares_live_days_with_the_replay(world):
    random = np.random.default_rng(3)
    days = pd.bdate_range("2021-01-04", "2024-05-21")
    replay = pd.Series(random.normal(0.0004, 0.004, len(days)), index=days)
    world.journal.set_fact("replay", pack(replay))
    world.journal.set_fact("trust_by_month", {"months": ["2024-04", "2024-05"], "trust": {
        "EUR_USD:LON": [0.1, 0.0], "SPX500_USD:US": [0.5, 0.9]}})
    world.decide(1, "sold")
    world.trade(world.mark(1), closed=world.mark(3), profit=-250.0)
    answer = _plain(past.record(world.sources()))
    assert answer["ready"]
    assert answer["live"] == [{"day": None, "result": 0.0}, {"day": "2024-05-22", "result": -250 / START}]
    assert answer["live_words"].startswith("One day on paper so far, since May 22, 2024.")
    assert len(answer["expected"]["low"]) == 61
    assert [year["year"] for year in answer["years"]] == [2021, 2022, 2023, 2024]
    assert answer["growth"][-1][0] == "2024-05-21"
    assert answer["growth"][-1][1] == pytest.approx(100 * (1 + replay).prod(), abs=0.01)
    assert [row["name"] for row in answer["trust"]["rows"]] == ["S&P 500", "Euro against US dollar"]
    assert answer["missing"][0].startswith("There is no directives/council_engine.md yet")
    assert "expect less from the future" in answer["replay_words"]
    first, second = answer["apprentices"][1:]
    assert "weak close" in first and "too early to judge, 0 of 60" in first
    # The world's today is Wednesday, May 22, 2024.
    assert "Its next turn runs from May 23 to May 31." in second and "0 of 60" in second


def test_live_days_add_up_all_their_trades_and_count_without_any(world):
    days = pd.bdate_range("2023-01-02", "2024-05-20")
    world.journal.set_fact("replay", pack(pd.Series(0.0001, index=days)))
    world.journal.save_plan("2024-05-21", {PAID: {}})
    world.decide(1, "waits", days_ago=1)
    world.decide(1, "sold")
    world.trade(world.mark(1), closed=world.mark(2), profit=-30.0)
    world.trade(world.mark(2), closed=world.mark(3), profit=80.0)
    answer = past.record(world.sources())
    assert [point["result"] for point in answer["live"]] == [0.0, 0.0, 50 / START]


def test_an_evening_can_be_due_while_the_reader_is_a_day_ahead(world):
    """Late in the evening UTC it is already the next day further east."""
    world.now = utc(2024, 5, 22, 20)
    sources = replace(world.sources(), zone=ZoneInfo("Asia/Tokyo"))
    assert past.diary(sources)["next"] == "The next entry is due today, soon after 6:40 am."
