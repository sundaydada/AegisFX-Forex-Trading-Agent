"""Turns belief into risk, inside the limits this project has approved.

The approved limits live in execution/risk_budget.py and
execution/portfolio_risk_evaluator.py. This module can only ask for less
than they allow, and the trade orchestrator checks every order again.
"""

import inspect
from dataclasses import dataclass

import numpy as np

from execution.council.evidence import Beliefs
from execution.portfolio_risk_evaluator import evaluate_risk_at_stop
from execution.risk_budget import (
    HALT_DRAWDOWN_FRACTION,
    STANDARD_RISK_FRACTION,
    risk_fraction_for_drawdown,
)

_LIMITS = inspect.signature(evaluate_risk_at_stop).parameters
MAX_PORTFOLIO_RISK = _LIMITS["max_portfolio_risk_fraction"].default
MAX_CURRENCY_RISK = _LIMITS["max_same_currency_risk_fraction"].default


@dataclass(frozen=True)
class Room:
    """Which markets share a limit: same block of the day, same currency."""

    blocks: tuple      # one row of True and False per block
    currencies: tuple  # the same, per block and currency with two or more

    @staticmethod
    def of(blocks, currencies) -> "Room":
        rows = [blocks == block for block in np.unique(blocks)]
        shared = []
        for name in sorted({name for pair in currencies for name in pair}):
            holds = np.array([name in pair for pair in currencies])
            shared += [row & holds for row in rows if (row & holds).any()]
        return Room(tuple(rows), tuple(shared))


def _fit(risk: np.ndarray, members: np.ndarray, limit: float) -> np.ndarray:
    """Shrink these markets together until their total fits the limit."""
    total = risk[members].sum()
    if total > limit:
        risk = np.where(members, risk * limit / total, risk)
    return risk


def fit_to_limits(risk: np.ndarray, room: Room) -> np.ndarray:
    """Keep markets that can be open at the same time inside the limits."""
    if risk.sum() <= min(MAX_PORTFOLIO_RISK, MAX_CURRENCY_RISK):
        return risk
    for members in room.blocks:
        risk = _fit(risk, members, MAX_PORTFOLIO_RISK)
    for members in room.currencies:
        risk = _fit(risk, members, MAX_CURRENCY_RISK)
    return risk


def morning_plan(
    beliefs: Beliefs, *, room: Room, drawdown: float, desk: dict
) -> np.ndarray:
    """Share of the account to risk on each market's next trade.

    A market that moves together with others the desk already trusts gets
    less, because the same bet should not be paid for twice.
    """
    if drawdown >= HALT_DRAWDOWN_FRACTION:
        return np.zeros(len(beliefs.trust))

    crowd = beliefs.together @ beliefs.trust - beliefs.trust
    wanted = desk["base_risk"] * beliefs.trust / np.sqrt(1.0 + crowd)

    # From the approved drawdown threshold on, the whole plan is halved.
    ceiling = risk_fraction_for_drawdown(drawdown)
    wanted = wanted * ceiling / STANDARD_RISK_FRACTION
    return fit_to_limits(np.minimum(wanted, ceiling), room)

