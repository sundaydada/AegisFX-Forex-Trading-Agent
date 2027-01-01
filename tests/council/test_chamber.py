"""The chamber shows the council's votes, so it must show the true ones."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from execution.council import chamber
from execution.council.day_table import BAR_SECONDS, build_day_table
from execution.council.live import form_opinion, read_clock
from execution.council.mind import study_market
from execution.council.seats import AVERAGE, FIRST, GAP, LAST
from tests.council.helpers import known_at, made_up_candles, small_settings

KEYS = ("SPX500_USD:US", "EUR_USD:LON")
SETTINGS = small_settings(*KEYS)
WHOLE = {key: made_up_candles(31 + i) for i, key in enumerate(KEYS)}


def _study(key, row):
    market = SETTINGS.market(key)
    table = build_day_table(WHOLE[key], market.session)
    study = study_market(market, table, SETTINGS, spread=1e-4, learned_days=row)
    return study, table.days[row]


def _plan_row(study):
    """One row of the plan, after a trip through the journal."""
    row = {
        "design": SETTINGS.design_version,
        "cost": study.cost,
        "seating": chamber.write_seating(study, SETTINGS),
    }
    return json.loads(json.dumps(row))


def _mark(session, day, slot):
    opens = (day + pd.Timedelta(hours=session.open_hour)).tz_localize(session.timezone)
    return opens.tz_convert("UTC").to_pydatetime() + timedelta(seconds=BAR_SECONDS * slot)


@pytest.fixture(scope="module")
def mornings():
    """(key, study, day) for a few mornings, a Friday among them."""
    found = [(key, *_study(key, row)) for key in KEYS for row in (101, 105, 108)]
    assert any(day.dayofweek == 4 for _, _, day in found)
    return found


@pytest.fixture(scope="module")
def sittings(mornings):
    return [
        chamber.hold_sitting(WHOLE[key], SETTINGS.market(key), day, _plan_row(study), SETTINGS)
        for key, study, day in mornings
    ]


def test_the_seats_survive_the_trip_through_the_journal(mornings):
    for _, study, _ in mornings:
        seats, votes = study.seats_and_votes(SETTINGS)
        read_seats, read_votes = chamber.read_seating(_plan_row(study), SETTINGS)
        np.testing.assert_allclose(read_seats, seats, atol=1e-9)
        np.testing.assert_allclose(read_votes, votes, atol=1e-9)
        assert len(study.inventions) > 0  # otherwise half of this is untested


def test_a_plan_of_another_design_or_without_seats_is_refused(mornings):
    row = _plan_row(mornings[0][1])
    with pytest.raises(ValueError, match="who voted"):
        chamber.read_seating({**row, "design": "1.0"}, SETTINGS)
    with pytest.raises(ValueError, match="who voted"):
        chamber.read_seating({**row, "seating": None}, SETTINGS)


def test_votes_and_positions_are_the_ones_the_council_decides_with(mornings, sittings):
    """Both after the day, and live, when only the prices so far are known."""
    held = 0
    for (key, study, day), after in zip(mornings, sittings):
        market = SETTINGS.market(key)
        for slot in range(1, market.session.slots):
            now = _mark(market.session, day, slot) + timedelta(seconds=5)
            known = known_at(WHOLE[key], now)
            opinion = form_opinion(study, known, read_clock(market.session, now), SETTINGS)
            live = chamber.hold_sitting(known, market, day, _plan_row(study), SETTINGS)
            for sitting in (after, live):
                assert sitting.support[slot] == pytest.approx(opinion.support, abs=1e-6)
                assert sitting.wanted[slot] == opinion.wanted
            held += opinion.wanted != 0
    assert held > 5


def test_a_seat_votes_exactly_where_its_lines_are(mornings):
    """Beyond its line and beyond the day's average a seat votes, else not."""
    endless = replace(
        SETTINGS, committee={**SETTINGS.committee, "max_trades_per_day": 99}
    )
    seen_votes = 0
    for key, study, day in mornings:
        sitting = chamber.hold_sitting(
            WHOLE[key], SETTINGS.market(key), day, _plan_row(study), endless
        )
        buys, sells = chamber.voting_lines(sitting)
        table, row, seats = sitting.table, sitting.row, sitting.seats
        for k in range(1, sitting.slots):
            price, average = table.mark[row, k], table.average[row, k]
            ignores_average = seats[:, AVERAGE] == 0
            above = ignores_average | (price > average)
            below = ignores_average | (price < average)
            at_work = (
                (k >= seats[:, FIRST])
                & (k <= sitting.slots - seats[:, LAST])
                & (seats[:, GAP] <= 0.05)
            )
            calls_buy = at_work & above & (price > buys[:, k])
            calls_sell = at_work & below & (price < sells[:, k])
            out = sitting.holds[:, k] == 0
            assert not (out & (calls_buy | calls_sell)).any()
            before = sitting.holds[:, k - 1] if k > 1 else np.zeros(len(seats))
            arrived = (sitting.holds[:, k] != 0) & (before == 0) & (seats[:, GAP] <= 0.05)
            assert (calls_buy | calls_sell)[arrived].all()
            seen_votes += int(arrived.sum())
    assert seen_votes > 50


