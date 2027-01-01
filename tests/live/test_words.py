"""Every sentence of the app, with the edge cases that could mislead."""

from datetime import date
from zoneinfo import ZoneInfo

import pytest

from dashboard.live import words
from dashboard.live.words import View
from execution.council.critic import Edge
from tests.live.helpers import utc

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize(
    "share, text",
    [
        (0.5, "50%"), (0.49999, "49%"), (-0.62, "62%"), (0.004, "less than 1%"),
        (0.0, "0%"), (1.0, "100%"), (0.29, "29%"),
    ],
)
def test_percent_never_rounds_up_to_the_mark_that_leads_to_a_trade(share, text):
    assert words.percent(share) == text


@pytest.mark.parametrize(
    "price, digits, text",
    [(27304.52, 1, "27,305"), (7288.13, 1, "7,288.1"), (1.055912, 5, "1.0559"), (162.934, 3, "162.93")],
)
def test_an_outlook_uses_five_figures(price, digits, text):
    assert words.about(price, digits) == text


@pytest.mark.parametrize(
    "name, sound",
    [
        ("S&P 500", "the S&P 500"), ("Germany 30", "Germany 30"),
        ("Gold (New York hours)", "gold"), ("US crude oil", "US crude oil"),
        ("Euro against US dollar", "the euro against the US dollar"),
    ],
)
def test_names_sound_right_inside_a_sentence(name, sound):
    assert words.spoken(name) == sound


def test_only_a_hyphen_before_a_number_becomes_a_minus_sign():
    text = "Lost -1.3% and (-0.5 R) on 2026-12-31, a well-known day."
    assert words.typeset(text) == (
        "Lost \u22121.3% and (\u22120.5 R) on 2026-12-31, a well-known day."
    )


def test_times_are_local_and_read_like_a_clock():
    assert words.clock_time(utc(2026, 7, 1, 10, 5), BERLIN) == "12:05 pm"
    assert words.clock_time(utc(2026, 12, 31, 23, 0), BERLIN) == "12:00 am"


@pytest.mark.parametrize(
    "day, long, short",
    [
        (date(2026, 12, 31), "today", "today"),
        (date(2027, 1, 1), "tomorrow", "tomorrow"),
        (date(2026, 12, 30), "yesterday", "December 30"),
        (date(2027, 1, 4), "on Monday", "Monday"),
        (date(2027, 1, 7), "on Thursday, January 7", "January 7"),
    ],
)
def test_days_are_named_as_seen_from_today(day, long, short):
    today = date(2026, 12, 31)
    assert words.day_words(day, today) == long
    assert words.short_day(day, today) == short


@pytest.mark.parametrize(
    "view, first, second",
    [
        (View("at work", open=(("S&P 500", -1), ("Nasdaq 100", -1)), open_result=-40.2, currency="CAD"),
         "The council expects the S&P 500 and the Nasdaq 100 to fall today.",
         "So far it is wrong: the two trades are 40 CAD behind."),
        (View("at work", open=(("Gold (New York hours)", 1), ("S&P 500", -1)), open_result=0.2, open_today=False),
         "The council expects gold to rise and the S&P 500 to fall.",
         "So far the two trades are neither ahead nor behind."),
        (View("at work", open=(("S&P 500", 1),), open_result=12.0, currency="CAD", finished=1, finished_result=-5.0),
         "The council expects the S&P 500 to rise today.",
         "So far it is right: the trade is 12 CAD ahead. Another trade today lost 5 CAD."),
        (View("at work", running=("S&P 500",), finished=2, finished_result=7.0, currency="CAD"),
         "The council has no trade open. Today it finished two trades and gained 7 CAD.",
         "At the last vote prices were inside their usual range, so nobody wanted a trade."),
        (View("at work", blocked="today's loss limit is reached"),
         "The council opens no new trades.", "Today's loss limit is reached."),
        (View("at work", last_day="on Thursday"),
         "On Thursday the council made no trade.",
         "No market has earned any money to trade with, so it only watches."),
        (View("away", help="The app starts it in a moment."),
         "The council is not at work.", "The app starts it in a moment."),
    ],
)
def test_the_headline_says_what_it_does_and_how_that_goes(view, first, second):
    assert words.headline(view) == (first, second)


def _ranges(*parts):
    return [{"from": a, "to": b, "wants": wants} for a, b, wants in parts]


def test_the_next_vote_names_only_the_prices_nearby():
    all_five = _ranges((None, 90, -1), (90, 100, 0), (100, 110, 1), (110, 120, 0), (120, None, 1))
    said = words.next_vote(all_five, held=0, price=95, time="1:30 pm", digits=1, paid=True)
    assert said == "At 1:30 pm it sells below about 90.0, waits up to 100.0 and buys above that."


