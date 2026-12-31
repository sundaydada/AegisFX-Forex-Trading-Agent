"""The council's mind: everything it knows, rebuilt from the price record.

study_market replays one market day by day. Each day the seats vote, the
votes become one position, the result is recorded, and only then do the
votes change. run_desk replays the desk over all markets the same way.

The live engine and the time machine call these same functions, so what
was tested is what trades. Nothing is kept that cannot be rebuilt, which
means a crash or restart cannot corrupt what the council has learned.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from execution.council.allocation import Room, morning_plan
from execution.council.day_table import DayTable
from execution.council.evidence import Beliefs, Evidence
from execution.council.inventor import (
    Invention,
    breed,
    is_birthday,
    level_the_field,
    share_votes,
    survivors,
)
from execution.council.seats import (
    founding_seats,
    opening_gap,
    play,
    stop_distances,
)
from execution.council.settings import Market, Settings
from execution.council.voting import follow_votes, friday_limits, vote_history


def round_trip_cost(spread: float, costs: dict) -> float:
    """Cost of getting in and out once, as a share of price."""
    slippage = max(
        costs["minimum_slippage"], costs["slippage_share_of_spread"] * spread
    )
    return spread + slippage


@dataclass
class MarketStudy:
    """What the council learned about one market from every day so far."""

    market: Market
    days: pd.DatetimeIndex      # the days it learned from
    cost: float
    normal: np.ndarray          # normal full day move, as a share of price
    distance: np.ndarray        # distance of the protective stop, same unit
    gap: np.ndarray             # opening gap, in normal days
    results: np.ndarray         # council's daily result in R, nan if closed
    trades: np.ndarray
    path: np.ndarray            # council's position after every mark
    average_seat: np.ndarray    # average daily result of a founding seat
    founders: np.ndarray
    founder_votes: np.ndarray   # votes in force on the next day
    inventions: list            # inventions seated on the next day
    births: list                # every invention there ever was

    def seats_and_votes(self, settings: Settings) -> tuple:
        """All seats and their votes for the next day. Votes add up to 1."""
        if not self.inventions:
            return self.founders, self.founder_votes
        share = settings.inventor["vote_share"]
        invented = np.array([i.votes for i in self.inventions])
        return (
            np.vstack([self.founders, [i.seat for i in self.inventions]]),
            np.r_[
                (1 - share) * self.founder_votes,
                share * invented / invented.sum(),
            ],
        )


def study_market(
    market: Market,
    table: DayTable,
    settings: Settings,
    *,
    spread: float,
    learned_days: int = None,
    known_births: dict = None,
) -> MarketStudy:
    """Replay one market through its learned days.

    known_births maps the last day before a birth to the seats born then.
    Live, they come from the journal, so past choices are never remade.
    """
    committee, rules = settings.committee, settings.inventor
    days = len(table.days) if learned_days is None else learned_days
    known_births = known_births or {}

    cost = round_trip_cost(spread, settings.costs)
    normal, distance = stop_distances(table, committee)
    gap = opening_gap(table, normal)
    options = {
        "distance": distance,
        "gap": gap,
        "cost": cost,
        "stop_slippage": settings.costs["stop_slippage"],
        "max_trades": committee["max_trades_per_day"],
    }

    founders = founding_seats(committee)
    positions, results = play(table, founders, end=days, **options)
    votes, next_votes = vote_history(
        results,
        learning_rate=committee["learning_rate"],
        fresh_start_share=committee["fresh_start_share"],
    )
    support = np.zeros_like(table.open)
    support[:days] = np.einsum("ds,sdk->dk", votes, positions.astype(float))

    inventions, births = [], []
    share = rules["vote_share"]

    def try_out(seats, start, end):
        return play(table, seats, start=start, end=end, **options)[1]

    first = next(
        (d for d in range(days + 1) if is_birthday(d, rules)), days + 1
    )
    for start in range(first, days + 1, rules["every_days"]):
        end = min(days, start + rules["every_days"])
        eve = table.days[start - 1]
        newborn = known_births.get(eve.date())
        if newborn is None:
            newborn = breed(
                market_key=market.key,
                row=start,
                founders=founders,
                founder_results=results,
                inventions=inventions,
                try_out=try_out,
                rules=rules,
            )
        staying = survivors(inventions, rules)
        for invention in inventions:
            if invention not in staying:
                invention.retired = eve
        joining = [
            Invention(seat=np.asarray(s, float), born=eve, row=start)
            for s in newborn
        ]
        if joining:
            p, r = play(
                table,
                np.array([i.seat for i in joining]),
                start=start,
                end=days,
                **options,
            )
            for index, invention in enumerate(joining):
                invention.positions, invention.results = p[index], r[index]
        inventions = staying + joining
        births.extend(joining)
        level_the_field(inventions)

        for d in range(start, end):
            weight = np.array([i.votes for i in inventions])
            held = np.array([i.positions[d - i.row] for i in inventions])
            support[d] = (1 - share) * support[d] + share * (
                weight / weight.sum()
            ) @ held
            share_votes(
                inventions,
                np.array([i.results[d - i.row] for i in inventions]),
                committee,
            )

    for invention in births:
        invention.let_go()

    no_entry_from, flat_by = friday_limits(table.days, market.session)
    traded = follow_votes(
        table,
        support,
        distance=distance,
        cost=cost,
        stop_slippage=options["stop_slippage"],
        enter_at=committee["enter_at"],
        leave_below=committee["leave_below"],
        max_trades=committee["max_trades_per_day"],
        no_entry_from=no_entry_from,
        flat_by=flat_by,
    )
    known = np.isfinite(distance)
    return MarketStudy(
        market=market,
        days=table.days[:days],
        cost=cost,
        normal=normal[:days],
        distance=distance[:days],
        gap=gap[:days],
        results=np.where(known, traded["result"], np.nan)[:days],
        trades=traded["trades"][:days],
        path=traded["path"][:days],
        average_seat=results.mean(axis=0),
        founders=founders,
        founder_votes=next_votes,
        inventions=inventions,
        births=births,
    )


@dataclass
class DeskRecord:
    """The desk replayed day by day, and what it believes now."""

    keys: list
    days: pd.DatetimeIndex
    returns: pd.Series        # daily return of the account
    risk: pd.DataFrame        # share of the account at risk, per market
    trust: pd.DataFrame
    beliefs: Beliefs          # as of the end of the record
    recent: np.ndarray
    halted_on: pd.Timestamp


def market_arrays(studies: list) -> tuple:
    """Every market's group, and which markets share a risk limit."""
    markets = [study.market for study in studies]
    return (
        np.array([m.group for m in markets]),
        Room.of(
            np.array([m.session.block for m in markets]),
            [m.currencies for m in markets],
        ),
    )


