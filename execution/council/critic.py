"""The critic: judges the council's own work after every trading day.

It asks the questions a good trader asks in the evening. What happened?
Did I do what I was tested to do? What did I get wrong? Is my edge still
alive? What do I believe now that I did not believe yesterday? What happens
next?

The critic can lower risk and it can stop new trades. It can never raise
risk above the plan. Its words are built from measured numbers only.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from execution.council.replay import sharpe, yearly
from execution.council.seats import BAND, EXIT, LOOK, describe

# Real trades are compared with the same trades in the replay. A shortfall
# that is both large and unlikely to be chance means something is broken.
_LEAST_TRADES = 10
_SHORTFALL_R = 0.10
_UNLIKELY = 2.0
_VERY_UNLIKELY = 3.0
_WORTH_MENTIONING = 0.03
_CHECKPOINTS = (60, 120, 240, 480)  # trading days with a finished trade
_CONVINCING = 0.975
_RECENT = pd.DateOffset(years=2)  # less says little about a trading idea
_DOUBTFUL = 0.10
_BIG_GAP = 1.0
_CALM = 0.7


@dataclass(frozen=True)
class Verdict:
    brake: float     # 1 trade the plan, 0.5 half of it, 0 no new trades
    reason: str
    trades: int
    average_gap: float  # real result minus replayed result, in R per trade


@dataclass(frozen=True)
class Edge:
    recent: float  # result of an average year during the last two years
    before: float  # the same for all the years before them
    chance: float  # how often two years come out this weak by bad luck alone

    @property
    def fading(self) -> bool:
        return self.chance < _DOUBTFUL

    @property
    def words(self) -> str:
        times = round(100 * self.chance)
        often = {0: "less than once", 1: "once"}.get(times, f"{times} times")
        if self.chance < 1 - _CONVINCING:
            verdict = (
                "That is hardly bad luck. A person should decide whether this"
                " design goes on"
            )
        elif self.fading:
            verdict = "That can be bad luck, or the edge is fading"
        else:
            verdict = "That is within the usual ups and downs"
        return (
            f"In the replay the last two years made {self.recent:+.1%} a year,"
            f" and the years before {self.before:+.1%}. If nothing had changed,"
            f" two years no better than these would come up {often} in 100."
            f" {verdict}."
        )


def _chance_below(z: float) -> float:
    """Chance that luck alone gives a value below z."""
    return 0.5 * math.erfc(-z / math.sqrt(2))


def judge_edge(returns):
    """Is the edge still alive? None while there are too few years to say.

    returns holds the replay's daily results, oldest first. The desk forgets
    slowly, so that it does not run after luck, and therefore it also leaves
    a dying edge slowly. This makes the fading visible early. It only warns.
    Nobody has shown that braking on it would help, so a person decides.
    """
    is_recent = returns.index > returns.index.max() - _RECENT
    before, recent = returns[~is_recent], returns[is_recent]
    if len(before) <= len(recent):
        return None
    # n years of results tell the Sharpe only to within one over root n.
    error = math.sqrt(252 / len(before) + 252 / len(recent))
    weaker = (sharpe(recent) - sharpe(before)) / error
    return Edge(yearly(recent), yearly(before), _chance_below(weaker))


def judge_execution(gaps) -> Verdict:
    """Are real trades keeping up with the replay?

    gaps holds, for each finished trading day and market, the real result
    minus the replayed result in R.
    """
    gaps = np.asarray(gaps, dtype=float)
    gaps = gaps[np.isfinite(gaps)]
    count = len(gaps)
    average = float(gaps.mean()) if count else 0.0
    if count < _LEAST_TRADES:
        return Verdict(1.0, "too few trades to judge", count, average)

    error = max(float(gaps.std(ddof=1)) / math.sqrt(count), 1e-9)
    if average < -_SHORTFALL_R and average / error < -_VERY_UNLIKELY:
        return Verdict(
            0.0,
            "real trades do clearly worse than the replay, so no new trades"
            " until a person has looked",
            count,
            average,
        )
    if average < -_SHORTFALL_R and average / error < -_UNLIKELY:
        return Verdict(
            0.5,
            "real trades do worse than the replay, so size is halved",
            count,
            average,
        )
    return Verdict(1.0, "real trades keep up with the replay", count, average)


def judge_apprentice(trades: list, *, full_risk: float = None) -> dict:
    """Has the idea on trial earned its place? Only its live trades count.

    Trades opened on the same day are one bet, because stock indices move
    together. So days are counted, not trades. The verdict changes only at
    a few checkpoints: whoever judges every evening will one evening see
    luck and call it skill.

    An idea that bets more on some days than on others is measured in full
    bets. full_risk is the share of the account that a full bet risks.
    """
    days = {}
    for trade in trades:
        size = trade["risk_fraction"] / full_risk if full_risk else 1.0
        days.setdefault(trade["day"], []).append(trade["result_r"] * size)
    results = np.array([np.mean(day) for day in days.values()])
    count = len(results)
    average = float(results.mean()) if count else 0.0
    judged = max((c for c in _CHECKPOINTS if c <= count), default=0)
    chance = 0.5
    if judged:
        seen = results[:judged]
        error = max(float(seen.std(ddof=1)) / math.sqrt(judged), 1e-9)
        chance = _chance_below(float(seen.mean()) / error)
    if not judged:
        verdict = f"too early to judge, {count} of {_CHECKPOINTS[0]} trading days"
    elif chance >= _CONVINCING:
        verdict = "convincing, a person may now decide whether it gets money"
    elif chance <= 1 - _CONVINCING:
        verdict = "it does not work and should be replaced by another idea"
    else:
        verdict = "undecided, it keeps working without pay"
    return {
        "trades": len(trades), "days": count, "average": average,
        "chance": chance, "verdict": verdict,
    }


def style(seats: np.ndarray, votes: np.ndarray) -> dict:
    """What the votes favour, in a few numbers that can be tracked."""
    return {
        "look": float(votes @ seats[:, LOOK]),
        "band": float(votes @ seats[:, BAND]),
        "fade_exit": float(votes[seats[:, EXIT] == 0].sum()),
        "average_exit": float(votes[seats[:, EXIT] == 1].sum()),
        "hold_exit": float(votes[seats[:, EXIT] == 2].sum()),
    }


def describe_shift(before: dict, after: dict) -> str:
    """How the council's style moved, or an empty text when it did not."""
    changes = []
    if after["look"] < before["look"] * 0.95:
        changes.append("looking at more recent days")
    elif after["look"] > before["look"] * 1.05:
        changes.append("looking further back")
    if after["band"] < before["band"] * 0.97:
        changes.append("acting on smaller breaks")
    elif after["band"] > before["band"] * 1.03:
        changes.append("waiting for bigger breaks")
    if after["hold_exit"] > before["hold_exit"] + 0.03:
        changes.append("holding winners to the close more often")
    elif after["hold_exit"] < before["hold_exit"] - 0.03:
        changes.append("taking profits earlier")
    return " and ".join(changes)


