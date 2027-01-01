"""The first page: is what it says about the council true?"""

import json
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from dashboard.live import facts
from execution.council.replay import pack
from execution.council.settings import load_settings
from tests.live.helpers import NEW_YORK, PAID, START, UNPAID, month_end_at_work, utc


def _today(world, *choice):
    answer = facts.today(world.sources(), *choice)
    json.dumps(answer, allow_nan=False)  # the page must be able to read it
    return answer


# What state is it in?


def test_without_a_journal_it_says_that_the_council_starts(world, tmp_path):
    sources = facts.Sources(
        journal=tmp_path / "nothing.db", settings=None, prices=None, is_running=lambda: False,
        help=lambda: "The app starts it in a moment.",
    )
    answer = facts.today(sources)
    assert answer["state"] == "away"
    assert answer["headline"][1] == "The app starts it in a moment."
    assert answer["map"] is None and answer["markets"] == [] and answer["money"] is None


def test_the_first_learning_shows_how_far_it_is(tmp_path, world):
    world.journal.set_fact("mind_day", None)
    world.journal.set_fact("learning", {"done": 7, "of": 31})
    answer = _today(world)
    assert answer["state"] == "new"
    assert "7 of 31 markets are done" in answer["headline"][1]


def test_a_fresh_sign_of_life_means_at_work(world):
    assert _today(world)["state"] == "at work"


def test_no_sign_of_life_for_a_while_means_learning(world):
    world.now += timedelta(minutes=2)
    answer = _today(world)
    assert answer["state"] == "learning" and answer["status"] == "Learning"


def test_learning_shows_at_once_and_ends_with_the_next_look(world):
    world.now += timedelta(seconds=2)
    world.journal.set_fact("learning", {"done": 1, "of": 31, "moment": world.now})
    answer = _today(world)
    assert answer["state"] == "learning"
    assert "1 of 31 markets are done" in answer["headline"][1]
    world.now += timedelta(seconds=30)
    world.beat()
    assert _today(world)["state"] == "at work"


def test_an_evening_that_fails_means_trouble_until_it_goes_on(world):
    world.journal.set_fact("learning", {"done": 1, "of": 31, "moment": world.now + timedelta(seconds=5)})
    world.now += timedelta(minutes=2)
    world.journal.note(world.now, "OANDA could not be reached", level="problem")
    assert _today(world)["state"] == "trouble"
    world.now += timedelta(minutes=1)
    world.journal.set_fact("learning", {"done": 2, "of": 31, "moment": world.now})
    assert _today(world)["state"] == "learning"


def test_a_problem_since_the_last_sign_of_life_means_trouble(world):
    world.now += timedelta(minutes=2)
    world.journal.note(world.now, "OANDA could not be reached", level="problem")
    answer = _today(world)
    assert answer["state"] == "trouble"
    assert answer["log"][0]["words"] == "OANDA could not be reached"


def test_a_council_without_its_lock_is_away_even_with_a_fresh_sign_of_life(world):
    world.running = False
    world.trade(world.mark(3))
    answer = _today(world)
    assert answer["state"] == "away"
    assert "Nobody is looking after its open trade." in answer["headline"][1]


def test_nobody_promises_a_vote_while_the_council_is_away(world):
    assert _today(world)["map"]["next"]
    world.running = False
    picture = _today(world)["map"]
    assert picture["next"] is None
    assert picture["next_words"] == "It votes again when it is back at work."


# Trades and money


def test_an_open_trade_is_valued_at_the_price_it_could_be_closed_at(world):
    price = world.desk.price("SPX500_USD")
    world.trade(world.mark(3), side=-1, price=price)  # sold, so it is closed at the ask
    loss = price * 0.0001 * 2
    answer = _today(world)
    assert answer["headline"][0] == "The council expects the S&P 500 to fall today."
    assert answer["trades"][0]["open"] and answer["trades"][0]["result"] == pytest.approx(-loss)
    assert answer["money"]["value"] == pytest.approx(START - loss)


def test_finished_trades_count_on_the_day_they_ended(world):
    yesterday = world.mark(3) - timedelta(days=1)
    world.trade(yesterday, closed=yesterday + timedelta(hours=1), profit=80.0)
    world.trade(world.mark(1), closed=world.mark(3), profit=-30.0)
    answer = _today(world)
    assert answer["money"]["value"] == pytest.approx(START + 50)
    assert answer["money"]["words"] == "Paper money. \u221230 today, +50 since the start."
    assert [card["result"] for card in answer["trades"]] == [-30.0]


def test_a_trade_of_the_apprentice_never_touches_the_account(world):
    world.trade(world.mark(1), closed=world.mark(2), profit=500.0, mode="apprentice")
    answer = _today(world)
    assert answer["money"]["value"] == START and answer["trades"] == []
    assert "The first apprentice got out of the S&P 500" in answer["log"][0]["words"]


def test_the_log_tells_a_month_end_in_two_lines_and_not_in_forty(world):
    month_end_at_work(world)
    answer = _today(world)
    assert answer["money"]["value"] == START and answer["trades"] == []
    assert [row["words"] for row in answer["log"]] == [
        "The second apprentice bets against the month. It bought one stock index, on paper only.",
        "The second apprentice is done with April. On paper it gained 90 CAD.",
        "The second apprentice bets against the month. It sold two stock indices and bought one,"
        " on paper only.",
    ]


def test_without_prices_it_says_what_it_does_not_know(world):
    world.trade(world.mark(3))
    world.desk.broken = True
    answer = _today(world)
    assert answer["trouble"] == "There are no live prices: OANDA could not be reached."
    assert answer["map"] is None and "OANDA could not be reached" in answer["why_no_map"]
    assert answer["trades"][0]["result"] is None
    assert answer["money"]["words"] == "Paper money, without the trades that are open."
    assert "nobody can say" in answer["headline"][1]


