"""Stock index, metal and oil contracts on the project's one order path.

Currency pairs keep trading in whole units exactly as before. These tests
cover what is new: longer names and sizes such as 0.27.
"""

import pytest

from brokers.oanda_broker import OandaBroker
from execution import trade_orchestrator
from execution.instrument_rules import (
    is_exact_size, pair_members, round_size_down, size_text,
)
from execution.trade_orchestrator import TradeOrchestrator
from execution.trade_state_manager import TradeStateManager


@pytest.fixture
def broker(monkeypatch):
    made = OandaBroker(
        api_key="unused-test-key", account_id="unused-test-account",
        base_url="https://example.invalid",
    )
    made.calls, made.reply = [], None

    def fake_request(endpoint, method="GET", body=None):
        made.calls.append((endpoint, method, body))
        if made.reply is not None:
            return made.reply
        return {
            "orderFillTransaction": {
                "id": "1", "units": body["order"]["units"], "price": "6000.5",
                "time": "2026-07-15T12:00:00Z", "tradeOpened": {"tradeID": "2"},
            }
        }

    monkeypatch.setattr(made, "_make_request", fake_request)
    return made


# Names and sizes

@pytest.mark.parametrize("pair", ["EUR/USD", "SPX500/USD", "DE30/EUR", "XAU/USD", "wtico/usd"])
def test_known_names(pair):
    assert "/".join(pair_members(pair)) == pair.upper()


@pytest.mark.parametrize(
    "pair", ["EURUSD", "EURO/USD", "SPX5000/USD", "SPX500/USDT", "USD/SPX500", "/", "", None, 5, "US3/USD"]
)
def test_unknown_names_are_refused(pair):
    with pytest.raises(ValueError):
        pair_members(pair)


@pytest.mark.parametrize(
    "size, precision, good",
    [
        (5000, 0, True), (5000.0, 0, False), (0, 0, False), (True, 0, False), (-3, 0, False),
        (0.27, 2, True), (3, 2, True), (0.275, 2, False), (0.0, 2, False), (0.001, 2, False),
        (float("nan"), 2, False), (float("inf"), 1, False), ("1", 1, False), (1.5, 1, True),
        (1.5, 3, False), (1, -1, False), (1, True, False), (1, None, False),
    ],
)
def test_exact_sizes(size, precision, good):
    assert is_exact_size(size, precision) is good


@pytest.mark.parametrize(
    "size, precision, rounded, text",
    [(5000.9, 0, 5000, "5000"), (0.279, 2, 0.27, "0.27"), (0.3, 1, 0.3, "0.3"), (0.009, 2, 0.0, "0.00")],
)
def test_sizes_are_rounded_down_never_up(size, precision, rounded, text):
    assert round_size_down(size, precision) == rounded
    assert size_text(round_size_down(size, precision), precision) == text


# The broker

ORDER = {
    "currency_pair": "SPX500/USD", "direction": "Short", "position_size": 0.27,
    "stop_loss_price": 6045.5, "units_precision": 2,
}


def test_a_contract_order_carries_its_exact_size_and_stop(broker):
    result = broker.place_order(dict(ORDER))
    ((endpoint, method, body),) = broker.calls
    assert (endpoint, method) == ("/orders", "POST")
    assert body["order"]["instrument"] == "SPX500_USD"
    assert body["order"]["units"] == "-0.27"
    assert body["order"]["stopLossOnFill"] == {"price": "6045.5"}
    assert (result["execution_status"], result["units"]) == ("Filled", 0.27)


@pytest.mark.parametrize(
    "change",
    [{"position_size": 0.275}, {"units_precision": 0}, {"units_precision": 5}, {"position_size": 0}],
)
def test_a_wrong_contract_size_never_reaches_the_broker(broker, change):
    assert broker.place_order({**ORDER, **change})["execution_status"] == "Rejected"
    assert broker.calls == []


def test_an_order_without_precision_still_needs_whole_units(broker):
    order = {k: v for k, v in ORDER.items() if k != "units_precision"}
    result = broker.place_order(order)
    assert result["reason"] == "Position size must be an exact positive integer"
    assert broker.calls == []