def explain_loss(trades: list, *, gap: float, calm: float) -> str:
    """The most likely reason a market lost money, from the facts at hand.

    gap is the opening gap in normal days. calm compares the market's normal
    day with its past year, where 1 is ordinary and less is quieter. They
    describe the day and do not change what is risked: an earlier design
    that sized trades by such facts failed its test on unseen years.
    """
    sides = {trade["side"] for trade in trades}
    if len(trades) > 1 and len(sides) > 1:
        return "price broke out both ways, so there was no real trend that day"
    if any(trade["close_reason"] == "stop" for trade in trades):
        return "the breakout failed and price ran back to the stop"
    if gap >= _BIG_GAP:
        return "the day opened with a big gap, so the move was mostly over"
    if calm <= _CALM:
        return "the market has been quiet, so there was little to catch"
    return "the breakout faded, which is the normal cost of this method"


def _money(amount: float, currency: str) -> str:
    return f"{amount:+,.2f} {currency}"


def _of_risk(result: float, sign: str = "+") -> str:
    """A result in R, for people who have never heard of R."""
    return f"{result:{sign}.0%} of what a trade risks"


def _count(trades: int) -> str:
    return f"{trades} {'trade' if trades == 1 else 'trades'}"


def _market_result(trades: list, currency: str) -> str:
    """One market's day: 1 trade lost 102.11 CAD, 37% of what a trade risks"""
    profit = sum(trade["profit"] or 0.0 for trade in trades)
    share = sum(trade["result_r"] or 0.0 for trade in trades)
    way = "gained" if profit > 0 else "lost"
    return (
        f"{_count(len(trades))} {way} {abs(profit):,.2f} {currency},"
        f" {_of_risk(abs(share), '')}"
    )


