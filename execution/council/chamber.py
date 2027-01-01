"""The council in session, for people who want to watch it.

The council decides in live.form_opinion, which keeps only the sum of the
votes. This module asks the same rule the same questions and keeps every
single seat: how it voted at each mark, and the price at which it would
vote. It also asks "what if": for a range of prices, what would the council
want at its next vote?

It decides nothing. A test checks that its votes and its positions are the
ones form_opinion gives.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from execution.council.calendar import closed_all_day, short_hours
from execution.council.day_table import Candles, DayTable, build_day_table
from execution.council.seats import (
    ANCHOR,
    BAND,
    FIELDS,
    LOOK,
    SIDE,
    founding_seats,
    opening_gap,
    play,
    stop_distances,
)
from execution.council.settings import Market, Settings
from execution.council.voting import follow_votes, friday_limits

_WHAT_IF_PRICES = 401
_WHAT_IF_REACH = 2.5  # normal days, up and down from the price now


# Who sits in the chamber. The plan in the journal holds this for every day.


def write_seating(study, settings: Settings) -> dict:
    """Every seat and its votes for the next day, in a form JSON can hold."""
    seats, votes = study.seats_and_votes(settings)
    count = len(study.founders)
    return {
        "founders": [round(float(v), 9) for v in votes[:count]],
        "invented": [
            [round(float(x), 9) for x in (*seat, vote)]
            for seat, vote in zip(seats[count:], votes[count:])
        ],
    }


def read_seating(plan_row: dict, settings: Settings) -> tuple:
    """(seats, votes) from one row of a plan.

    Raises ValueError for a plan that does not name its seats, or that was
    made by another design.
    """
    found = plan_row.get("seating")
    if not found or plan_row.get("design") != settings.design_version:
        raise ValueError("the plan of that day does not say who voted")
    invented = np.array(found["invented"], dtype=float)
    invented = invented.reshape(-1, len(FIELDS) + 1)
    return (
        np.vstack([founding_seats(settings.committee), invented[:, :-1]]),
        np.r_[found["founders"], invented[:, -1]],
    )


# One day


@dataclass(frozen=True)
class Sitting:
    """One market day with every seat in view.

    Column k belongs to mark k, the moment half hour k begins. Column 0 is
    the open, when nobody votes. After the latest mark, prices are carried
    forward. So the column after it says how the seats would vote if the
    next vote were held at the latest price.
    """

    market: Market
    settings: Settings
    table: DayTable
    row: int
    seats: np.ndarray
    votes: np.ndarray
    distance: np.ndarray    # of the protective stop, for every day
    gap: np.ndarray
    cost: float
    holds: np.ndarray       # holds[seat, k] is 1 bought, 0 out or -1 sold
    support: np.ndarray     # votes for buying minus votes for selling
    wanted: np.ndarray      # the position the council wants: 1, 0 or -1

    @property
    def slots(self) -> int:
        return self.table.slots


def _ask_seats(table, seats, *, start, distance, gap, cost, settings):
    return play(
        table,
        seats,
        start=start,
        distance=distance,
        gap=gap,
        cost=cost,
        stop_slippage=settings.costs["stop_slippage"],
        max_trades=settings.committee["max_trades_per_day"],
    )[0]


def _ask_council(table, support, limits, *, start, distance, cost, settings):
    committee = settings.committee
    return follow_votes(
        table,
        support,
        distance=distance,
        cost=cost,
        stop_slippage=settings.costs["stop_slippage"],
        enter_at=committee["enter_at"],
        leave_below=committee["leave_below"],
        max_trades=committee["max_trades_per_day"],
        no_entry_from=limits[0],
        flat_by=limits[1],
        start=start,
    )["path"]


def _no_prices(market: Market, day: pd.Timestamp) -> str:
    calendar, date = market.session.calendar, day.date()
    holiday = closed_all_day(calendar, date) or short_hours(calendar, date)
    return f"there are no prices for {holiday or 'that day, it may be a holiday'}"


def hold_sitting(
    candles: Candles, market: Market, day, plan_row: dict, settings: Settings
) -> Sitting:
    """Replay one day with the seats and votes the plan of that day names."""
    seats, votes = read_seating(plan_row, settings)
    day = pd.Timestamp(day)
    table = build_day_table(candles, market.session)
    rows = np.flatnonzero(table.days == day)
    if not len(rows) or not np.isfinite(table.open[rows[0], 0]):
        raise ValueError(_no_prices(market, day))
    row = int(rows[0])
    if row != len(table.days) - 1:
        end = (day + pd.Timedelta(days=1)).tz_localize(market.session.timezone)
        table = build_day_table(
            candles.before(end.to_pydatetime()), market.session
        )

    normal, distance = stop_distances(table, settings.committee)
    gap, cost = opening_gap(table, normal), plan_row["cost"]
    options = dict(start=row, distance=distance, cost=cost, settings=settings)
    holds = _ask_seats(table, seats, gap=gap, **options)[:, 0, :]
    support = np.zeros_like(table.open)
    support[row] = votes @ holds
    limits = friday_limits(table.days, market.session)
    return Sitting(
        market=market,
        settings=settings,
        table=table,
        row=row,
        seats=seats,
        votes=votes,
        distance=distance,
        gap=gap,
        cost=cost,
        holds=holds,
        support=support[row],
        wanted=_ask_council(table, support, limits, **options)[0],
    )


# Where the votes are


def voting_lines(sitting: Sitting) -> tuple:
    """(buys above, sells below): the price at which each seat votes.

    One row per seat and one column per mark, up to the close. nan where a
    seat never votes that way. The full rule asks a little more, such as a
    price beyond the day's average, so a line is where a vote can begin.
    """
    table, row, seats = sitting.table, sitting.row, sitting.seats
    first_open, last_close = table.open[row, 0], table.previous_close[row]
    anchor, side = seats[:, ANCHOR], seats[:, SIDE]
    one_price = np.where(anchor == 1, first_open, last_close)
    both = anchor == 0
    top = np.where(both, max(first_open, last_close), one_price)
    bottom = np.where(both, min(first_open, last_close), one_price)

    usual = np.stack(
        [table.usual_move(int(look))[row] for look in seats[:, LOOK]]
    )
    usual[:, 0] = 0.0  # at the open price has not moved yet
    reach = seats[:, [BAND]] * usual
    buys, sells = top[:, None] * (1 + reach), bottom[:, None] * (1 - reach)
    buys[side == 2] = np.nan
    sells[side == 1] = np.nan
    return buys, sells


def price_of_share(lines, votes, share: float, side: int) -> np.ndarray:
    """At each mark, the price at which this share of all votes has come in.

    side is 1 for the lines above and -1 for the lines below. nan where the
    share is never reached.
    """
    found = np.full(lines.shape[1], np.nan)
    for k in range(lines.shape[1]):
        known = np.isfinite(lines[:, k])
        order = np.argsort(side * lines[known, k], kind="stable")
        total = np.cumsum(votes[known][order])
        reached = np.flatnonzero(total >= share - 1e-9)
        if len(reached):
            found[k] = lines[known, k][order][reached[0]]
    return found


# What if


@dataclass(frozen=True)
class _Copies(DayTable):
    """The same day many times, each with another price at the next mark."""

    last_close: float = np.nan

    @property
    def previous_close(self) -> np.ndarray:
        return np.full(len(self.days), self.last_close)


def _copy_day(sitting: Sitting, slot: int, prices: np.ndarray) -> _Copies:
    """One copy of today per price. In each the current half hour ends there."""
    table, row, count = sitting.table, sitting.row, len(prices)

    def copies(grid):
        return np.repeat(grid[row : row + 1], count, axis=0)

    opened, high, low, close = (
        copies(grid) for grid in (table.open, table.high, table.low, table.close)
    )
    average, mark = copies(table.average), copies(table.mark)
    high[:, slot] = np.fmax(high[:, slot], prices)
    low[:, slot] = np.fmin(low[:, slot], prices)
    close[:, slot:] = prices[:, None]
    opened[:, slot + 1 :] = mark[:, slot + 1 :] = prices[:, None]
    seen = slice(0, slot + 1)
    typical = (high[:, seen] + low[:, seen] + close[:, seen]) / 3
    average[:, slot + 1] = np.nanmean(typical, axis=1)
    looks = {int(look) for look in sitting.seats[:, LOOK]}
    return _Copies(
        days=table.days[[row] * count],
        open=opened,
        high=high,
        low=low,
        close=close,
        average=average,
        mark=mark,
        stand_aside=copies(table.stand_aside),
        last_real_slot=copies(table.last_real_slot),
        _usual={look: copies(table.usual_move(look)) for look in looks},
        last_close=table.previous_close[row],
    )


def ask_what_if(sitting: Sitting, slot: int, prices) -> tuple:
    """What the next vote would bring at each of these prices.

    slot is the latest mark. Returns (support, wanted position), one value
    per price. There is no vote after the last mark of a day, so the caller
    must not ask then.
    """
    if not 0 <= slot < sitting.slots - 1:
        raise ValueError("there is no further vote on this day")
    prices, row = np.asarray(prices, dtype=float), sitting.row
    table, count = _copy_day(sitting, slot, prices), len(prices)

    def same(values):
        return np.full(count, values[row])

    options = dict(
        start=0, distance=same(sitting.distance), cost=sitting.cost,
        settings=sitting.settings,
    )
    holds = _ask_seats(table, sitting.seats, gap=same(sitting.gap), **options)
    support = np.einsum("s,spk->pk", sitting.votes, holds.astype(float))
    limits = friday_limits(table.days, sitting.market.session)
    path = _ask_council(table, support, limits, **options)
    return support[:, slot + 1], path[:, slot + 1]


def next_vote(sitting: Sitting, slot: int) -> list:
    """The coming vote as ranges of price, from low to high.

    Each range is {"from", "to", "wants"}. The first has no lower end and
    the last no upper end, as far as prices were tried.
    """
    row = sitting.row
    price = sitting.table.mark[row, slot + 1]
    normal = sitting.distance[row] / sitting.settings.committee["stop_distance"]
    if not np.isfinite(price) or not np.isfinite(normal):
        return []
    reach = _WHAT_IF_REACH * normal
    prices = price * np.linspace(1 - reach, 1 + reach, _WHAT_IF_PRICES)
    _, wanted = ask_what_if(sitting, slot, prices)
    changes = np.flatnonzero(np.diff(wanted)) + 1
    edges = [None, *((prices[changes - 1] + prices[changes]) / 2), None]
    return [
        {"from": low, "to": high, "wants": int(wanted[first])}
        for low, high, first in zip(edges[:-1], edges[1:], [0, *changes])
    ]
