"""Where the council's trades go.

PaperBook   pretends. It is given prices and nothing else, so it has no
            way to place an order.
PracticeBook sends real orders to the OANDA practice account, and only
            through the project's trade orchestrator, which checks every
            risk limit again before anything leaves this computer.

Both answer the same calls, so the worker does not care which it holds.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from execution import trading_control
from execution.daily_loss_gate import evaluate_daily_loss
from execution.instrument_rules import InstrumentRules

SIDE_WORDS = {1: "Long", -1: "Short"}
DAILY_LOSS_LIMIT = 0.02  # the approved limit, as in the trade orchestrator
CLOCKS_MAY_DIFFER = timedelta(minutes=1)  # this computer's and the broker's


@dataclass(frozen=True)
class Order:
    request_id: str
    pair: str
    side: int               # 1 buy, -1 sell
    units: float
    price: float            # price on the screen, not yet the fill
    stop_price: float
    loss_per_unit: float    # in the account's currency
    risk_fraction: float
    rules: InstrumentRules
    snapshot: object        # AccountSnapshot the size was based on


@dataclass(frozen=True)
class Fill:
    filled: bool
    price: float = 0.0
    moment: datetime = None
    trade_id: str = ""
    reason: str = ""


@dataclass(frozen=True)
class Exit:
    closed: bool
    price: float = 0.0
    moment: datetime = None
    profit: float = None    # in the account's currency, None if not known
    reason: str = ""


def result_at(trade: dict, price: float) -> float:
    """What a trade has made if it ends at this price, in the account's
    currency. trade is a row of the journal."""
    loss_per_unit = json.loads(trade["why"])["loss_per_unit"]
    distance = abs(trade["asked_price"] - trade["stop_price"])
    gain = trade["side"] * (price - trade["open_price"])
    return gain / distance * loss_per_unit * trade["units"]


def _moment(text) -> datetime:
    return datetime.fromisoformat(str(text)[:19]).replace(tzinfo=timezone.utc)


class PaperBook:
    mode = "watch"

    def __init__(self, *, stop_slippage: float, nav_when_day_began):
        self._slippage = stop_slippage
        self._nav_when_day_began = nav_when_day_began

    def why_blocked(self, open_trades: list) -> str:
        return ""

    def open(self, order: Order, now: datetime) -> Fill:
        today = evaluate_daily_loss(
            start_of_day_nav=self._nav_when_day_began(now),
            current_nav=order.snapshot.nav,
            limit_fraction=DAILY_LOSS_LIMIT,
        )
        if not today.new_exposure_allowed:
            return Fill(False, reason=today.reason)
        return Fill(True, price=order.price, moment=now)

    def undo(self, sent: dict, open_trades: list) -> str:
        return ""  # nothing was sent, so nothing can get lost

    def close(self, trade: dict, quote, rules, now: datetime) -> Exit:
        price = quote.bid if trade["side"] > 0 else quote.ask
        return Exit(True, price=price, moment=now)

    def find_exit(self, trade: dict, candles) -> Exit:
        """Did price touch the stop since the trade was opened?"""
        opened = datetime.fromisoformat(trade["opened"]).timestamp()
        later = candles.take(candles.time + 1800 > opened)
        stop, side = trade["stop_price"], trade["side"]
        touched = later.low <= stop if side > 0 else later.high >= stop
        # The half hour of the entry also holds prices from before it. The
        # council enters on the half hour, so the difference is seconds.
        if not touched.any():
            return Exit(False)
        when = later.time[touched.argmax()]
        return Exit(
            True,
            price=stop * (1 - side * self._slippage),
            moment=datetime.fromtimestamp(int(when), timezone.utc),
            reason="stop",
        )


class PracticeBook:
    mode = "practice"

    def __init__(self, *, broker, orchestrator, ledger):
        self._broker = broker
        self._orchestrator = orchestrator
        self._ledger = ledger

    def why_blocked(self, open_trades: list) -> str:
        """Why no new trade may be placed now, or an empty text.

        The project's rule: while broker and journal disagree, nothing new
        is opened.
        """
        if not trading_control.is_trading_enabled():
            return "trading is switched off by the operator"
        known = {trade["broker_trade_id"] for trade in open_trades}
        there = {
            trade["broker_trade_id"] for trade in self._broker.get_open_trades()
        }
        strangers = there - known
        if strangers:
            return "the broker shows a trade the council did not open"
        if known - there:
            return "a trade in the journal is no longer open at the broker"
        return ""

    def open(self, order: Order, now: datetime) -> Fill:
        proposal = {
            "currency_pair": order.pair,
            "direction": SIDE_WORDS[order.side],
            "approved_position_size": order.units,
            "stop_loss_price": order.stop_price,
            "nav": order.snapshot.nav,
            "account_currency": order.snapshot.currency,
            "risk_fraction": order.risk_fraction,
            "risk_budget_amount": order.snapshot.nav * order.risk_fraction,
            "loss_per_unit_at_stop": order.loss_per_unit,
            "account_snapshot": order.snapshot,
        }
        if order.rules.units_precision:
            proposal["units_precision"] = order.rules.units_precision
        answer = self._orchestrator.process_trade(
            self._ledger, order.request_id, proposal, 100.0
        )
        result = answer.get("execution_result") or {}
        if answer.get("approval_status") == "Approved":
            return Fill(
                True,
                price=result["fill_price"],
                moment=_moment(result["timestamp"]),
                trade_id=result["broker_trade_id"],
            )
        reason = result.get("reason") or result.get("error_message")
        return Fill(False, reason=reason or answer.get("reason") or "refused")

    def undo(self, sent: dict, open_trades: list) -> str:
        """Close the trade of an order that was sent but never written down.

        sent is what the worker noted before sending. If the broker shows a
        new trade that fits it and is not in the journal, it is that order.
        Returns what was done in words, or an empty text if there is no such
        trade. Raises while the broker cannot answer, so it is tried again.
        """
        known = {trade["broker_trade_id"] for trade in open_trades}
        side = SIDE_WORDS[sent["side"]]
        earliest = datetime.fromisoformat(sent["moment"]) - CLOCKS_MAY_DIFFER
        for trade in self._broker.get_open_trades():
            if (
                trade["broker_trade_id"] in known
                or trade["currency_pair"] != sent["pair"]
                or trade["direction"] != side
                or _moment(trade["open_time"]) < earliest
            ):
                continue
            result = self._broker.close_position(
                sent["pair"],
                trade["units"],
                side,
                units_precision=sent["units_precision"],
            )
            if result.get("status") != "SUCCESS":
                raise RuntimeError(
                    "an order without an answer was filled and cannot be"
                    f" closed yet: {result.get('reason')}"
                )
            self._ledger.close_trade(
                sent["request_id"],
                close_price=result["close_price"],
                exit_timestamp=_moment(result["timestamp"]).isoformat(),
            )
            return "an order without an answer had been filled and was closed"
        # Not open at the broker, so it must not stay open in the ledger.
        self._ledger.close_trade(sent["request_id"])
        return ""

    def close(self, trade: dict, quote, rules, now: datetime) -> Exit:
        units = trade["units"]
        result = self._broker.close_position(
            trade["pair"],
            units if rules.units_precision else int(units),
            SIDE_WORDS[trade["side"]],
            units_precision=rules.units_precision,
        )
        if result.get("status") == "UNKNOWN":
            # The close may have worked. Then the broker shows it closed.
            found = self.find_exit(trade, None)
            if found.closed:
                return found
        if result.get("status") != "SUCCESS":
            return Exit(False, reason=str(result.get("reason")))
        return self._settle(trade, result["close_price"], _moment(result["timestamp"]))

    def find_exit(self, trade: dict, candles) -> Exit:
        """Has the broker closed this trade, which means its stop was hit?"""
        details = self._broker.get_trade_details(
            trade["broker_trade_id"], currency_pair=trade["pair"]
        )
        if details.get("lookup_status") != "FOUND" or details["state"] != "CLOSED":
            return Exit(False)
        found = self._settle(
            trade,
            details["average_close_price"],
            _moment(details["close_time"]),
            profit=details["realized_pl"],
        )
        return Exit(True, found.price, found.moment, found.profit, "stop")

    def _settle(self, trade, price, moment, *, profit=None) -> Exit:
        self._ledger.close_trade(
            trade["request_id"],
            close_price=price,
            exit_timestamp=moment.isoformat(),
        )
        if profit is None:
            details = self._broker.get_trade_details(
                trade["broker_trade_id"], currency_pair=trade["pair"]
            )
            if details.get("lookup_status") == "FOUND":
                profit = details["realized_pl"]
        return Exit(True, price=price, moment=moment, profit=profit)