def _join(names: list) -> str:
    """a, b and c"""
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def write_review(
    *, day, names, trades, replayed, weather, before, after,
    newcomers, verdict: Verdict, edge, apprentices: dict, currency: str,
    drawdown: float, mode: str,
) -> tuple:
    """Write the evening review. Returns (story, facts).

    names       market key to plain name
    trades      today's finished trades from the journal
    replayed    market key to the replayed result in R, today only
    weather     market key to today's gap and calm, see explain_loss
    before      this morning's plan rows, by market key
    after       the next day's plan rows, by market key
    newcomers   market key to seats born tonight
    edge        what judge_edge says about the last two years
    apprentices what each idea on trial does, and what judge_apprentice
                says about it
    """
    lines, facts = [], {}
    profit = sum(trade["profit"] or 0.0 for trade in trades)
    by_market = {}
    for trade in trades:
        by_market.setdefault(trade["market"], []).append(trade)

    lines.append("What happened")
    paper = " on paper, without real orders" if mode == "watch" else ""
    if not trades:
        lines.append("I made no trades today.")
    else:
        lines.append(
            f"I made {_count(len(trades))}{paper}, for a result of"
            f" {_money(profit, currency)}."
        )
    for key, mine in sorted(by_market.items()):
        lines.append(f"{names[key]}: {_market_result(mine, currency)}.")

    lines.append("")
    lines.append("Did I trade the way I was tested?")
    gaps = {}
    for key in sorted(set(by_market) | {k for k, r in replayed.items() if r}):
        if not (before.get(key) or {}).get("risk"):
            continue
        real = sum(trade["result_r"] or 0.0 for trade in by_market.get(key, []))
        gaps[key] = real - replayed.get(key, 0.0)
        if key not in by_market:
            lines.append(
                f"{names[key]}: I missed a trade the replay made"
                f" ({_of_risk(replayed[key])})."
            )
        elif abs(gaps[key]) >= 0.1:
            way = "better" if gaps[key] > 0 else "worse"
            lines.append(
                f"{names[key]}: {way} than the replay by"
                f" {_of_risk(abs(gaps[key]), '')}."
            )
    lines.append(
        f"Over {verdict.trades} comparisons with the replay the average"
        f" difference is {_of_risk(verdict.average_gap)}: {verdict.reason}."
        if verdict.trades
        else "There is nothing to compare yet."
    )

    losers = {
        key: mine
        for key, mine in by_market.items()
        if sum(trade["result_r"] or 0.0 for trade in mine) < 0
    }
    lines.append("")
    lines.append("What did I get wrong?")
    if not losers:
        lines.append("No market lost money today.")
    for key, mine in sorted(losers.items()):
        facts_today = weather.get(key) or {"gap": 0.0, "calm": 1.0}
        reason = explain_loss(mine, **facts_today)
        lines.append(f"{names[key]}: {reason}.")

    lines.append("")
    lines.append("Is my edge still alive?")
    lines.append(edge.words if edge else "There are too few years to say.")

    lines.append("")
    lines.append("What do I believe now?")
    moved = []
    for key, row in after.items():
        was = (before.get(key) or {}).get("trust", 0.0)
        if abs(row["trust"] - was) >= _WORTH_MENTIONING:
            way = "more" if row["trust"] > was else "less"
            moved.append(
                f"{names[key]}: I trust it {way}, {was:.0%} to {row['trust']:.0%}."
            )
        shift = describe_shift(
            (before.get(key) or {}).get("style") or row["style"], row["style"]
        )
        if shift and row["trust"] > 0:
            moved.append(f"{names[key]}: the votes are {shift}.")
    lines += moved or ["Nothing today was strong enough to change my mind."]

    lines.append("")
    lines.append("What happens next?")
    funded = [key for key, row in after.items() if row["risk"] > 0]
    funded.sort(key=lambda key: -after[key]["risk"])
    for key, seats in newcomers.items():
        lines.append(
            f"{names[key]}: {len(seats)} newly invented seats join. One of"
            f" them {describe(seats[0])}."
        )
    if verdict.brake < 1:
        lines.append(f"I am braking: {verdict.reason}.")
    lines.append(
        "On the next trading day I may trade"
        f" {_join([names[key] for key in funded])}."
        if funded
        else "No market has earned any money to trade with."
    )
    lines.append(
        f"The account is {drawdown:.1%} below its highest value."
        " New trades stop at 10%."
    )

    lines.append("")
    lines.append("How are my apprentices doing?")
    for idea, judged in apprentices.items():
        lines.append(
            f"{idea}. After {_count(judged['trades'])} its average day brought"
            f" {_of_risk(judged['average'])}: {judged['verdict']}."
            if judged["trades"]
            else f"{idea}. It has not finished a trade yet."
        )

    facts.update(
        profit=profit,
        trades=len(trades),
        gaps=gaps,
        brake=verdict.brake,
        average_gap=verdict.average_gap,
        edge_chance=edge.chance if edge else None,
        drawdown=drawdown,
        funded=funded,
        mode=mode,
    )
    return "\n".join(lines), facts