def test_a_contract_is_closed_for_its_exact_size(broker):
    result = broker.close_position("SPX500/USD", 0.27, "Short", units_precision=2)
    order = broker.calls[0][2]["order"]
    assert (order["units"], order["positionFill"]) == ("0.27", "REDUCE_ONLY")
    assert result["status"] == "SUCCESS"
    refused = broker.close_position("SPX500/USD", 0.275, "Short", units_precision=2)
    assert refused["status"] == "FAILED" and len(broker.calls) == 1


def test_a_currency_position_is_closed_as_before(broker):
    broker.close_position("USD/CAD", 1000.0, "Long")
    assert broker.calls[0][2]["order"]["units"] == "-1000"


def test_open_trades_are_listed_with_their_own_ids(broker):
    broker.reply = {
        "trades": [
            {"id": "9", "instrument": "SPX500_USD", "currentUnits": "-0.27",
             "price": "6000.5", "openTime": "2026-07-15T12:00:00.123456789Z"}
        ]
    }
    (trade,) = broker.get_open_trades()
    assert broker.calls == [("/openTrades", "GET", None)]
    assert trade["broker_trade_id"] == "9"
    assert (trade["currency_pair"], trade["direction"], trade["units"]) == ("SPX500/USD", "Short", 0.27)
    broker.reply = {}
    with pytest.raises(RuntimeError, match="trades"):
        broker.get_open_trades()


# The orchestrator

class _Broker:
    def __init__(self):
        self.orders = []

    def place_order(self, order):
        self.orders.append(order)
        return {
            "execution_status": "Filled", "fill_price": 6000.0, "broker_trade_id": "2",
            "timestamp": "2026-07-15T12:00:00Z",
        }


def _propose(**changes):
    trade = {
        "currency_pair": "SPX500/USD", "direction": "Long", "approved_position_size": 0.27,
        "stop_loss_price": 5955.0, "nav": 100_000.0, "account_currency": "CAD",
        "risk_fraction": 0.003, "risk_budget_amount": 300.0, "loss_per_unit_at_stop": 63.0,
        "units_precision": 2,
    }
    trade.update(changes)
    return {k: v for k, v in trade.items() if v is not None}


@pytest.fixture
def path(monkeypatch):
    monkeypatch.setattr(trade_orchestrator, "is_trading_enabled", lambda: True)
    broker, ledger = _Broker(), TradeStateManager()
    orchestrator = TradeOrchestrator(broker)

    def send(name, **changes):
        return orchestrator.process_trade(ledger, name, _propose(**changes), 100.0)

    return broker, send


def test_a_contract_passes_with_its_size_untouched(path):
    broker, send = path
    assert send("a")["approval_status"] == "Approved"
    assert broker.orders[0]["position_size"] == 0.27
    assert broker.orders[0]["units_precision"] == 2


def test_a_currency_order_looks_exactly_as_before(path):
    broker, send = path
    send("a", currency_pair="USD/CAD", approved_position_size=1000, stop_loss_price=1.35,
         loss_per_unit_at_stop=0.01, units_precision=None)
    assert broker.orders == [
        {"currency_pair": "USD/CAD", "direction": "Long", "position_size": 1000, "stop_loss_price": 1.35}
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"units_precision": None},                 # parts of a unit, not declared
        {"approved_position_size": 0.275},         # not a step the broker has
        {"currency_pair": "SPX5000/USD"},          # no such contract
        {"approved_position_size": 20.0},          # 1.26% of the account at risk
        {"loss_per_unit_at_stop": None},           # no evidence of the loss
    ],
)
def test_the_orchestrator_refuses_what_it_cannot_vouch_for(path, change):
    broker, send = path
    assert send("a", **change)["approval_status"] == "Rejected"
    assert broker.orders == []


def test_dollar_contracts_share_the_one_percent_currency_limit(path):
    broker, send = path
    assert send("a", approved_position_size=9.0)["approval_status"] == "Approved"       # 0.57%
    second = send("b", currency_pair="NAS100/USD", approved_position_size=9.0)          # 1.13%
    assert second["approval_status"] == "Rejected"
    third = send("c", currency_pair="DE30/EUR", approved_position_size=9.0)             # not dollars
    assert third["approval_status"] == "Approved"
    assert len(broker.orders) == 2
