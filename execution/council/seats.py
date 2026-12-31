"""One seat on the council is one version of the trading rule.

The rule, published by Zarattini, Aziz and Barbon in 2024, says that most
of the time price wanders inside a normal range around the day's open. A
move beyond that range tends to continue until the close. So:

* buy when price breaks above the normal range and above the day's average
* sell when it breaks below the range and below the day's average
* get out when the move fades, and always before the session ends

Versions disagree about how to measure "normal", how far is far enough and
when a move has faded. Each combination of answers is a seat.
"""

import itertools

import numpy as np

from execution.council.day_table import DayTable

FIELDS = (
    "look",           # days used to measure the normal range
    "band",           # how many normal ranges price must break
    "exit_rule",      # 0 back inside range or average, 1 average only, 2 hold
    "exit_slack",     # share of the band that counts as back inside
    "first_slot",     # earliest mark at which this seat may act
    "last_from_end",  # latest mark, counted back from the close
    "anchor",         # range starts at 0 open or last close, 1 open, 2 last close
    "needs_average",  # 1 when price must also be beyond the day's average
    "side",           # 0 both ways, 1 only buys, 2 only sells
    "least_gap",      # smallest opening gap, in normal days, 0 for any
)
LOOK, BAND, EXIT, SLACK, FIRST, LAST, ANCHOR, AVERAGE, SIDE, GAP = range(10)
LOWEST = np.array([5, 0.5, 0, 0.0, 1, 1, 0, 0, 0, 0.0])
HIGHEST = np.array([90, 3.0, 2, 1.0, 4, 6, 2, 1, 2, 1.0])
WHOLE = np.array([1, 0, 1, 0, 1, 1, 1, 1, 1, 0], dtype=bool)
_ANY_GAP = 0.05


def founding_seats(committee: dict) -> np.ndarray:
    """The published rule at every combination of plain settings."""
    return np.array(
        [
            [look, band, rule, 1.0, 1, 1, 0, 1, 0, 0.0]
            for look, band, rule in itertools.product(
                committee["looks"], committee["bands"], committee["exit_rules"]
            )
        ],
        dtype=float,
    )


def describe(seat) -> str:
    """A seat in plain words, for the journal and the dashboard."""
    side = {0: "buys and sells", 1: "only buys", 2: "only sells"}[int(seat[SIDE])]
    leave = {
        0: "leaves when the move fades",
        1: "leaves at the day's average price",
        2: "holds to the close",
    }[int(seat[EXIT])]
    text = (
        f"{side} breaks of {seat[BAND]:.2f} normal ranges over"
        f" {int(seat[LOOK])} days, {leave}"
    )
    if int(seat[ANCHOR]) == 1:
        text += ", measured from the open"
    elif int(seat[ANCHOR]) == 2:
        text += ", measured from yesterday's close"
    if seat[GAP] > _ANY_GAP:
        text += f", only after a gap of {seat[GAP]:.2f} normal days"
    return text


def stop_distances(table: DayTable, committee: dict) -> tuple:
    """(normal full day move, distance of the protective stop), as shares."""
    normal = table.usual_move(committee["stop_look"])[:, -1]
    return normal, committee["stop_distance"] * np.maximum(normal, 1e-4)


def opening_gap(table: DayTable, normal_day: np.ndarray) -> np.ndarray:
    """Size of the opening gap, measured in normal full day moves."""
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.abs(table.open[:, 0] / table.previous_close - 1) / normal_day