def test_the_first_page_says_when_the_rules_got_worse(world):
    assert _today(world)["doubt"] == ""   # nothing was replayed yet
    noise = np.random.default_rng(3).normal(0, 0.004, 522)
    good = noise - noise.mean() + 0.0004   # two years
    days = pd.bdate_range(end="2024-05-21", periods=4 * 522)
    for latest, said in ((good, ""), (good - 0.0008, "On past prices these rules lost money")):
        results = np.concatenate([good, good, good, latest])
        world.journal.set_fact("replay", pack(pd.Series(results, days)))
        assert _today(world)["doubt"].split(" in the last")[0] == said


def test_an_account_far_below_its_highest_value_blocks_new_trades(world):
    world.journal.set_fact("drawdown", 0.11)
    first, second = _today(world)["headline"]
    assert first == "The council opens no new trades."
    assert "10% below its highest value" in second


# Votes in words


def test_before_the_first_vote_it_names_its_time(world):
    world.now = world.mark(0) + timedelta(minutes=5)
    world.beat()
    assert _today(world)["headline"][1] == "The first vote of the day is at 10:00 am."


def test_the_strongest_vote_makes_the_second_sentence(world):
    world.decide(4, "waits", support=-0.499)
    assert _today(world)["headline"][1] == (
        "At the last vote 49% were for selling the S&P 500. It acts from 50%."
    )


def test_after_the_close_it_tells_the_day_and_the_next_opening(world):
    world.decide(1, "sold")
    world.trade(world.mark(1), closed=world.mark(3), profit=-30.0)
    world.now = world.mark(13) + timedelta(minutes=20)
    world.beat()
    assert _today(world)["headline"] == (
        "Today the council made one trade and lost 30 CAD.",
        "It can trade again tomorrow at 9:30 am, when the S&P 500 opens.",
    )


# The log


def test_equal_votes_in_a_row_are_told_once(world):
    for slot in (1, 2, 3):
        world.decide(slot, "waits", support=0.0)
    world.decide(4, "waits", support=0.2)
    log = _today(world)["log"]
    assert [row["words"] for row in log] == [
        "Waits with 20% for buying the S&P 500.",
        "Nobody votes in the S&P 500, as at the two votes before.",
    ]
    assert [row["clock"] for row in log] == ["11:30 am", "11:00 am"]
    assert {row["day"] for row in log} == {"today"}


def test_votes_on_markets_without_money_stay_out_of_the_log(world):
    world.decide(4, "watches", key=UNPAID, support=0.7)
    assert _today(world)["log"] == []


def test_a_missed_trade_is_told_with_its_reason(world):
    world.decide(4, "skips", reason="the spread is too wide", support=0.7)
    assert _today(world)["log"][0]["words"] == "Did not trade the S&P 500: the spread is too wide."


# The list of all markets


def test_markets_with_money_come_first(world):
    world.decide(4, "waits", support=-0.3)
    paid, unpaid = _today(world)["markets"]
    assert paid["key"] == PAID and paid["now"] == "30% for selling"
    assert paid["risk_money"] == pytest.approx(START * 0.003)
    assert unpaid["risk_money"] == 0 and unpaid["price"].count(".") == 1


def test_a_vote_of_yesterday_is_not_shown_as_todays(world):
    world.decide(4, "waits", support=-0.3)
    world.now += timedelta(days=1)
    assert _today(world)["markets"][0]["now"] == "Waits for its first vote"


# The map


def test_the_map_opens_on_the_market_with_a_trade_or_with_money(world):
    assert _today(world)["map"]["key"] == PAID
    assert _today(world, UNPAID)["map"]["key"] == UNPAID


def test_a_day_long_ago_comes_from_the_stored_prices(world):
    world.now += timedelta(days=100)
    world.desk.asked.clear()
    picture = _today(world, PAID, "2024-05-22")["map"]
    assert picture["day"] == "2024-05-22" and not picture["running"]
    assert "stored" in world.desk.asked and "half hours" not in world.desk.asked


def test_a_day_without_a_plan_has_no_map(world):
    answer = _today(world, PAID, "2024-05-21")
    assert answer["map"] is None and answer["why_no_map"]


def test_a_plan_that_names_no_voters_is_explained(world):
    plan = world.journal.plan()
    del plan[PAID]["seating"]
    world.journal.save_plan(world.day, plan)
    assert "does not say who voted" in _today(world, PAID)["why_no_map"]


# When does it open again?


@pytest.mark.parametrize(
    "key, now, opens",
    [
        # New Year's Eve has short hours in Germany, Friday is a holiday.
        ("DE30_EUR:DE", utc(2026, 12, 30, 20), utc(2027, 1, 4, 8)),
        ("SPX500_USD:US", utc(2026, 12, 30, 22), utc(2026, 12, 31, 14, 30)),
        ("SPX500_USD:US", utc(2026, 12, 31, 22), utc(2027, 1, 4, 14, 30)),
        ("SPX500_USD:US", utc(2027, 1, 4, 14, 29), utc(2027, 1, 4, 14, 30)),
        ("SPX500_USD:US", utc(2027, 1, 4, 14, 30), utc(2027, 1, 5, 14, 30)),
    ],
)
def test_it_knows_the_next_opening_across_holidays(key, now, opens):
    assert facts.next_open(load_settings().market(key).session, now) == opens


def test_moments_are_shown_in_the_time_zone_of_the_reader(world):
    world.trade(world.mark(1), closed=world.mark(3), profit=10.0)
    assert world.sources().zone is NEW_YORK
    assert "10:00 am" in _today(world)["trades"][0]["lines"][0]
