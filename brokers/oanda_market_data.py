"""Read only access to OANDA: price history, live prices, size rules.

This class can only send GET requests. It has no method that could place,
change or close an order, so code that is given nothing else cannot trade.
"""

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from brokers.broker_interface import AccountSnapshot
from execution.instrument_rules import InstrumentRules

PRACTICE_BASE_URL = "https://api-fxpractice.oanda.com"
MOST_CANDLES = 5000
HALF_HOUR = "M30"  # OANDA's name for this candle size


@dataclass(frozen=True)
class LivePrice:
    instrument: str
    bid: float
    ask: float
    time: datetime
    tradeable: bool

    @property
    def middle(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> float:
        """Spread as a share of price."""
        return (self.ask - self.bid) / self.middle


def _utc(text: str) -> datetime:
    """OANDA times carry nine decimals, more than Python can read."""
    return datetime.fromisoformat(text[:19]).replace(tzinfo=timezone.utc)


def _price(value) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("OANDA sent a price that is not a positive number")
    return number


class OandaMarketData:
    def __init__(self, *, api_key: str, account_id: str, timeout=15):
        self._api_key = api_key
        self._account_id = account_id
        self._timeout = timeout
        self.base_url = PRACTICE_BASE_URL

    def _get(self, path: str, **query) -> dict:
        url = f"{self.base_url}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, method="GET")
        request.add_header("Authorization", f"Bearer {self._api_key}")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as reply:
                return json.loads(reply.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"OANDA answered {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"OANDA could not be reached: {exc}") from exc

    def account(self) -> AccountSnapshot:
        """Size of the account, read only."""
        found = self._get(f"/v3/accounts/{self._account_id}/summary")["account"]
        return AccountSnapshot(
            nav=_price(found["NAV"]),
            balance=_price(found["balance"]),
            currency=str(found["currency"]),
            margin_available=float(found["marginAvailable"]),
        )

    def candles(
        self, instrument: str, *, start: datetime, count: int = MOST_CANDLES,
        size: str = HALF_HOUR,
    ) -> list:
        """Candles from start on, oldest first.

        Each row is (seconds since 1970, open, high, low, close, spread,
        complete). Prices are middle prices and spread is a share of price.
        The last row can be the candle still in progress. The council only
        works with half hours. Finer sizes, such as M5, are for drawing.
        """
        reply = self._get(
            f"/v3/instruments/{instrument}/candles",
            granularity=size,
            price="MBA",
            count=min(count, MOST_CANDLES),
            **{"from": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        rows = []
        for item in reply["candles"]:
            middle = [_price(item["mid"][name]) for name in "ohlc"]
            opened, high, low, close = middle
            if not low <= min(opened, close) <= max(opened, close) <= high:
                raise ValueError(f"{instrument}: a candle does not add up")
            spread = float(item["ask"]["c"]) - float(item["bid"]["c"])
            rows.append(
                (
                    int(_utc(item["time"]).timestamp()),
                    *middle,
                    max(0.0, spread) / close,
                    bool(item["complete"]),
                )
            )
        return rows

    def prices(self, instruments) -> tuple:
        """Live prices, and what one unit of each currency is worth at home.

        Returns ({instrument: LivePrice}, {currency: rate}). The rate turns
        a loss in that currency into the account's own currency.
        """
        reply = self._get(
            f"/v3/accounts/{self._account_id}/pricing",
            instruments=",".join(instruments),
            includeHomeConversions="true",
        )
        prices = {}
        for item in reply["prices"]:
            if not item.get("bids") or not item.get("asks"):
                continue
            prices[item["instrument"]] = LivePrice(
                instrument=item["instrument"],
                bid=_price(item["bids"][0]["price"]),
                ask=_price(item["asks"][0]["price"]),
                time=_utc(item["time"]),
                tradeable=item.get("tradeable") is not False,
            )
        rates = {
            item["currency"]: _price(item["accountLoss"])
            for item in reply.get("homeConversions", [])
        }
        return prices, rates

    def instrument_rules(self) -> dict:
        """Size and price rules for every instrument this account may trade."""
        reply = self._get(f"/v3/accounts/{self._account_id}/instruments")
        rules = {}
        for item in reply["instruments"]:
            pair = item["name"].replace("_", "/")
            rules[item["name"]] = InstrumentRules(
                pair=pair,
                units_precision=int(item["tradeUnitsPrecision"]),
                price_precision=int(item["displayPrecision"]),
                minimum_units=float(item["minimumTradeSize"]),
                maximum_units=float(item["maximumOrderUnits"]),
                margin_rate=float(item["marginRate"]),
                long_rate=float((item.get("financing") or {}).get("longRate", 0)),
            )
        return rules