@pytest.mark.parametrize(
    "held, wants, does",
    [(-1, -1, "stays sold"), (-1, 0, "gets out"), (-1, 1, "turns around and buys"),
     (0, 0, "waits"), (0, -1, "sells"), (1, 1, "stays bought"), (1, -1, "turns around and sells")],
)
def test_every_change_of_position_has_its_own_words(held, wants, does):
    said = words.next_vote(_ranges((None, None, wants)), held=held, price=5, time="1:30 pm", digits=1, paid=True)
    assert said == f"At 1:30 pm it {does} whatever the price does."
    assert words.action_label(wants, held) == does


def test_a_market_without_money_is_told_as_a_wish():
    said = words.next_vote(_ranges((None, 90, -1), (90, None, 0)), held=0, price=95, time="1:30 pm", digits=1, paid=False)
    assert said == "With money for this market, at 1:30 pm it would sell below about 90.0 and wait above that."


@pytest.mark.parametrize(
    "action, reason, said",
    [
        (None, None, "The council was not at work then. This is how it would have voted."),
        ("sold", "", "Sold at 27,130.1."),
        ("holds", "", "It keeps its trade."),
        ("left", "the votes no longer support it", "It gets out. The votes no longer supported it."),
        ("left, then sold", "the votes turned", "It gets out and turns around. The votes turned."),
        ("skips", "the spread is too wide", "No trade: the spread is too wide."),
        ("no view", "there are no prices for today", "No vote: there are no prices for today."),
        ("watches", "", "It would trade, but this market has no money."),
    ],
)
def test_what_happened_at_a_vote(action, reason, said):
    assert words.at_mark(action, reason, "27,130.1") == said


def test_the_headline_of_the_trades():
    assert words.trades_so_far([], 0, "") == "There is no trade yet."
    assert words.trades_so_far([], 1, "CAD") == "One trade is open."
    assert words.trades_so_far([-3.0], 0, "CAD") == "One finished trade. It lost 3 CAD."
    assert words.trades_so_far([-101.9, -31.3], 1, "CAD") == (
        "Two finished trades, none of them with a gain. Together they lost 133 CAD. One more is open."
    )


@pytest.mark.parametrize("recent, chance, said", [
    (-0.02, 0.09, "On past prices these rules lost money in the last two years."
                  " They may have stopped working."),
    (0.01, 0.01, "On past prices these rules earned much less in the last two years than"
                 " before. They may have stopped working."),
    (-0.02, 0.11, ""),   # that can well be bad luck
])
def test_doubt_is_told_only_when_the_check_is_bad(recent, chance, said):
    assert words.doubt(Edge(recent=recent, before=0.07, chance=chance)) == said


def test_without_enough_years_there_is_no_doubt():
    assert words.doubt(None) == ""


def test_the_account_line_has_real_signs():
    line = words.account("CAD", -133.2, 0.2, paper=True, unknown=False)
    assert line == "Paper money. \u2212133 today, 0 since the start."
    assert words.account("CAD", 5, 1500, paper=False, unknown=False) == (
        "Practice account. +5 today, +1,500 since the start."
    )


@pytest.mark.parametrize(
    "bought, sold, said",
    [
        (0, 8, "sold eight stock indices"), (8, 0, "bought eight stock indices"),
        (1, 7, "sold seven stock indices and bought one"), (1, 0, "bought one stock index"),
        (5, 3, "bought five stock indices and sold three"), (1, 1, "sold one stock index and bought one"),
    ],
)
def test_what_the_second_apprentice_did(bought, sold, said):
    assert words.month_bets(bought, sold) == said


def test_when_the_second_apprentice_is_at_work():
    judged, turn = {"verdict": "too early"}, (date(2027, 1, 22), date(2027, 1, 29))
    before = words.apprentices(judged, judged, turn, date(2027, 1, 21))[2]
    assert "Its next turn runs from January 22 to January 29. The verdict: too early." in before
    during = words.apprentices(judged, judged, turn, date(2027, 1, 22))[2]
    assert "It is at work until January 29. The verdict: too early." in during


@pytest.mark.parametrize(
    "given, said",
    [
        (dict(running=False, opens="Monday 3:00 am"), "Opens Monday 3:00 am"),
        (dict(support=None), "Waits for its first vote"),
        (dict(support=0.0), "Nobody votes for a trade"),
        (dict(support=-0.68, held=True), "68% for selling, trade open"),
        (dict(support=0.6, action="watches"), "60% for buying, but it has no money"),
        (dict(stands_aside="Christmas Eve"), "Stands aside, short hours on Christmas Eve"),
        (dict(prices_missing=True), "No prices today, it may be a holiday"),
    ],
)
def test_one_line_about_each_market(given, said):
    usual = dict(
        running=True, support=0.1, held=False, action="waits", reason="", opens="",
        prices_missing=False, stands_aside="",
    )
    assert words.market_now(**{**usual, **given}) == said
