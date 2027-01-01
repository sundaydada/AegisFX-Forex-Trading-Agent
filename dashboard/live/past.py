"""What the app shows about the past: trades, diary and track record."""

from datetime import date, datetime, timedelta

import numpy as np

from dashboard.live import words
from dashboard.live.daymap import seconds
from dashboard.live.facts import APPRENTICE, Sources, open_journal
from execution.council.critic import judge_apprentice, judge_edge
from execution.council.month_end import next_turn
from execution.council.replay import by_year, figures, unpack
from services.worker.council_month_end import month_ends, verdict
from services.worker.council_wiring import missing_for_practice
from services.worker.council_worker import EVENING_UTC

_FEWEST_DAYS_AHEAD = 60
_RANGE = (5, 50, 95)   # percent: nine of ten stretches lie between the ends


# Trades


def trades(sources: Sources) -> dict:
    with open_journal(sources.journal) as journal:
        if journal is None:
            return {"headline": words.trades_so_far([], 0, ""), "rows": []}
        names = {market.key: market.name for market in sources.settings.markets}
        mode, currency = journal.fact("mode", "watch"), journal.fact("currency", "")
        rows = [
            _row(trade, names, sources)
            for mine in (mode, APPRENTICE)
            for trade in journal.trades(mode=mine)
        ]
        return {
            "headline": words.trades_so_far(
                [trade["profit"] for trade in journal.finished(mode)],
                len(journal.open_trades(mode)), currency,
            ),
            "rows": sorted(rows, key=lambda row: -row["opened"]),
            "currency": currency,
            "first_apprentice": f"{words.FIRST_APPRENTICE} On paper only.",
            "second_apprentice": f"{words.SECOND_APPRENTICE} On paper only.",
            "month_ends": [
                {
                    "month": words.month_name(one["month"]),
                    "did": words.month_bets(one["bought"], one["sold"]),
                    "why": words.month_lead(one["lead"]),
                    "result": one["profit"],
                    "over": one["ended"] is not None,
                }
                for one in month_ends(journal)
            ],
        }


def _row(trade: dict, names: dict, sources: Sources) -> dict:
    zone, closed = sources.zone, trade["closed"]
    opened = datetime.fromisoformat(trade["opened"])
    today = sources.clock().astimezone(zone).date()
    return {
        "apprentice": trade["mode"] == APPRENTICE,
        "market": trade["market"],
        "name": names.get(trade["market"], trade["pair"]),
        "day": trade["day"],
        "opened": seconds(trade["opened"]),
        "when": f"{words.day_words(opened.astimezone(zone).date(), today)}, "
                f"{words.clock_time(opened, zone)}",
        "until": words.clock_time(datetime.fromisoformat(closed), zone) if closed else "",
        "side": trade["side"],
        "units": words.size_text(trade["units"]),
        "open_price": sources.price_text(trade["pair"], trade["open_price"]),
        "close_price": closed and sources.price_text(trade["pair"], trade["close_price"]),
        "result": trade["profit"],
        "risked": trade["risk_amount"],
        "why": words.why_closed(trade["close_reason"]) if closed else "Still open.",
    }


# The diary


def diary(sources: Sources) -> dict:
    now = sources.clock()
    due = now.replace(hour=EVENING_UTC[0], minute=EVENING_UTC[1], second=0, microsecond=0)
    while due <= now or due.weekday() >= 5:
        due += timedelta(days=1)
    today = now.astimezone(sources.zone).date()
    day = words.day_words(due.astimezone(sources.zone).date(), today)
    entries = []
    with open_journal(sources.journal) as journal:
        for review in journal.reviews(limit=250) if journal else []:
            entries.append({
                "day": review["day"],
                "date": words.full_date(date.fromisoformat(review["day"])),
                "parts": [
                    {"title": title, "lines": [words.typeset(line) for line in lines]}
                    for title, *lines in (
                        part.split("\n") for part in review["story"].split("\n\n")
                    )
                ],
            })
    return {
        "entries": entries,
        "next": f"The next entry is due {day}, soon after {words.clock_time(due, sources.zone)}.",
    }


# The track record


def record(sources: Sources) -> dict:
    with open_journal(sources.journal) as journal:
        replay = journal.fact("replay") if journal else None
        if not replay:
            return {"ready": False}
        mode = journal.fact("mode", "watch")
        today = sources.clock().astimezone(sources.zone).date()
        returns = unpack(replay)
        live = _live(journal, mode)
        names = {market.key: market.name for market in sources.settings.markets}
        edge = judge_edge(returns)
        ahead = max(_FEWEST_DAYS_AHEAD, len(live) + 19)
        trust = journal.fact("trust_by_month") or {"months": [], "trust": {}}
        return {
            "ready": True,
            "replay_words": words.replay(figures(replay), returns.index[0].year),
            "years": by_year(replay),
            "growth": _growth(returns),
            "edge": words.typeset(edge.words) if edge else "",
            "fading": bool(edge and edge.fading),
            "expected": expected_range(returns.values, ahead),
            "expected_words": words.expected(ahead),
            "live": live,
            "live_words": _live_words(live),
            "missing": [
                words.sentence(what)
                for what in missing_for_practice(journal, sources.settings)
            ],
            "apprentices": words.apprentices(
                judge_apprentice(journal.finished(APPRENTICE)),
                verdict(journal), next_turn(today), today,
            ),
            "trust": {
                "months": trust["months"],
                "rows": [
                    {"name": names.get(key, key), "values": values}
                    for key, values in sorted(
                        trust["trust"].items(), key=lambda item: -sum(item[1])
                    )
                ],
            },
        }


def expected_range(returns: np.ndarray, days: int) -> dict:
    """How far the replay moved in 0, 1, 2 and more days in a row.

    Every stretch of that length in the replay counts. Nine of ten ended
    between low and high.
    """
    value = np.r_[1.0, np.cumprod(1 + np.asarray(returns, dtype=float))]
    rows = [(0.0, 0.0, 0.0)]
    for length in range(1, min(days, len(value) - 1) + 1):
        moves = value[length:] / value[:-length] - 1
        rows.append(tuple(float(q) for q in np.percentile(moves, _RANGE)))
    low, middle, high = zip(*rows)
    return {
        name: [round(x, 5) for x in values]
        for name, values in (("low", low), ("middle", middle), ("high", high))
    }


def _live(journal, mode: str) -> list:
    """The account's result after each day at work, as shares of the start."""
    start = (journal.fact("paper_start") or {}).get("nav") or journal.fact("nav")
    results, total, points = {}, 0.0, [{"day": None, "result": 0.0}]
    for trade in journal.finished(mode):
        results[trade["day"]] = results.get(trade["day"], 0.0) + trade["profit"]
    for day in sorted(journal.plan_days()):
        if journal.looks(mode, day):
            total += results.get(day, 0.0)
            points.append({"day": day, "result": round(total / start, 6)})
    return points


def _live_words(live: list) -> str:
    days = len(live) - 1
    if not days:
        return "The first day on paper has not begun yet."
    since = date.fromisoformat(live[1]["day"])
    return (
        f"{words.count(days).capitalize()} {'day' if days == 1 else 'days'} on paper so far,"
        f" since {since:%B} {since.day}, {since.year}. A real answer takes at least a year."
    )


def _growth(returns) -> list:
    """What 100 at the start became, once a week."""
    value = 100 * (1 + returns).cumprod()
    weekly = value.groupby(value.index.to_period("W")).tail(1)
    return [[str(day.date()), round(float(x), 2)] for day, x in weekly.items()]
