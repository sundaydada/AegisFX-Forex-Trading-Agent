"""What the council wants to hold right now.

At every half hour mark the whole day so far is replayed from prices, with
this morning's votes. Nothing is remembered between marks, so a restart in
the middle of a session reaches the same answer as never having stopped.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from execution.council.calendar import short_hours
from execution.council.day_table import BAR_SECONDS, Candles, build_day_table
from execution.council.mind import MarketStudy
from execution.council.seats import opening_gap, play, stop_distances
from execution.council.settings import Session, Settings
from execution.council.voting import follow_votes, friday_limits

# Calendar days of prices, more than the longest look back (90 trading days).
TAIL_DAYS = 240


@dataclass(frozen=True)
class SessionClock:
    """Where one session stands at this moment, in its own local time."""

    session: Session
    day: pd.Timestamp       # local calendar day
    opens: datetime         # UTC
    closes: datetime        # UTC
    slot: int               # last mark reached; below 0 before the open
    short_day: str          # reason for short hours, or an empty text

    @property
    def is_trading_day(self) -> bool:
        return self.day.dayofweek < 5

    @property
    def running(self) -> bool:
        return self.is_trading_day and 0 <= self.slot < self.session.slots

    @property
    def mark_time(self) -> datetime:
        return self.opens + timedelta(seconds=BAR_SECONDS * max(self.slot, 0))


def read_clock(session: Session, now: datetime) -> SessionClock:
    local = pd.Timestamp(now).tz_convert(session.timezone)
    day = local.normalize().tz_localize(None)

    def moment(hour):
        naive = day + pd.Timedelta(hours=hour)
        return naive.tz_localize(session.timezone).tz_convert("UTC").to_pydatetime()

    opens, closes = moment(session.open_hour), moment(session.close_hour)
    seconds = (now - opens).total_seconds()
    return SessionClock(
        session=session,
        day=day,
        opens=opens,
        closes=closes,
        slot=min(session.slots, math.floor(seconds / BAR_SECONDS)),
        short_day=short_hours(session.calendar, day.date()) or "",
    )


@dataclass(frozen=True)
class Opinion:
    """The council's view of one market at one mark."""

    key: str
    day: pd.Timestamp
    slot: int
    price: float
    support: float          # minus 1, all seats short, to plus 1, all long
    wanted: int             # position the rules call for: 1, 0 or -1
    entered_now: bool       # True only when the entry belongs to this mark
    trades_today: int
    stop_distance: float    # share of price
    seats_long: float       # share of the votes
    seats_short: float
    gap: float              # today's opening gap, in normal days
    note: str


def recent_tail(candles: Candles, now: datetime) -> Candles:
    oldest = now.timestamp() - TAIL_DAYS * 86400
    return candles.take(candles.time >= oldest)


def form_opinion(
    study: MarketStudy,
    candles: Candles,
    clock: SessionClock,
    settings: Settings,
) -> Opinion:
    """Replay today with this morning's votes and say what to hold.

    candles must include the half hour in progress, because its opening
    price is the price at this mark. Raises ValueError when today's prices
    are missing or incomplete, and then no one should trade on them.
    """
    committee, slot = settings.committee, clock.slot
    table = build_day_table(candles, clock.session)
    if not len(table.days) or table.days[-1] != clock.day:
        raise ValueError("there are no prices for today")
    row = len(table.days) - 1
    if not 0 <= slot < table.slots:
        raise ValueError("the session is not running")
    if table.last_real_slot[row] < slot - 1:
        raise ValueError("the latest half hour of prices is missing")
    if not np.isfinite(table.open[row, 0]):
        raise ValueError("the opening price is missing")

    normal, distance = stop_distances(table, committee)
    gap = opening_gap(table, normal)
    seats, votes = study.seats_and_votes(settings)
    positions, _ = play(
        table,
        seats,
        start=row,
        distance=distance,
        gap=gap,
        cost=study.cost,
        stop_slippage=settings.costs["stop_slippage"],
        max_trades=committee["max_trades_per_day"],
    )
    today = positions[:, 0, :].astype(float)
    support = np.zeros_like(table.open)
    support[row] = votes @ today

    no_entry_from, flat_by = friday_limits(table.days, clock.session)
    traded = follow_votes(
        table,
        support,
        distance=distance,
        cost=study.cost,
        stop_slippage=settings.costs["stop_slippage"],
        enter_at=committee["enter_at"],
        leave_below=committee["leave_below"],
        max_trades=committee["max_trades_per_day"],
        no_entry_from=no_entry_from,
        flat_by=flat_by,
        start=row,
        last_slot=slot,
    )
    path = traded["path"][0]
    wanted = int(path[slot]) if slot else 0
    before = int(traded["held_before"][0])

    note = ""
    if clock.short_day:
        note = f"stands aside, short hours on {clock.short_day}"
    elif not np.isfinite(distance[row]):
        note = "not enough history yet"
    elif slot >= flat_by[row]:
        note = "flat before the weekend"
    elif slot >= no_entry_from[row]:
        note = "no new trades on Friday afternoon"
    return Opinion(
        key=study.market.key,
        day=clock.day,
        slot=slot,
        price=float(table.mark[row, slot]),
        support=float(support[row, slot]) if slot else 0.0,
        wanted=wanted,
        entered_now=wanted != 0 and before != wanted,
        trades_today=int(traded["trades"][0]),
        stop_distance=float(distance[row]),
        seats_long=float(votes[today[:, slot] > 0].sum()) if slot else 0.0,
        seats_short=float(votes[today[:, slot] < 0].sum()) if slot else 0.0,
        gap=float(gap[row]),
        note=note,
    )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
