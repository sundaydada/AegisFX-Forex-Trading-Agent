import http.client
import urllib.error
import urllib.request
import json
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from numbers import Real
from typing import Dict, List
from brokers.broker_interface import AccountSnapshot, BrokerInterface
from brokers.broker_health import BrokerHealthMonitor
from execution.instrument_rules import is_exact_size, size_text

# How an answer breaks off: silence, a cut connection or half a reply. Python
# turns only a connection that cannot be made into a URLError. It passes these
# on as they are. TimeoutError and the connection errors are OSErrors.
BROKEN_ANSWERS = (
    OSError,
    http.client.BadStatusLine,
    http.client.IncompleteRead,
)


class OutcomeUnknown(RuntimeError):
    """The request went out, but no clear answer came back.

    OANDA may have acted on it all the same. An order may have been filled
    and a trade may have been closed, so neither may be called refused.
    """


def _parse_account_number(
    field_name: str,
    value,
    *,
    strictly_positive: bool,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, Real)):
        raise ValueError(f"account field {field_name!r} must be numeric")

    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"account field {field_name!r} must be numeric"
        ) from exc

    if not math.isfinite(parsed):
        raise ValueError(f"account field {field_name!r} must be finite")
    if strictly_positive and parsed <= 0.0:
        raise ValueError(f"account field {field_name!r} must be greater than zero")
    if not strictly_positive and parsed < 0.0:
        raise ValueError(f"account field {field_name!r} must not be negative")
    return parsed


def _normalize_repo_pair(pair) -> str:
    if not isinstance(pair, str):
        raise ValueError("currency pair must be a BASE/QUOTE string")

    normalized = pair.upper()
    base, separator, quote = normalized.partition("/")
    if separator != "/" or len(base) != 3 or len(quote) != 3:
        raise ValueError(
            f"currency pair {pair!r} must be exactly BASE/QUOTE"
        )
    if not (base.isalpha() and quote.isalpha()):
        raise ValueError(
            f"currency pair {pair!r} must use three-letter currencies"
        )
    return normalized


def _parse_quote_price(field_name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, Real)):
        raise ValueError(f"quote field {field_name!r} must be numeric")

    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"quote field {field_name!r} must be numeric"
        ) from exc

    if not math.isfinite(parsed):
        raise ValueError(f"quote field {field_name!r} must be finite")
    if parsed <= 0.0:
        raise ValueError(
            f"quote field {field_name!r} must be greater than zero"
        )
    return parsed


def _top_of_book(field_name: str, levels):
    """Best price of one side of the book; OANDA lists the best first."""
    if (
        not isinstance(levels, list)
        or not levels
        or not isinstance(levels[0], Mapping)
    ):
        raise ValueError(
            f"quote field {field_name!r} must be a nonempty price list"
        )
    return _parse_quote_price(field_name, levels[0].get("price"))


def _parse_quote_time(value) -> datetime:
    if not isinstance(value, str):
        raise ValueError("quote field 'time' must be an RFC3339 string")

    # Accept "...Z" (UTC zulu) as well as "+00:00"
    normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            "quote field 'time' is not a valid RFC3339 timestamp"
        ) from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("quote field 'time' must be timezone-aware")
    return parsed.astimezone(timezone.utc)