def run_desk(
    studies: list,
    settings: Settings,
    *,
    start: pd.Timestamp = None,
    before: pd.Timestamp = None,
    halt: bool = True,
) -> DeskRecord:
    """Replay the desk over all markets, using only days before each day.

    Days before start only teach. Days from start on are also traded, on a
    practice book that begins at 1.
    """
    desk = settings.desk
    groups, room = market_arrays(studies)
    columns = [s.market.key for s in studies]

    results = pd.concat([pd.Series(s.results, s.days) for s in studies], axis=1)
    results = results.sort_index()
    if before is not None:
        results = results[results.index < before]
    days, outcome = results.index, results.values

    evidence = Evidence(groups, desk)
    first = 0 if start is None else days.searchsorted(start)
    value = peak = 1.0
    halted_on = None
    returns, risks, trusts = [], [], []
    for d in range(len(days)):
        if d >= first:
            beliefs = evidence.beliefs()
            risk = morning_plan(
                beliefs, room=room, drawdown=1 - value / peak, desk=desk
            )
            risk = np.where(np.isfinite(outcome[d]), risk, 0.0)
            if halted_on is not None:
                risk = np.zeros_like(risk)
            gained = float(risk @ np.nan_to_num(outcome[d]))
            value *= 1 + gained
            peak = max(peak, value)
            if halt and halted_on is None and 1 - value / peak >= 0.10:
                halted_on = days[d]
            returns.append(gained)
            risks.append(risk)
            trusts.append(beliefs.trust)
        evidence.learn(outcome[d])

    traded = days[first:]
    return DeskRecord(
        keys=columns,
        days=traded,
        returns=pd.Series(returns, traded, dtype=float),
        risk=pd.DataFrame(risks, traded, columns),
        trust=pd.DataFrame(trusts, traded, columns),
        beliefs=evidence.beliefs(),
        recent=evidence.recent,
        halted_on=halted_on,
    )
