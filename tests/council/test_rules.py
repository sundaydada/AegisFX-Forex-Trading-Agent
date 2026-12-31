"""The trading rule and the vote, checked against slow and simple versions."""

import numpy as np
import pandas as pd
import pytest

from execution import trading_session
from execution.council.day_table import build_day_table
from execution.council.seats import (
    ANCHOR, AVERAGE, BAND, EXIT, FIRST, GAP, HIGHEST, LAST, LOOK, LOWEST, SIDE,
    SLACK, WHOLE, describe, founding_seats, opening_gap, play, stop_distances,
)
from execution.council.settings import load_settings
from execution.council.voting import (
    follow_votes, friday_limits, update_votes, vote_history,
)
from tests.council.helpers import made_up_candles

SETTINGS = load_settings()
SESSION = SETTINGS.market("SPX500_USD:US").session


@pytest.fixture(scope="module")
def world():
    table = build_day_table(made_up_candles(7), SESSION)
    normal, distance = stop_distances(table, SETTINGS.committee)
    return table, distance, opening_gap(table, normal)


def _random_seats(count):
    random = np.random.default_rng(3)
    seats = random.uniform(LOWEST, HIGHEST, (count, len(LOWEST)))
    seats[:, LOOK] = random.integers(5, 40, count)
    return np.where(WHOLE, np.round(seats), seats)


def _slow_day(table, seat, d, distance, gap, cost, slip, most):
    """The published rule written out the long way, for one seat and one day."""
    positions, result = [0] * table.slots, 0.0
    opened, last = table.open[d, 0], table.previous_close[d]
    risk, usual = distance[d], table.usual_move(int(seat[LOOK]))[d]
    if not (np.isfinite(risk) and np.isfinite(last)) or table.stand_aside[d]:
        return positions, 0.0
    if seat[GAP] > 0.05 and not gap[d] >= seat[GAP]:
        return positions, 0.0
    top, bottom = {
        0: (max(opened, last), min(opened, last)), 1: (opened, opened), 2: (last, last),
    }[int(seat[ANCHOR])]
    side = trades = 0
    entry = stop = None
    for k in range(1, table.slots):
        price, average, normal = table.mark[d, k], table.average[d, k], usual[k]
        if not np.isfinite(normal):
            continue
        if side:
            inner = seat[BAND] * seat[SLACK] * normal
            faded = price < average if side > 0 else price > average
            if seat[EXIT] == 0:
                faded |= price < top * (1 + inner) if side > 0 else price > bottom * (1 - inner)
            if faded and seat[EXIT] != 2:
                result += side * (price / entry - 1) / risk
                side = 0
        if not side and trades < most and seat[FIRST] <= k <= table.slots - seat[LAST]:
            free = seat[AVERAGE] == 0
            if seat[SIDE] != 2 and price > top * (1 + seat[BAND] * normal) and (free or price > average):
                side = 1
            elif seat[SIDE] != 1 and price < bottom * (1 - seat[BAND] * normal) and (free or price < average):
                side = -1
            if side:
                entry, stop = price, price * (1 - side * risk)
                trades += 1
                result -= cost / risk
        positions[k] = side
        if side and (table.low[d, k] <= stop if side > 0 else table.high[d, k] >= stop):
            result += side * (stop / entry - 1) / risk - slip / risk
            side = 0
    if side:
        result += side * (table.close[d, -1] / entry - 1) / risk
    return positions, result


def test_fast_and_slow_versions_of_the_rule_agree(world):
    table, distance, gap = world
    seats = np.vstack([_random_seats(40), founding_seats(SETTINGS.committee)[::7]])
    positions, results = play(
        table, seats, distance=distance, gap=gap, cost=2e-4, stop_slippage=5e-5, max_trades=3,
    )
    traded = 0
    for s, seat in enumerate(seats):
        for d in range(len(table.days)):
            slow, result = _slow_day(table, seat, d, distance, gap, 2e-4, 5e-5, 3)
            assert slow == positions[s, d].tolist(), (s, d)
            assert result == pytest.approx(results[s, d], abs=1e-9), (s, d)
            traded += any(slow)
    assert traded > 300  # the comparison must have had something to compare


def test_a_part_of_history_gives_the_same_answer_as_all_of_it(world):
    table, distance, gap = world
    options = dict(distance=distance, gap=gap, cost=2e-4, stop_slippage=5e-5, max_trades=3)
    seats = _random_seats(10)
    whole = play(table, seats, **options)
    part = play(table, seats, start=70, end=90, **options)
    np.testing.assert_array_equal(part[0], whole[0][:, 70:90])
    np.testing.assert_array_equal(part[1], whole[1][:, 70:90])