def test_the_price_of_a_share_counts_votes_from_the_price_outwards():
    lines = np.array([[101.0, 110.0], [103.0, np.nan], [102.0, 105.0]])
    votes = np.array([0.2, 0.5, 0.3])
    np.testing.assert_array_equal(
        chamber.price_of_share(lines, votes, 0.5, 1), [102.0, 110.0]
    )
    np.testing.assert_array_equal(
        chamber.price_of_share(lines, votes, 0.2, 1), [101.0, 105.0]
    )
    np.testing.assert_array_equal(  # from below the highest line comes first
        chamber.price_of_share(lines, votes, 0.5, -1), [103.0, 105.0]
    )
    assert np.isnan(chamber.price_of_share(lines, votes, 0.6, 1)[1])


def _without_jumps(candles):
    """The same prices, but every half hour opens where the last one ended."""
    opened = np.r_[candles.open[0], candles.close[:-1]]
    return replace(
        candles,
        open=opened,
        high=np.maximum(candles.high, opened),
        low=np.minimum(candles.low, opened),
    )


def test_what_if_foretells_the_next_vote(mornings):
    """Ask at the end of a half hour, then see what the next mark brings."""
    held = asked = 0
    for key, study, day in mornings:
        market, candles = SETTINGS.market(key), _without_jumps(WHOLE[key])
        plan = _plan_row(study)
        whole = chamber.hold_sitting(candles, market, day, plan, SETTINGS)
        for slot in range(0, whole.slots - 1, 3):
            now = _mark(market.session, day, slot + 1)
            so_far = candles.take(candles.time < now.timestamp())
            sitting = chamber.hold_sitting(so_far, market, day, plan, SETTINGS)
            prices = whole.table.mark[whole.row, slot + 1] * np.array([1.0, 1.05, 0.95])
            support, wanted = chamber.ask_what_if(sitting, slot, prices)
            assert support[0] == pytest.approx(whole.support[slot + 1], abs=1e-9)
            assert wanted[0] == whole.wanted[slot + 1]
            # The live straw poll is the same question at the latest price.
            assert sitting.support[slot + 1] == pytest.approx(support[0], abs=1e-9)
            assert sitting.wanted[slot + 1] == wanted[0]
            held += wanted[0] != 0
            asked += 1
    assert asked > 20 and held > 3


def test_the_next_vote_covers_every_price_without_gaps(mornings, sittings):
    changes = 0
    for (key, study, day), after in zip(mornings, sittings):
        market, slot = SETTINGS.market(key), 6
        now = _mark(market.session, day, slot) + timedelta(minutes=10)
        sitting = chamber.hold_sitting(
            known_at(WHOLE[key], now), market, day, _plan_row(study), SETTINGS
        )
        ranges = chamber.next_vote(sitting, slot)
        assert ranges[0]["from"] is None and ranges[-1]["to"] is None
        for low, high in zip(ranges, ranges[1:]):
            assert low["to"] == high["from"] and low["wants"] != high["wants"]
        price = sitting.table.mark[sitting.row, slot + 1]
        here = [
            r for r in ranges
            if (r["from"] is None or price > r["from"]) and (r["to"] is None or price < r["to"])
        ]
        assert [r["wants"] for r in here] == [sitting.wanted[slot + 1]]
        changes += len(ranges) - 1
    assert changes > 3


def test_questions_without_an_answer_are_refused(mornings, sittings):
    key, study, day = mornings[0]
    market, sitting = SETTINGS.market(key), sittings[0]
    with pytest.raises(ValueError, match="no further vote"):
        chamber.ask_what_if(sitting, sitting.slots - 1, [5000.0])
    saturday = datetime(2024, 6, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="no prices for that day"):
        chamber.hold_sitting(
            WHOLE[key], market, pd.Timestamp(saturday.date()), _plan_row(study), SETTINGS
        )
    memorial_day = pd.Timestamp("2024-05-27")
    before = WHOLE[key].before(_mark(market.session, memorial_day, 0))
    with pytest.raises(ValueError, match="there are no prices for Memorial Day"):
        chamber.hold_sitting(before, market, memorial_day, _plan_row(study), SETTINGS)
    early = WHOLE[key].before(_mark(market.session, day, 0))
    with pytest.raises(ValueError, match="no prices for that day"):
        chamber.hold_sitting(early, market, day, _plan_row(study), SETTINGS)
