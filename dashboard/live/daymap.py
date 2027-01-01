"""One market on one day, as the page draws it.

The map: at which price each seat votes, how price moved, and what the
council did. The chamber: how every seat voted at each half hour mark.
"""

from datetime import date, datetime, timedelta, timezone

import numpy as np

from dashboard.live import words
from execution.council.chamber import Sitting, next_vote, price_of_share, voting_lines
from execution.council.day_table import BAR_SECONDS
from execution.council.live import SessionClock, read_clock
from execution.council.seats import describe, founding_seats

LEVELS = (0.25, 0.5, 0.75)   # shares of the votes that get their own tint
_A_MOMENT = 300              # an order belongs to the mark up to this long before it
_LETTERS = np.array(["s", ".", "b"])   # sold, out, bought


def seconds(moment) -> float:
    """A moment of the journal as seconds since 1970."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    return moment.timestamp()


def _numbers(values, digits: int) -> list:
    """Rounded, with None where there is no value."""
    return [
        round(float(value), digits) if np.isfinite(value) else None
        for value in values
    ]


def clock_of_day(session, day: date) -> SessionClock:
    """The clock of a session at the end of this day."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
    return read_clock(session, read_clock(session, noon).closes)


def _latest_mark(sitting: Sitting, clock: SessionClock) -> int:
    """The latest mark whose price is known. Right after a mark the new
    half hour can still be missing."""
    return min(clock.slot, int(sitting.table.last_real_slot[sitting.row]))


def _held_at(trades: list, moment: float):
    """The trade that was open just after a mark, or None."""
    after = moment + _A_MOMENT
    for trade in trades:
        if seconds(trade["opened"]) <= after and (
            trade["closed"] is None or seconds(trade["closed"]) > after
        ):
            return trade
    return None


def _vote(sitting: Sitting, k: int) -> dict:
    """Every seat's vote at one mark."""
    holds = sitting.holds[:, k]
    buying = float(sitting.votes[holds > 0].sum())
    selling = float(sitting.votes[holds < 0].sum())
    return {
        "holds": "".join(_LETTERS[holds + 1]),
        "buying": round(buying, 4),
        "selling": round(selling, 4),
        "words": words.vote_share(buying, selling),
    }


def _river(buys: np.ndarray, sells: np.ndarray) -> tuple:
    """Where nobody votes: between the lowest line to buy and the highest
    line to sell. After a big gap they can cross, then the river is dry."""
    top, bottom = np.nanmin(buys, axis=0), np.nanmax(sells, axis=0)
    middle = (top + bottom) / 2
    return np.maximum(top, middle), np.minimum(bottom, middle)


def _seats(sitting: Sitting) -> list:
    founders = len(founding_seats(sitting.settings.committee))
    return [
        {
            "votes": round(float(votes), 6),
            "words": words.seat(describe(seat), float(votes), i >= founders),
            "invented": i >= founders,
        }
        for i, (seat, votes) in enumerate(zip(sitting.seats, sitting.votes))
    ]


def draw_day(
    sitting: Sitting, clock: SessionClock, *, now: datetime, decisions: list,
    trades: list, track: list, digits: int, paid: bool, zone,
) -> dict:
    """Everything the page needs for one market and day.

    decisions and trades are the journal's rows of this market and day.
    track is the way price went, as (seconds, price) points. paid says
    whether the market has money to trade with.
    """
    slots, slot = sitting.slots, _latest_mark(sitting, clock)
    marks = [clock.opens + timedelta(seconds=BAR_SECONDS * k) for k in range(slots + 1)]
    prices = sitting.table.mark[sitting.row]
    running = clock.opens <= now < clock.closes
    said = {row["slot"]: row for row in decisions}

    votes = []
    for k in range(slot + 1):
        done, trade = said.get(k), _held_at(trades, seconds(marks[k]))
        side = trade["side"] if trade else 0
        price = words.price_text(trade["open_price"] if trade else prices[k], digits)
        votes.append({
            **_vote(sitting, k),
            "slot": k,
            "time": seconds(marks[k]),
            "price": round(float(prices[k]), digits),
            "held": side if paid else int(sitting.wanted[k]),
            "title": f"The vote at {words.clock_time(marks[k], zone)}" if k else "The open",
            "did": words.at_mark(
                done and done["action"], done and done["reason"], price
            ) if k else "Nobody votes at the open.",
        })

    held, aside = votes[-1]["held"] if votes else 0, clock.short_day
    vote_ahead = running and 0 <= slot < slots - 1 and not aside
    straw_poll, following = None, None
    if vote_ahead:
        straw_poll = {**_vote(sitting, slot + 1), "title": "If it voted now", "did": ""}
        price = float(prices[slot + 1])
        ranges = next_vote(sitting, slot)
        following = {
            "slot": slot + 1,
            "time": seconds(marks[slot + 1]),
            "ranges": [
                {**r, "label": words.action_label(r["wants"], held)} for r in ranges
            ],
            "words": words.next_vote(
                ranges, held=held, price=price, digits=digits, paid=paid,
                time=words.clock_time(marks[slot + 1], zone),
            ) if ranges else "",
        }

    buys, sells = voting_lines(sitting)
    river = _river(buys, sells)
    fine, committee = digits + 1, sitting.settings.committee
    return {
        "key": sitting.market.key,
        "name": sitting.market.name,
        "day": str(clock.day.date()),
        "date": words.full_date(clock.day.date()),
        "digits": digits,
        "paid": paid,
        "running": running,
        "slot": slot,
        "slots": slots,
        "marks": [seconds(mark) for mark in marks],
        "river": {"top": _numbers(river[0], fine), "bottom": _numbers(river[1], fine)},
        "lines": {
            "buys": [_numbers(line, fine) for line in buys],
            "sells": [_numbers(line, fine) for line in sells],
        },
        "levels": [
            {
                "share": share,
                "buys": _numbers(price_of_share(buys, sitting.votes, share, 1), fine),
                "sells": _numbers(price_of_share(sells, sitting.votes, share, -1), fine),
            }
            for share in LEVELS
        ],
        "seats": _seats(sitting),
        "votes": votes,
        "live": straw_poll,
        "next": following,
        "next_words": following["words"] if following else words.next_step(
            slot=clock.slot, slots=slots, aside=aside,
            close=words.clock_time(clock.closes, zone),
        ),
        "enter_at": committee["enter_at"],
        "rules": words.rules(committee["enter_at"], committee["leave_below"]),
        "track": [[round(t), round(p, fine)] for t, p in track],
        "trades": [
            {
                "side": trade["side"],
                "opened": seconds(trade["opened"]),
                "open_price": trade["open_price"],
                "stop_price": trade["stop_price"],
                "closed": seconds(trade["closed"]) if trade["closed"] else None,
                "close_price": trade["close_price"],
            }
            for trade in reversed(trades)
        ],
        "now": now.timestamp(),
    }


def half_hour_track(sitting: Sitting, clock: SessionClock) -> list:
    """A rough track from half hour prices, for when no finer ones come."""
    last = _latest_mark(sitting, clock)
    prices = sitting.table.mark[sitting.row]
    return [
        (seconds(clock.opens) + BAR_SECONDS * k, float(prices[k]))
        for k in range(last + 2)
        if np.isfinite(prices[k])
    ]