def test_every_seat_can_be_described():
    for seat in _random_seats(20):
        words = describe(seat)
        assert "days" in words and words == words.strip()


def test_votes_reward_winners_and_forgive_losers():
    votes = np.ones(4) / 4
    for _ in range(3000):
        votes = update_votes(
            votes, np.array([1.0, 0.0, 0.0, -1.0]), learning_rate=0.08, fresh_start_share=0.002
        )
    assert votes.sum() == pytest.approx(1)
    assert votes[0] > 0.9
    assert votes[3] >= 0.002 / 4  # never written off
    for _ in range(300):
        votes = update_votes(
            votes, np.array([-1.0, 0.0, 0.0, 1.0]), learning_rate=0.08, fresh_start_share=0.002
        )
    assert votes[3] > 0.9  # and it can come all the way back


def test_a_day_never_influences_its_own_votes():
    results = np.random.default_rng(0).normal(0, 1, (5, 50))
    options = dict(learning_rate=0.08, fresh_start_share=0.002)
    history, _ = vote_history(results, **options)
    results[:, 30] = 9.0
    changed, _ = vote_history(results, **options)
    np.testing.assert_array_equal(history[:31], changed[:31])
    assert not np.allclose(history[31], changed[31])


def _slow_follow(table, support, d, distance, no_entry, flat_by, cost, slip):
    committee = SETTINGS.committee
    path, result, side, trades = [0] * table.slots, 0.0, 0, 0
    risk = distance[d]
    if not (np.isfinite(risk) and np.isfinite(table.previous_close[d])) or table.stand_aside[d]:
        return path, 0.0
    for k in range(1, table.slots):
        price, vote = table.mark[d, k], support[d, k]
        if side and (k >= flat_by[d] or side * vote < committee["leave_below"]):
            result += side * (price / entry - 1) / risk
            side = 0
        if (not side and trades < 3 and abs(vote) >= committee["enter_at"]
                and k < no_entry[d] and k < flat_by[d]):
            side = 1 if vote > 0 else -1
            entry, stop = price, price * (1 - side * risk)
            trades += 1
            result -= cost / risk
        path[k] = side
        if side and (table.low[d, k] <= stop if side > 0 else table.high[d, k] >= stop):
            result += side * (stop / entry - 1) / risk - slip / risk
            side = 0
    if side:
        result += side * (table.close[d, -1] / entry - 1) / risk
    return path, result


def test_following_the_votes_matches_a_slow_version(world):
    table, distance, _ = world
    random = np.random.default_rng(5)
    support = np.clip(np.cumsum(random.normal(0, 0.25, table.open.shape), axis=1), -1, 1)
    no_entry, flat_by = friday_limits(table.days, SESSION)
    fast = follow_votes(
        table, support, distance=distance, cost=2e-4, stop_slippage=5e-5, enter_at=0.5,
        leave_below=0.25, max_trades=3, no_entry_from=no_entry, flat_by=flat_by,
    )
    for d in range(len(table.days)):
        path, result = _slow_follow(table, support, d, distance, no_entry, flat_by, 2e-4, 5e-5)
        assert path == fast["path"][d].tolist(), d
        assert result == pytest.approx(fast["result"][d], abs=1e-9), d
    assert fast["trades"].sum() > 60


@pytest.mark.parametrize("key", ["SPX500_USD:US", "EUR_USD:LON", "DE30_EUR:DE", "USD_CAD:NYFX", "WTICO_USD:OIL"])
def test_weekend_rules_agree_with_the_projects_own(key):
    """Every half hour mark of a year, against execution/trading_session.py."""
    session = SETTINGS.market(key).session
    days = pd.date_range("2025-01-01", "2025-12-31", freq="B")
    no_entry, flat_by = friday_limits(days, session)
    for d, day in enumerate(days):
        for k in range(session.slots):
            naive = day + pd.Timedelta(hours=session.open_hour + k / 2)
            moment = naive.tz_localize(session.timezone).tz_convert("UTC").to_pydatetime()
            allowed = k < no_entry[d] and k < flat_by[d]
            assert allowed == trading_session.new_entries_allowed(moment), (day, k)
            assert (k >= flat_by[d]) == trading_session.must_flatten_for_weekend(moment), (day, k)
