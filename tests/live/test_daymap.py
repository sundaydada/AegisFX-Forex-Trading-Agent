"""The map shows the council's own rule, so it is compared with that rule."""

from datetime import timedelta

import numpy as np
import pytest

from dashboard.live import daymap
from execution.council.chamber import hold_sitting, voting_lines
from execution.council.live import read_clock
from tests.live.helpers import NEW_YORK, PAID, SETTINGS, UNPAID


@pytest.fixture
def draw(world):
    """(the sitting, the picture) of one market as the world stands now."""

    def draw(key=PAID, paid=True):
        market = SETTINGS.market(key)
        clock = read_clock(market.session, world.now)
        sitting = hold_sitting(
            world.desk.half_hours(market.instrument), market, clock.day,
            world.journal.plan()[key], SETTINGS,
        )
        picture = daymap.draw_day(
            sitting, clock, now=world.now,
            decisions=world.journal.decisions(market=key, mode="watch", day=world.day),
            trades=world.journal.trades(market=key, mode="watch", day=world.day),
            track=daymap.half_hour_track(sitting, clock), digits=1, paid=paid, zone=NEW_YORK,
        )
        return sitting, picture

    return draw


def _signs(letters):
    return ["s.b".index(letter) - 1 for letter in letters]


def test_every_vote_is_the_one_the_seat_cast(draw):
    sitting, picture = draw()
    assert picture["slot"] == 4 and len(picture["votes"]) == 5
    for k, vote in enumerate(picture["votes"]):
        assert _signs(vote["holds"]) == list(sitting.holds[:, k])
        assert vote["buying"] - vote["selling"] == pytest.approx(sitting.support[k], abs=2e-4)
    assert picture["live"]["title"] == "If it voted now"
    assert _signs(picture["live"]["holds"]) == list(sitting.holds[:, 5])


def test_the_river_lies_between_all_lines(draw):
    sitting, picture = draw()
    buys, sells = voting_lines(sitting)
    top, bottom = picture["river"]["top"], picture["river"]["bottom"]
    assert all(b <= t for t, b in zip(top, bottom))
    wet = np.nanmin(buys, axis=0) > np.nanmax(sells, axis=0)
    assert wet[1:].any()
    np.testing.assert_allclose(np.array(top)[wet], np.nanmin(buys, axis=0)[wet], atol=0.01)
    np.testing.assert_allclose(np.array(bottom)[wet], np.nanmax(sells, axis=0)[wet], atol=0.01)


def test_the_next_vote_covers_every_price_without_a_gap(draw):
    _, picture = draw()
    ranges = picture["next"]["ranges"]
    assert ranges[0]["from"] is None and ranges[-1]["to"] is None
    assert all(a["to"] == b["from"] for a, b in zip(ranges, ranges[1:]))
    assert all(a["wants"] != b["wants"] for a, b in zip(ranges, ranges[1:]))
    assert picture["next"]["time"] == picture["marks"][5]
    assert picture["next_words"].startswith("At 12:00 pm it ")


def test_a_trade_shows_at_the_marks_where_it_was_open(world, draw):
    world.trade(world.mark(2) + timedelta(seconds=5), closed=world.mark(4) + timedelta(seconds=5), price=4990.5)
    world.decide(2, "sold")
    world.decide(4, "left", reason="the votes no longer support it")
    _, picture = draw()
    assert [vote["held"] for vote in picture["votes"]] == [0, 0, -1, -1, 0]
    assert picture["votes"][2]["did"] == "Sold at 4,990.5."  # the price it really got
    assert picture["votes"][4]["did"].startswith("It gets out.")
    assert picture["trades"][0]["closed"] == world.mark(4).timestamp() + 5


def test_a_market_without_money_shows_what_it_would_have_held(draw):
    sitting, picture = draw(UNPAID, paid=False)
    held = [vote["held"] for vote in picture["votes"]]
    assert held == [int(w) for w in sitting.wanted[: len(held)]]


def test_after_the_last_vote_nothing_is_announced(world, draw):
    world.now = world.mark(12) + timedelta(minutes=5)
    _, picture = draw()
    assert picture["next"] is None and picture["live"] is None
    assert picture["next_words"] == "There is no further vote today. Every trade is closed by 4:00 pm."


def test_a_finished_day_keeps_its_last_vote(world, draw):
    world.now = world.mark(13) + timedelta(hours=1)
    _, picture = draw()
    assert not picture["running"]
    assert picture["votes"][-1]["slot"] == 12
    assert picture["next_words"] == "This day is over."


def test_seats_say_who_was_there_from_the_start(draw):
    sitting, picture = draw()
    invented = [seat["invented"] for seat in picture["seats"]]
    assert invented == sorted(invented) and any(invented) and not all(invented)
    assert sum(seat["votes"] for seat in picture["seats"]) == pytest.approx(1, abs=1e-4)
    assert picture["seats"][0]["words"].startswith("A founding member with")
    assert len(picture["lines"]["buys"]) == len(picture["seats"]) == len(sitting.seats)
