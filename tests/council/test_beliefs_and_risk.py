"""What the desk believes, and how much of the account it may risk."""

import numpy as np
import pytest

from execution.council.allocation import (
    MAX_CURRENCY_RISK, MAX_PORTFOLIO_RISK, Room, fit_to_limits, morning_plan,
)
from execution.council.evidence import Beliefs, Evidence
from execution.council.mind import market_arrays
from execution.council.settings import load_settings
from execution.risk_budget import risk_fraction_for_drawdown

SETTINGS = load_settings()
DESK = SETTINGS.desk


def _taught(results, groups):
    evidence = Evidence(groups, DESK)
    for day in results:
        evidence.learn(day)
    return evidence.beliefs()


def test_running_totals_equal_a_recount_of_the_whole_record():
    random = np.random.default_rng(1)
    results = random.normal(0.05, 1, (700, 3))
    results[random.random((700, 3)) < 0.1] = np.nan
    beliefs = _taught(results, ["index", "index", "commodity"])

    age = np.arange(699, -1, -1.0)
    weight = 0.5 ** (age / DESK["evidence_half_life_days"])
    for i in range(3):
        known = np.isfinite(results[:, i])
        w, x = weight[known], np.clip(results[known, i], -3, 3)
        mean = (w * x).sum() / w.sum()
        spread = np.sqrt((w * x**2).sum() / w.sum() - mean**2)
        assert beliefs.years[i] == pytest.approx(w.sum() / 252)
        assert beliefs.seen[i] == pytest.approx(mean / spread * 252**0.5)


def test_a_short_lucky_record_is_doubted_and_a_long_one_is_not():
    """The first market is good. The nine others in its group earn nothing."""
    results = np.random.default_rng(2).normal(0, 1, (4000, 10))
    results -= results.mean(axis=0)
    results[:, 0] += 0.10
    group = ["index"] * 10
    short, long = _taught(results[:130], group), _taught(results, group)
    assert short.believed[0] < short.seen[0] / 2
    assert long.believed[0] > long.seen[0] / 2
    assert long.trust[0] == 1.0


def test_a_market_that_loses_gets_no_money():
    results = np.random.default_rng(3).normal(-0.08, 1, (1500, 1))
    assert _taught(results, ["currency"]).trust[0] == 0.0


def test_trust_is_lost_again_when_an_edge_dies():
    random = np.random.default_rng(4)
    good, bad = random.normal(0.12, 1, (1500, 1)), random.normal(-0.10, 1, (1500, 1))
    assert _taught(good, ["index"]).trust[0] > 0.8
    assert _taught(np.vstack([good, bad]), ["index"]).trust[0] == 0.0


def test_one_wild_day_cannot_buy_trust():
    results = np.zeros((300, 1))
    results[::2], results[1::2] = 0.5, -0.5
    calm = _taught(results, ["index"]).believed[0]
    results[150] = 500.0
    assert _taught(results, ["index"]).believed[0] < calm + 0.4


def _believing(trust, together=None):
    count = len(trust)
    nothing = np.zeros(count)
    return Beliefs(
        years=nothing, seen=nothing, believed=nothing, chance_real=nothing,
        trust=np.asarray(trust, float),
        together=np.eye(count) if together is None else together,
    )


def _room():
    class Study:
        def __init__(self, market):
            self.market = market

    return market_arrays([Study(m) for m in SETTINGS.markets])[1]


@pytest.mark.parametrize("drawdown", [0.0, 0.039, 0.04, 0.0999, 0.10, 0.5])
def test_no_plan_ever_breaks_an_approved_limit(drawdown):
    random, room = np.random.default_rng(6), _room()
    markets = SETTINGS.markets
    for _ in range(200):
        count = len(markets)
        noise = random.uniform(0, 1, (count, count))
        together = np.clip((noise + noise.T) / 2, 0, 1)
        np.fill_diagonal(together, 1)
        plan = morning_plan(
            _believing(random.uniform(0, 1, count) ** 0.2, together),
            room=room, drawdown=drawdown, desk={**DESK, "base_risk": 0.05},
        )
        assert (plan >= 0).all()
        if drawdown >= 0.10:
            assert (plan == 0).all()
            continue
        assert plan.max() <= risk_fraction_for_drawdown(drawdown) + 1e-12
        for block in {m.session.block for m in markets}:
            open_together = [i for i, m in enumerate(markets) if m.session.block == block]
            assert plan[open_together].sum() <= MAX_PORTFOLIO_RISK + 1e-12
            for currency in {c for m in markets for c in m.currencies}:
                same = [i for i in open_together if currency in markets[i].currencies]
                assert plan[same].sum() <= MAX_CURRENCY_RISK + 1e-12


def test_the_limits_are_the_projects_own():
    assert (MAX_PORTFOLIO_RISK, MAX_CURRENCY_RISK) == (0.015, 0.01)


def test_the_plan_is_halved_from_a_four_percent_loss_on():
    trust = np.zeros(31)
    trust[:2] = 0.9  # few enough that no shared limit is reached
    beliefs, room = _believing(trust), _room()
    full = morning_plan(beliefs, room=room, drawdown=0.0, desk=DESK)
    half = morning_plan(beliefs, room=room, drawdown=0.05, desk=DESK)
    np.testing.assert_allclose(half, full / 2)


def test_the_same_bet_is_not_paid_for_twice():
    room = Room.of(np.array(["west", "west"]), [("A", "B"), ("C", "D")])
    apart = morning_plan(_believing([1, 1]), room=room, drawdown=0, desk=DESK)
    twins = morning_plan(
        _believing([1, 1], np.ones((2, 2))), room=room, drawdown=0, desk=DESK
    )
    np.testing.assert_allclose(twins, apart / np.sqrt(2))


def test_fitting_leaves_a_small_plan_alone():
    room = Room.of(np.array(["west", "west"]), [("A", "B"), ("A", "C")])
    small = np.array([0.003, 0.004])
    np.testing.assert_array_equal(fit_to_limits(small, room), small)
    np.testing.assert_allclose(fit_to_limits(np.array([0.01, 0.01]), room).sum(), 0.01)