def play(
    table: DayTable,
    seats: np.ndarray,
    *,
    distance: np.ndarray,
    gap: np.ndarray,
    cost: float,
    stop_slippage: float,
    max_trades: int,
    start: int = 0,
    end: int = None,
) -> tuple:
    """Play every seat through days start to end.

    Returns (positions, results). positions[s, d, k] is +1, 0 or -1 after
    mark k. results[s, d] is the day's profit after costs in R, where 1 R
    is the loss taken when the protective stop is hit.
    """
    end = len(table.days) if end is None else end
    rows, risk = slice(start, end), distance[start:end]
    seats = np.atleast_2d(seats)
    count, days, slots = len(seats), max(0, end - start), table.slots
    positions = np.zeros((count, days, slots), dtype=np.int8)
    result = np.zeros((count, days))
    if days == 0:
        return positions, result

    looks, which = np.unique(seats[:, LOOK].astype(int), return_inverse=True)
    usual = np.stack([table.usual_move(look)[rows] for look in looks])

    def column(field):
        return seats[:, field][:, None]

    first_open = table.open[rows, 0]
    last_close = table.previous_close[rows]

    # The normal range starts from the open, last night's close, or both.
    anchor = column(ANCHOR)
    one_price = np.where(anchor == 1, first_open, last_close)
    both = anchor == 0
    range_top = np.where(both, np.maximum(first_open, last_close), one_price)
    range_bottom = np.where(both, np.minimum(first_open, last_close), one_price)

    tradable = (
        np.isfinite(risk)
        & np.isfinite(first_open)
        & np.isfinite(last_close)
        & np.isfinite(table.close[rows, -1])
        & ~table.stand_aside[rows]
    )
    active = tradable & (
        (column(GAP) <= _ANY_GAP) | (gap[rows] >= column(GAP))
    )

    band, inner = column(BAND), column(BAND) * column(SLACK)
    rule, side = column(EXIT), column(SIDE)
    ignores_average = column(AVERAGE) == 0
    first, last = column(FIRST), slots - column(LAST)

    position = np.zeros((count, days), dtype=np.int8)
    entry, stop = np.ones((count, days)), np.zeros((count, days))
    trades = np.zeros((count, days), dtype=np.int8)

    with np.errstate(invalid="ignore", divide="ignore"):
        for k in range(1, slots + 1):
            price, average = table.mark[rows, k], table.average[rows, k]
            normal = usual[which, :, k]
            seen = active & np.isfinite(price) & np.isfinite(normal)
            above, below = price > average, price < average

            # 1. Leave: at the close always, before it when the move fades.
            leaving = seen & (position != 0)
            if k < slots:
                back_down = below | (
                    (rule == 0) & (price < range_top * (1 + inner * normal))
                )
                back_up = above | (
                    (rule == 0) & (price > range_bottom * (1 - inner * normal))
                )
                leaving &= (rule != 2) & np.where(
                    position > 0, back_down, back_up
                )
            np.add(
                result,
                position * (price / entry - 1) / risk,
                out=result,
                where=leaving,
            )
            position[leaving] = 0
            if k == slots:
                break

            # 2. Enter: price has broken out of the normal range.
            may_enter = (
                seen
                & (position == 0)
                & (trades < max_trades)
                & (k >= first)
                & (k <= last)
            )
            buying = (
                may_enter
                & (side != 2)
                & (price > range_top * (1 + band * normal))
                & (ignores_average | above)
            )
            selling = (
                may_enter
                & ~buying
                & (side != 1)
                & (price < range_bottom * (1 - band * normal))
                & (ignores_average | below)
            )
            entering = buying | selling
            position[buying], position[selling] = 1, -1
            np.copyto(entry, price, where=entering)
            np.copyto(stop, entry * (1 - position * risk), where=entering)
            trades += entering
            np.subtract(result, cost / risk, out=result, where=entering)
            np.copyto(positions[:, :, k], position, where=seen)

            # 3. The stop held at the broker works inside the half hour too.
            stopped = seen & (
                ((position > 0) & (table.low[rows, k] <= stop))
                | ((position < 0) & (table.high[rows, k] >= stop))
            )
            np.add(
                result,
                position * (stop / entry - 1) / risk - stop_slippage / risk,
                out=result,
                where=stopped,
            )
            position[stopped] = 0
    return positions, result
