"""The second apprentice at work: bets against the month, on paper only.

The first apprentice has to watch every close. This one does its work in
the evening. It replays its rule on the stored prices, and whatever is new
since the last evening goes into the journal. So it makes the same trades
whether the computer was on at the time or not, and what was tested is what
it does. Like the first one it has no broker and could not place an order.

The idea on trial is in execution/council/month_end.py.
"""

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from execution.council import month_end
from execution.council.critic import judge_apprentice
from execution.council.history import FIRST_DAY
from execution.council.replay import pack
from market_data.ten_year_yield import read_yields

MODE = "month_end"
STAKE = 0.0015   # share of the account it pretends to risk per market at most
_LOOK_BACK = timedelta(days=800)  # enough to learn what is usual


def verdict(journal) -> dict:
    """What the judge says about the trial so far."""
    return judge_apprentice(journal.finished(MODE), full_risk=STAKE)


def month_ends(journal) -> list:
    """The trial in one row per month, the latest first.

    Forty small trades a month are more than anybody wants to read. bought
    and sold count the markets by their first trade of the month. ended stays
    empty until the last look was traded and nothing is open any more.
    """
    months = {}
    for trade in journal.finished(MODE) + journal.open_trades(MODE):
        months.setdefault(trade["day"][:7], []).append(trade)
    rows = []
    for month, trades in sorted(months.items(), reverse=True):
        trades.sort(key=lambda trade: trade["opened"])
        first = {}
        for trade in trades:
            first.setdefault(trade["market"], trade)
        last_day = month_end.turn(month)[-2].date().isoformat()
        over = trades[-1]["day"] == last_day and all(trade["closed"] for trade in trades)
        rows.append(
            {
                "month": month,
                "began": trades[0]["opened"],
                "ended": max(trade["closed"] for trade in trades) if over else None,
                "days": len({trade["day"] for trade in trades}),
                "bought": sum(trade["side"] > 0 for trade in first.values()),
                "sold": sum(trade["side"] < 0 for trade in first.values()),
                "lead": float(
                    np.mean([json.loads(t["why"])["lead"] for t in first.values()])
                ),
                "profit": sum(trade["profit"] or 0.0 for trade in trades),
            }
        )
    return rows


def past_record(settings, history, yields=read_yields) -> dict:
    """What the rule did at this stake on all stored prices, day by day.

    A trade counts on the day of the look that began it. The latest month is
    left out, because it may still be under way.
    """
    stored = [history.load(settings.market(key).instrument) for key in month_end.MARKETS]
    if not all(len(candles) for candles in stored):
        raise RuntimeError("there are no stored prices yet")
    known = yields(FIRST_DAY.date())
    found = []
    for candles in stored:
        trades = month_end.replay(candles, known)
        earned = STAKE * trades["size"] * trades.result_r
        found.append(earned.groupby(trades.day).sum())
    together = pd.concat(found, axis=1).sum(axis=1)
    this_month = known.index[-1].to_period("M").start_time
    days = month_end.sessions(together.index[0], this_month - pd.Timedelta(days=1))
    return pack(together.reindex(days).fillna(0.0))


class MonthEndApprentice:
    """All eight markets together pretend to risk 1.2% at most. The approved
    limit for everything that is open at one time is 1.5%."""

    def __init__(
        self, *, settings, journal, history, market_data, account,
        yields=read_yields, say=print,
    ):
        self.markets = [settings.market(key) for key in month_end.MARKETS]
        self.journal = journal
        self.history = history
        self.market_data = market_data
        self.account = account
        self.yields = yields
        self.say = say

    def catch_up(self, now: datetime) -> None:
        """Write down every trade that began or ended since the last evening."""
        hired = self._hired(now)
        yields = self.yields((now - _LOOK_BACK).date())
        known = {
            trade["request_id"]: trade
            for trade in self.journal.finished(MODE) + self.journal.open_trades(MODE)
        }
        rates = None
        for market in self.markets:
            candles = self.history.load(market.instrument)
            candles = candles.take(
                candles.time >= (now - _LOOK_BACK).timestamp()
            )
            if not len(candles):
                continue
            trades = month_end.replay(candles, yields)
            for trade in trades[trades.opened >= hired.timestamp()].itertuples():
                name = f"{MODE}-{market.instrument}-{trade.opened}"
                row = known.get(name)
                if row is None:
                    if rates is None:
                        rates = self._rates()
                    row = self._open(name, market, trade, rates[market.currencies[1]])
                if row["closed"] is None and not pd.isna(trade.closed):
                    self._close(row, trade)

    def _hired(self, now: datetime) -> datetime:
        """The trial counts only what happens after its first evening."""
        first = self.journal.fact("month_end_hired")
        if first is None:
            self.journal.set_fact("month_end_hired", now)
            return now
        return datetime.fromisoformat(first)

    def _rates(self) -> dict:
        """What one unit of each currency is worth in the account's own."""
        return self.market_data.prices([m.instrument for m in self.markets])[1]

    def _open(self, name: str, market, trade, rate: float) -> dict:
        risked = self.account.snapshot().nav * STAKE * trade.size
        loss_per_unit = abs(trade.open_price - trade.stop_price) * rate
        row = dict(
            mode=MODE, market=market.key, pair=market.pair, day=trade.day.date(),
            side=trade.side, units=round(risked / loss_per_unit, 3),
            opened=datetime.fromtimestamp(trade.opened, timezone.utc),
            asked_price=trade.open_price, open_price=trade.open_price,
            stop_price=trade.stop_price, risk_fraction=STAKE * trade.size,
            risk_amount=risked, request_id=name, broker_trade_id="",
            why={"lead": trade.lead, "loss_per_unit": loss_per_unit},
        )
        number = self.journal.open_trade(**row)
        word = "bought" if trade.side > 0 else "sold"
        self.say(f"month end apprentice {word} {market.name} on paper")
        return {**row, "id": number, "closed": None}

    def _close(self, row: dict, trade) -> None:
        self.journal.close_trade(
            row["id"], closed=datetime.fromtimestamp(trade.closed, timezone.utc),
            close_price=trade.close_price, profit=trade.result_r * row["risk_amount"],
            result_r=trade.result_r, close_reason=trade.reason,
        )
        self.say(f"month end apprentice closed {row['pair']}: {trade.result_r:+.2f} R")
