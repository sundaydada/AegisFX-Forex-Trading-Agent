"""How seats earn votes, and how their votes become one position."""

import numpy as np

from execution.council.day_table import DayTable

R_LIMIT = 3.0


def update_votes(votes, day_results, *, learning_rate, fresh_start_share):
    """Tomorrow's votes after one day of results.

    A seat that made money gains influence and one that lost it fades. A
    small share is spread evenly every day, so no seat is ever written off:
    a version that stops working can come back when the market changes.
    """
    grown = votes * np.exp(
        learning_rate * np.clip(day_results, -R_LIMIT, R_LIMIT)
    )
    grown = grown / grown.sum()
    return (1 - fresh_start_share) * grown + fresh_start_share / len(grown)


def vote_history(results, *, learning_rate, fresh_start_share):
    """votes[d] are the votes in force on day d, earned before day d.

    Returns (votes for every day, votes for the next day).
    """
    seats, days = results.shape
    history = np.zeros((days, seats))
    votes = np.ones(seats) / seats
    for d in range(days):
        history[d] = votes
        votes = update_votes(
            votes,
            results[:, d],
            learning_rate=learning_rate,
            fresh_start_share=fresh_start_share,
        )
    return history, votes


def friday_limits(days, session) -> tuple:
    """The project's weekend rules, as slots in this session's local time.

    Returns (first slot without new trades, slot by which to be flat) for
    every day, using a large number when the rule does not apply. It must
    agree with execution/trading_session.py, and a test checks that it does.
    """
    import pandas as pd

    from execution.trading_session import (
        FRIDAY_ENTRY_CUTOFF_HOUR_UTC,
        FRIDAY_FLATTEN_HOUR_UTC,
    )

    never = 99
    friday = days.dayofweek == 4

    def slot_at(hour_utc):
        """First mark at or after this UTC time on each day's date."""
        opening = (
            days + pd.Timedelta(hours=session.open_hour)
        ).tz_localize(session.timezone).tz_convert("UTC")
        limit = days.tz_localize("UTC") + pd.Timedelta(hours=hour_utc)
        slots = np.ceil((limit - opening) / pd.Timedelta(minutes=30))
        return np.clip(np.asarray(slots, dtype=float), 0, never)

    entry = np.where(friday, slot_at(FRIDAY_ENTRY_CUTOFF_HOUR_UTC), never)
    flat = np.where(friday, slot_at(FRIDAY_FLATTEN_HOUR_UTC), never)
    return entry.astype(int), flat.astype(int)


def follow_votes(
    table: DayTable,
    support: np.ndarray,
    *,
    distance: np.ndarray,
    cost: float,
    stop_slippage: float,
    enter_at: float,
    leave_below: float,
    max_trades: int,
    no_entry_from: np.ndarray,
    flat_by: np.ndarray,
    start: int = 0,
    last_slot: int = None,
) -> dict:
    """Trade the council's combined vote through every day from start on.

    support[d, k] runs from -1, all seats short, to +1, all seats long.
    Returns results in R after costs, results before costs, trade counts
    and the position after every mark. A live session passes last_slot, the
    mark it has reached, because later marks have not happened yet.
    """
    rows = slice(start, len(table.days))
    days, slots = len(table.days) - start, table.slots
    risk = distance[rows]
    active = (
        np.isfinite(risk)
        & np.isfinite(table.previous_close[rows])
        & np.isfinite(table.close[rows, -1])
        & ~table.stand_aside[rows]
    )

    position = np.zeros(days, dtype=np.int8)
    entry, stop = np.ones(days), np.zeros(days)
    trades = np.zeros(days, dtype=int)
    before_costs, costs = np.zeros(days), np.zeros(days)
    path = np.zeros((days, slots), dtype=np.int8)
    held_before = np.zeros(days, dtype=np.int8)

    with np.errstate(invalid="ignore", divide="ignore"):
        for k in range(1, slots + 1):
            at_close = k == slots
            price = table.mark[rows, k]
            seen = active & np.isfinite(price)
            if k == last_slot:
                held_before = position.copy()
            vote = np.zeros(days) if at_close else support[rows, k]

            leaving = (
                seen
                & (position != 0)
                & (
                    at_close
                    | (k >= flat_by[rows])
                    | (position * vote < leave_below)
                )
            )
            before_costs += np.where(
                leaving, position * (price / entry - 1) / risk, 0.0
            )
            position = np.where(leaving, 0, position).astype(np.int8)
            if at_close:
                break

            entering = (
                seen
                & (position == 0)
                & (trades < max_trades)
                & (np.abs(vote) >= enter_at)
                & (k < no_entry_from[rows])
                & (k < flat_by[rows])
            )
            position = np.where(
                entering, np.where(vote > 0, 1, -1), position
            ).astype(np.int8)
            entry = np.where(entering, price, entry)
            stop = np.where(entering, entry * (1 - position * risk), stop)
            trades += entering
            costs += np.where(entering, cost / risk, 0.0)
            path[:, k] = np.where(seen, position, 0)
            if k == last_slot:
                break

            stopped = seen & (
                ((position > 0) & (table.low[rows, k] <= stop))
                | ((position < 0) & (table.high[rows, k] >= stop))
            )
            before_costs += np.where(
                stopped,
                position * (stop / entry - 1) / risk - stop_slippage / risk,
                0.0,
            )
            position = np.where(stopped, 0, position).astype(np.int8)

    return {
        "result": before_costs - costs,
        "before_costs": before_costs,
        "trades": trades,
        "path": path,
        "held_before": held_before,
    }