class OandaBroker(BrokerInterface):
    """
    OANDA broker implementation.
    Conforms to BrokerInterface contract.
    """

    def __init__(self, api_key: str, account_id: str, base_url: str, health: BrokerHealthMonitor = None):
        self._api_key = api_key
        self._account_id = account_id
        self._base_url = base_url
        self.base_url = base_url
        self.health = health or BrokerHealthMonitor()

    def _make_request(self, endpoint: str, method: str = "GET", body: Dict = None) -> Dict:
        url = f"{self._base_url}/v3/accounts/{self._account_id}{endpoint}"

        req = urllib.request.Request(url, method=method)
        req.add_header("Authorization", f"Bearer {self._api_key}")
        req.add_header("Content-Type", "application/json")

        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")

        try:
            with urllib.request.urlopen(req, data, timeout=10) as response:
                answer = response.read()
        except urllib.error.HTTPError as e:
            try:
                error_body = e.read().decode("utf-8") if e.fp else ""
            except (*BROKEN_ANSWERS, ValueError):
                error_body = "(the text of the error did not arrive)"
            self.health.report_failure(f"API error {e.code}: {error_body}")
            # From 500 on this is no refusal. A server failed or gave up
            # waiting, and the request may still have been carried out.
            error = OutcomeUnknown if e.code >= 500 else RuntimeError
            raise error(
                f"OANDA API error {e.code}: {error_body}"
            )
        except urllib.error.URLError as e:
            # No connection, or it broke while sending. Either way OANDA
            # never got a whole request, so it cannot have acted on it.
            self.health.report_failure(f"Connection error: {str(e.reason)}")
            raise RuntimeError(
                f"OANDA connection error: {str(e.reason)}"
            )
        except BROKEN_ANSWERS as e:
            self.health.report_failure(f"No answer: {str(e)}")
            raise OutcomeUnknown(f"OANDA did not answer: {str(e)}")

        try:
            result = json.loads(answer.decode("utf-8"))
        except ValueError as e:
            self.health.report_failure(f"Unreadable answer: {str(e)}")
            raise OutcomeUnknown(f"OANDA's answer cannot be read: {str(e)}")
        self.health.report_success()
        return result

    @staticmethod
    def _normalize_oanda_units(units) -> Dict:
        """
        Convert an upstream fractional/float position size into a
        broker-valid OANDA integer unit count.

        OANDA's v20 FX endpoint requires:
            - units is an integer (sign-bearing string)
            - units != 0 (zero rejects as UNITS_INVALID)

        This helper:
            - rounds to the nearest integer using round-half-away-from-zero
              (so 0.5 -> 1 and -0.5 -> -1, matching trading-desk convention,
              and avoiding Python's default round-half-to-even which would
              turn 0.5 into 0 — re-introducing the original bug)
            - preserves sign (positive = Long-side, negative = Short-side)
            - rejects pre-flight when the rounded value is 0 — i.e. when
              the requested size is too small to express as a tradeable
              FX unit on OANDA

        Returns:
            {
                "ok": True,
                "value": int,            # broker-valid signed integer
            }
            or
            {
                "ok": False,
                "reason": str,           # human-readable rejection message
                "value": 0,
            }
        """
        try:
            numeric = float(units)
        except (TypeError, ValueError):
            return {
                "ok": False,
                "value": 0,
                "reason": f"Order size {units!r} is not a number",
            }

        # Round half AWAY from zero (so 0.5 -> 1, -0.5 -> -1).
        # math.floor(|x| + 0.5) gives ASTM-style commercial rounding;
        # we re-apply the original sign afterward.
        import math
        sign = -1 if numeric < 0 else 1
        rounded = sign * int(math.floor(abs(numeric) + 0.5))
        if rounded == 0:
            return {
                "ok": False,
                "value": 0,
                "reason": (
                    f"Order size {numeric} rounds to 0 units "
                    f"(below OANDA minimum tradeable size of 1 unit)"
                ),
            }
        return {"ok": True, "value": rounded}

    @staticmethod
    def _unknown_order(why) -> Dict:
        return {
            "execution_status": "Unknown",
            "reason": (
                "OANDA gave no clear answer to this order, so it may have"
                " been filled. Look at the open trades at OANDA before doing"
                f" anything else. ({str(why)[:200]})"
            ),
        }

    @staticmethod
    def _unknown_close(why) -> Dict:
        return {
            "status": "UNKNOWN",
            "reason": (
                "OANDA gave no clear answer to this close, so the trade may"
                " already be closed. Look at the open trades at OANDA before"
                f" doing anything else. ({str(why)[:200]})"
            ),
        }

    def place_order(self, order: Dict) -> Dict:
        """Send one market order with its protective stop.

        execution_status is "Filled", "Rejected" if the order was certainly
        not carried out, or "Unknown" if it may have been. An order is
        never sent a second time here.
        """
        required_fields = [
            "currency_pair",
            "direction",
            "position_size",
            "stop_loss_price",
        ]
        for field in required_fields:
            if field not in order:
                return {
                    "execution_status": "Rejected",
                    "reason": f"Missing required field: {field}",
                }

        direction = order["direction"]
        if direction not in ("Long", "Short"):
            return {
                "execution_status": "Rejected",
                "reason": "Direction must be exactly 'Long' or 'Short'",
            }

        position_size = order["position_size"]
        units_precision = order.get("units_precision", 0)
        if not is_exact_size(position_size, units_precision):
            return {
                "execution_status": "Rejected",
                "reason": "Position size must be an exact positive integer"
                if units_precision == 0
                else "Position size must be a positive number of size steps",
            }

        stop_loss_price = order["stop_loss_price"]
        if isinstance(stop_loss_price, bool) or not isinstance(
            stop_loss_price,
            Real,
        ):
            return {
                "execution_status": "Rejected",
                "reason": "Stop-loss price must be a finite positive number",
            }

        try:
            parsed_stop_loss = float(stop_loss_price)
        except (TypeError, ValueError, OverflowError):
            return {
                "execution_status": "Rejected",
                "reason": "Stop-loss price must be a finite positive number",
            }

        if not math.isfinite(parsed_stop_loss) or parsed_stop_loss <= 0.0:
            return {
                "execution_status": "Rejected",
                "reason": "Stop-loss price must be a finite positive number",
            }

        instrument = order["currency_pair"].replace("/", "_")
        signed_units = size_text(
            position_size if direction == "Long" else -position_size,
            units_precision,
        )

        payload = {
            "order": {
                "type": "MARKET",
                "instrument": instrument,
                "units": signed_units,
                "timeInForce": "FOK",
                "positionFill": "DEFAULT",
                "stopLossOnFill": {
                    "price": str(stop_loss_price),
                },
            }
        }

        # Optional broker-side take profit. The protective stop above is
        # unconditional; an absent or invalid target simply omits this
        # block and never affects the stop.
        take_profit_price = order.get("take_profit_price")
        if (
            not isinstance(take_profit_price, bool)
            and isinstance(take_profit_price, Real)
            and math.isfinite(float(take_profit_price))
            and float(take_profit_price) > 0.0
        ):
            payload["order"]["takeProfitOnFill"] = {
                "price": str(take_profit_price),
            }

        try:
            data = self._make_request("/orders", method="POST", body=payload)
        except OutcomeUnknown as e:
            return self._unknown_order(e)
        except RuntimeError as e:
            return {
                "execution_status": "Rejected",
                "reason": f"Order API error: {str(e)}",
            }

        if "orderRejectTransaction" in data:
            reject = data["orderRejectTransaction"]
            return {
                "execution_status": "Rejected",
                "reason": reject.get("rejectReason", "Order rejected by broker"),
            }

        if "orderCancelTransaction" in data:
            cancel = data["orderCancelTransaction"]
            return {
                "execution_status": "Rejected",
                "reason": cancel.get("reason", "Order cancelled by broker"),
            }

        fill = data.get("orderFillTransaction")
        if not fill:
            return self._unknown_order(
                "Malformed response: missing orderFillTransaction"
            )

        try:
            return {
                "execution_status": "Filled",
                "broker_order_id": fill.get("id", ""),
                "broker_trade_id": (
                    (fill.get("tradeOpened") or {}).get("tradeID", "")
                ),
                "currency_pair": order["currency_pair"],
                "direction": order["direction"],
                "units": abs(float(fill.get("units", 0))),
                "fill_price": float(fill.get("price", 0)),
                "timestamp": fill.get("time", ""),
            }
        except (ValueError, TypeError) as e:
            return self._unknown_order(f"Failed to parse fill data: {str(e)}")

    def get_open_positions(self) -> List:
        try:
            data = self._make_request("/openPositions")
        except RuntimeError as e:
            raise RuntimeError(f"Failed to get open positions: {str(e)}")

        positions_data = data.get("positions")
        if positions_data is None:
            raise RuntimeError(
                "Malformed response: missing 'positions' field"
            )

        positions = []
        for pos in positions_data:
            instrument = pos.get("instrument", "")
            long_units = float(pos.get("long", {}).get("units", 0))
            short_units = float(pos.get("short", {}).get("units", 0))

            if long_units != 0:
                positions.append({
                    "currency_pair": instrument.replace("_", "/"),
                    "direction": "Long",
                    "units": long_units,
                    "unrealized_pl": float(pos.get("long", {}).get("unrealizedPL", 0)),
                    "average_price": float(pos.get("long", {}).get("averagePrice", 0)),
                })

            if short_units != 0:
                positions.append({
                    "currency_pair": instrument.replace("_", "/"),
                    "direction": "Short",
                    "units": abs(short_units),
                    "unrealized_pl": float(pos.get("short", {}).get("unrealizedPL", 0)),
                    "average_price": float(pos.get("short", {}).get("averagePrice", 0)),
                })

        return positions

    def get_open_trades(self) -> List:
        """Every open trade with its own id. Reads only."""
        data = self._make_request("/openTrades")
        trades = data.get("trades")
        if not isinstance(trades, list):
            raise RuntimeError("Malformed response: missing 'trades' field")
        return [
            {
                "broker_trade_id": str(trade["id"]),
                "currency_pair": trade["instrument"].replace("_", "/"),
                "direction": (
                    "Long" if float(trade["currentUnits"]) > 0 else "Short"
                ),
                "units": abs(float(trade["currentUnits"])),
                "open_price": float(trade["price"]),
                "open_time": trade["openTime"],
            }
            for trade in trades
        ]

    def get_account_snapshot(self) -> AccountSnapshot:
        data = self._make_request("/summary", "GET", None)
        if not isinstance(data, Mapping):
            raise ValueError("Account summary response must be a mapping")

        account = data.get("account")
        if not isinstance(account, Mapping):
            raise ValueError("Account summary must contain an account mapping")

        required_fields = ("NAV", "balance", "currency", "marginAvailable")
        missing_fields = [field for field in required_fields if field not in account]
        if missing_fields:
            raise ValueError(
                f"Account summary missing required field: {missing_fields[0]}"
            )

        nav = _parse_account_number(
            "NAV",
            account["NAV"],
            strictly_positive=True,
        )
        balance = _parse_account_number(
            "balance",
            account["balance"],
            strictly_positive=False,
        )
        margin_available = _parse_account_number(
            "marginAvailable",
            account["marginAvailable"],
            strictly_positive=False,
        )

        raw_currency = account["currency"]
        if not isinstance(raw_currency, str):
            raise ValueError("account field 'currency' must be a string")
        currency = raw_currency.strip().upper()
        if not currency:
            raise ValueError("account field 'currency' must not be empty")

        return AccountSnapshot(
            nav=nav,
            balance=balance,
            currency=currency,
            margin_available=margin_available,
        )

    def get_quote(self, pair: str) -> Dict:
        """
        Fetch the best tradeable bid/ask for a repo-format pair.

        Uses the top of the book, where a market order fills. The
        closeoutBid/closeoutAsk fields are wider valuation prices and
        put stops and targets about 3 pips away from the real entry.

        Args:
            pair: Currency pair in repository format, e.g. "EUR/USD"

        Returns:
            {
                "currency_pair": "EUR/USD",
                "bid": float,
                "ask": float,
                "timestamp": timezone-aware UTC datetime,
            }

        Raises ValueError on malformed quote evidence. Transport
        failures from the OANDA API propagate as RuntimeError.
        """
        normalized_pair = _normalize_repo_pair(pair)
        instrument = normalized_pair.replace("/", "_")

        data = self._make_request(
            f"/pricing?instruments={instrument}",
            "GET",
            None,
        )

        if not isinstance(data, Mapping):
            raise ValueError("quote response must be a mapping")

        prices = data.get("prices")
        if not isinstance(prices, list) or not prices:
            raise ValueError(
                "quote response must contain a nonempty 'prices' list"
            )

        entry = prices[0]
        if not isinstance(entry, Mapping):
            raise ValueError("quote price entry must be a mapping")

        entry_instrument = entry.get("instrument")
        if entry_instrument != instrument:
            raise ValueError(
                f"quote instrument mismatch: expected {instrument},"
                f" got {entry_instrument!r}"
            )

        if entry.get("tradeable") is False:
            raise ValueError(f"quote for {instrument} is not tradeable")

        bid = _top_of_book("bids", entry.get("bids"))
        ask = _top_of_book("asks", entry.get("asks"))
        if ask < bid:
            raise ValueError(
                "quote ask must not be below bid"
            )

        timestamp = _parse_quote_time(entry.get("time"))

        return {
            "currency_pair": normalized_pair,
            "bid": bid,
            "ask": ask,
            "timestamp": timestamp,
        }

    def get_account_balance(self) -> float:
        try:
            data = self._make_request("/summary")
        except RuntimeError as e:
            raise RuntimeError(f"Failed to get account balance: {str(e)}")

        account = data.get("account")
        if not account:
            raise RuntimeError(
                "Malformed response: missing 'account' field"
            )

        balance = account.get("balance")
        if balance is None:
            raise RuntimeError(
                "Malformed response: missing 'balance' field"
            )

        try:
            return float(balance)
        except (ValueError, TypeError) as e:
            raise RuntimeError(
                f"Failed to parse balance value: {str(e)}"
            )

    def get_order_status(self, request_id: str) -> Dict:
        """
        Look up a transaction by broker_order_id.
        request_id here is expected to be the broker_order_id
        stored in the trade record from place_order().
        """

        try:
            data = self._make_request(f"/transactions/{request_id}")
        except OutcomeUnknown as e:
            return {
                "execution_status": "Unknown",
                "error_message": str(e),
            }
        except RuntimeError as e:
            error_msg = str(e)
            if "404" in error_msg:
                return {
                    "execution_status": "NOT_FOUND",
                }
            return {
                "execution_status": "ERROR",
                "error_message": error_msg,
            }

        transaction = data.get("transaction")
        if not transaction:
            return {
                "execution_status": "NOT_FOUND",
            }

        tx_type = transaction.get("type", "")

        if tx_type == "ORDER_FILL":
            return {
                "execution_status": "Filled",
                "broker_order_id": transaction.get("id", ""),
                "details": {
                    "instrument": transaction.get("instrument", ""),
                    "units": transaction.get("units", ""),
                    "price": transaction.get("price", ""),
                    "time": transaction.get("time", ""),
                    "pl": transaction.get("pl", ""),
                },
            }

        if tx_type in ("ORDER_CANCEL", "ORDER_CLIENT_EXTENSIONS_MODIFY"):
            return {
                "execution_status": "Cancelled",
                "broker_order_id": transaction.get("id", ""),
                "details": {
                    "reason": transaction.get("reason", ""),
                    "time": transaction.get("time", ""),
                },
            }

        return {
            "execution_status": "Rejected",
            "broker_order_id": transaction.get("id", ""),
            "details": {
                "type": tx_type,
                "reason": transaction.get("rejectReason", transaction.get("reason", "")),
                "time": transaction.get("time", ""),
            },
        }

    def _closed_trade_from_transactions(
        self, trade_id: str, currency_pair: str = "USD/CAD"
    ) -> Dict:
        """Rebuild one CLOSED trade from read-only transaction history.

        Reached only when /trades/{id} answers 404 NO_SUCH_TRADE. It
        requires exactly one ORDER_FILL whose tradesClosed names this
        exact trade id on the expected pair, USD/CAD unless the caller
        names another, with a usable close price, close time, and
        realized P/L. Missing, ambiguous, malformed, or other-pair
        evidence fails closed rather than guessing.
        """

        try:
            since_id = int(str(trade_id).strip()) - 1
        except (TypeError, ValueError):
            return {
                "lookup_status": "MALFORMED",
                "reason": "trade_id is not a numeric OANDA trade id",
            }

        if since_id < 0:
            return {
                "lookup_status": "MALFORMED",
                "reason": "trade_id is not a usable OANDA trade id",
            }

        try:
            history = self._make_request(
                f"/transactions/sinceid?id={since_id}"
            )
        except RuntimeError as exc:
            return {"lookup_status": "ERROR", "reason": str(exc)}

        transactions = history.get("transactions")
        if not isinstance(transactions, list):
            return {
                "lookup_status": "MALFORMED",
                "reason": "transaction history was not a list",
            }

        wanted = str(trade_id)
        closing = []
        opening = None

        for transaction in transactions:
            if (
                not isinstance(transaction, dict)
                or transaction.get("type") != "ORDER_FILL"
            ):
                continue

            opened = transaction.get("tradeOpened") or {}
            if str(opened.get("tradeID", "")) == wanted:
                opening = transaction

            for closed in transaction.get("tradesClosed") or []:
                if (
                    isinstance(closed, dict)
                    and str(closed.get("tradeID", "")) == wanted
                ):
                    closing.append((transaction, closed))

        if not closing:
            return {
                "lookup_status": "NOT_FOUND",
                "reason": (
                    "no closing transaction names trade"
                    f" {wanted}; nothing was reconstructed"
                ),
            }

        if len(closing) > 1:
            return {
                "lookup_status": "MALFORMED",
                "reason": (
                    f"{len(closing)} closing transactions name trade"
                    f" {wanted}; the evidence is ambiguous"
                ),
            }

        transaction, closed = closing[0]

        if transaction.get("instrument") != currency_pair.replace("/", "_"):
            return {
                "lookup_status": "MALFORMED",
                "reason": (
                    f"the closing transaction is not {currency_pair}:"
                    f" {transaction.get('instrument')!r}"
                ),
            }

        close_time = transaction.get("time")
        try:
            average_close_price = float(closed["price"])
            realized_pl = float(closed["realizedPL"])
        except (KeyError, TypeError, ValueError):
            return {
                "lookup_status": "MALFORMED",
                "reason": (
                    "the closing transaction lacks a usable price or"
                    " realized P/L"
                ),
            }

        if not isinstance(close_time, str) or not close_time.strip():
            return {
                "lookup_status": "MALFORMED",
                "reason": "the closing transaction lacks a close time",
            }

        # Opening evidence enriches the ledger when present, and stays
        # absent rather than invented when it is not.
        open_price = None
        open_time = ""
        initial_units = None
        if opening is not None:
            try:
                open_price = float(opening["price"])
                initial_units = float(
                    (opening.get("tradeOpened") or {})["units"]
                )
                open_time = opening.get("time") or ""
            except (KeyError, TypeError, ValueError):
                open_price = None
                initial_units = None
                open_time = ""

        return {
            "lookup_status": "FOUND",
            "broker_trade_id": wanted,
            "currency_pair": currency_pair,
            "state": "CLOSED",
            "open_price": open_price,
            "open_time": open_time,
            "initial_units": initial_units,
            "current_units": 0.0,
            "realized_pl": realized_pl,
            "average_close_price": average_close_price,
            "close_time": close_time,
            "closing_transaction_ids": [str(transaction.get("id", ""))],
        }

    def get_trade_details(
        self, trade_id: str, currency_pair: str = "USD/CAD"
    ) -> Dict:
        """Look up and normalize one OANDA Trade by its Trade ID.

        currency_pair is only used when the trade has to be rebuilt from
        the transaction history.
        """

        if not isinstance(trade_id, str) or not trade_id.strip():
            return {
                "lookup_status": "INVALID_REQUEST",
                "reason": "trade_id must be a non-empty string",
            }

        try:
            data = self._make_request(f"/trades/{trade_id}")
        except RuntimeError as exc:
            message = str(exc)
            # A closed trade can disappear from /trades/{id}. Only that
            # exact signal earns a transaction-history reconstruction;
            # every other error fails closed.
            if "404" in message and "NO_SUCH_TRADE" in message:
                return self._closed_trade_from_transactions(
                    trade_id, currency_pair
                )
            return {
                "lookup_status": "ERROR",
                "reason": message,
            }

        trade = data["trade"]

        state = trade["state"]

        # OANDA omits close fields while a Trade is not yet CLOSED.
        # Genuine close evidence remains mandatory for CLOSED Trades:
        # a missing close price must fail rather than default, because
        # a defaulted price is unusable evidence that still looks real.
        # The allowed states are listed explicitly so an unknown future
        # state does not silently receive non-closed defaults.
        if state in {"OPEN", "CLOSE_WHEN_TRADEABLE"}:
            average_close_price = None
            close_time = ""
            closing_transaction_ids = []
        else:
            average_close_price = float(trade["averageClosePrice"])
            close_time = trade["closeTime"]
            closing_transaction_ids = list(
                trade["closingTransactionIDs"]
            )

        return {
            "lookup_status": "FOUND",
            "broker_trade_id": trade["id"],
            "currency_pair": trade["instrument"].replace("_", "/"),
            "state": state,
            "open_price": float(trade["price"]),
            "open_time": trade["openTime"],
            "initial_units": float(trade["initialUnits"]),
            "current_units": float(trade["currentUnits"]),
            "realized_pl": float(trade["realizedPL"]),
            "average_close_price": average_close_price,
            "close_time": close_time,
            "closing_transaction_ids": closing_transaction_ids,
        }

    def close_position(
        self,
        currency_pair: str,
        units: float,
        direction: str,
        units_precision: int = 0,
    ) -> Dict:
        """
        Close a position by sending the opposite market order.
        Long → send Short. Short → send Long.

        status is "SUCCESS", "FAILED" if this close was certainly not
        carried out, or "UNKNOWN" if it may have been. Sending it again is
        safe, because REDUCE_ONLY can never open a position.

        units_precision is only given for contracts that trade in parts
        of a unit. Without it, units are rounded to a whole number.
        """

        instrument = currency_pair.replace("/", "_")

        # Opposite direction to close
        if direction == "Long":
            close_units = -abs(units)
        else:
            close_units = abs(units)

        # Convert into OANDA-valid integer units. Reject pre-flight if
        # the rounded count is 0 (e.g. caller tried to close a position
        # that was never broker-valid in the first place).
        if units_precision:
            if not is_exact_size(abs(close_units), units_precision):
                return {
                    "status": "FAILED",
                    "reason": f"Cannot close {units!r} units exactly",
                }
            units_to_send = size_text(close_units, units_precision)
        else:
            normalized = OandaBroker._normalize_oanda_units(close_units)
            if not normalized["ok"]:
                return {
                    "status": "FAILED",
                    "reason": normalized["reason"],
                }
            units_to_send = str(normalized["value"])

        payload = {
            "order": {
                "type": "MARKET",
                "instrument": instrument,
                "units": units_to_send,
                "timeInForce": "FOK",
                "positionFill": "REDUCE_ONLY",
            }
        }

        try:
            data = self._make_request("/orders", method="POST", body=payload)
        except OutcomeUnknown as e:
            return self._unknown_close(e)
        except RuntimeError as e:
            return {
                "status": "FAILED",
                "reason": f"Broker API error: {str(e)}",
            }

        if "orderCancelTransaction" in data:
            cancel = data["orderCancelTransaction"]
            return {
                "status": "FAILED",
                "reason": cancel.get("reason", "Order cancelled by broker"),
            }

        if "orderRejectTransaction" in data:
            reject = data["orderRejectTransaction"]
            return {
                "status": "FAILED",
                "reason": reject.get("rejectReason", "Order rejected by broker"),
            }

        fill = data.get("orderFillTransaction")
        if not fill:
            return self._unknown_close(
                "Malformed response: missing orderFillTransaction"
            )

        return {
            "status": "SUCCESS",
            "close_price": float(fill.get("price", 0)),
            "units_closed": abs(float(fill.get("units", 0))),
            "timestamp": fill.get("time", ""),
        }
