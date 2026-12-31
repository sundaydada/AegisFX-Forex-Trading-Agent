"""Breeds new seats, so the council can go on learning after it is built.

Every quarter the inventor copies seats that did well, mixes and changes
their settings, and looks at how each child would have done. The best few
join the council as newcomers and the weakest earlier inventions leave.

A child picked for its past will always look good on that past. So a
newcomer's record before its birth counts for nothing: votes are earned
only on days after it was born, and all inventions together never hold
more than a fixed share of the votes.
"""

import zlib
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from execution.council.seats import HIGHEST, LOOK, LOWEST, WHOLE
from execution.council.voting import update_votes

_PARENTS = 12
_MIX = 0.35
_CHANGE = 0.35
_STEP = 0.2
_LEAST_DIFFERENCE = 0.15
_LEAST_VOTE = 0.25


@dataclass(eq=False)  # two inventions are the same only if they are one object
class Invention:
    seat: np.ndarray
    born: pd.Timestamp
    row: int                      # first day on which it counts
    positions: np.ndarray = None  # from row on
    results: np.ndarray = None    # from row on
    votes: float = 1.0
    retired: pd.Timestamp = None
    earned: list = field(default_factory=list)

    def let_go(self) -> None:
        """Drop the daily records once they have done their work.

        They are large, and studies travel between processes.
        """
        self.positions = self.results = None


def past_score(results: np.ndarray, half_life: float = 750.0) -> np.ndarray:
    """Past yearly return over risk, shrunk as if two empty years came first."""
    results = np.atleast_2d(results)
    age = np.arange(results.shape[1] - 1, -1, -1.0)
    weight = 0.5 ** (age / half_life)
    value = np.clip(results, -3.0, 3.0)
    days = weight.sum()
    mean = value @ weight / days
    spread = np.sqrt(np.maximum((value**2) @ weight / days - mean**2, 1e-6))
    return mean / spread * np.sqrt(252) * days / (days + 504)


def _child(random, parents: list) -> np.ndarray:
    child = parents[random.integers(len(parents))].copy()
    other = parents[random.integers(len(parents))]
    width = len(LOWEST)

    take = random.random(width) < _MIX
    child[take] = other[take]

    change = random.random(width) < _CHANGE
    whole = random.integers(LOWEST.astype(int), HIGHEST.astype(int) + 1)
    moved = child + random.normal(0, _STEP, width) * (HIGHEST - LOWEST)
    child = np.where(change, np.where(WHOLE, whole, moved), child)

    if random.random() < 0.5:
        child[LOOK] = child[LOOK] * np.exp(random.normal(0, 0.3))
    child = np.where(WHOLE, np.round(child), child)
    return np.clip(child, LOWEST, HIGHEST)


def _too_similar(seat, others) -> bool:
    return any(
        np.abs((seat - other) / (HIGHEST - LOWEST)).sum() <= _LEAST_DIFFERENCE
        for other in others
    )


def is_birthday(row: int, rules: dict) -> bool:
    """New seats may join on this row of the day table."""
    return row >= rules["first_after_days"] and row % rules["every_days"] == 0


def survivors(inventions: list, rules: dict) -> list:
    """Earlier inventions that keep their place, best record after birth first."""
    def record(invention):
        days = len(invention.earned)
        return -sum(invention.earned) / np.sqrt(days + 250)

    return sorted(inventions, key=record)[: rules["seats"] - rules["newcomers"]]


def breed(
    *, market_key: str, row: int, founders, founder_results, inventions, try_out, rules
) -> list:
    """Choose this quarter's newcomers. Uses only days before row.

    try_out(seats, start, end) must return each seat's daily results. The
    random choices depend only on the market and the date, so the same
    history always gives the same newcomers.
    """
    random = np.random.default_rng(
        [rules["seed"], zlib.crc32(market_key.encode()), row]
    )
    start = max(1, row - rules["record_days"])
    best = np.argsort(-past_score(founder_results[:, start:row]), kind="stable")
    parents = [founders[i] for i in best[:_PARENTS]]
    parents += [i.seat for i in inventions if sum(i.earned) > 0]

    children = np.array([_child(random, parents) for _ in range(rules["tries"])])
    order = np.argsort(-past_score(try_out(children, start, row)), kind="stable")

    staying = [i.seat for i in survivors(inventions, rules)]
    chosen = []
    for index in order:
        if len(chosen) == rules["newcomers"]:
            break
        if not _too_similar(children[index], staying + chosen):
            chosen.append(children[index])
    return chosen


def share_votes(inventions: list, day_results, committee: dict) -> None:
    """Move votes between inventions after one day of real results."""
    votes = np.array([i.votes for i in inventions])
    votes = update_votes(
        votes / votes.sum(),
        day_results,
        learning_rate=committee["learning_rate"],
        fresh_start_share=committee["fresh_start_share"],
    )
    for invention, vote, result in zip(inventions, votes, day_results):
        invention.votes = float(vote * len(inventions))
        invention.earned.append(float(result))


def level_the_field(inventions: list) -> None:
    """At the start of a quarter nobody is too far behind to catch up."""
    for invention in inventions:
        invention.votes = max(invention.votes, _LEAST_VOTE)
