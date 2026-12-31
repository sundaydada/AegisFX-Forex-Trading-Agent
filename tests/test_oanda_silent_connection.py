"""OANDA goes silent in the middle of a request.

Python reports a connection that cannot be made as a URLError. It does not do
that for an answer that never comes or breaks off half way. For a question
that is only a nuisance. For an order it matters: the order may have been
filled, so nobody may call it refused.

Nothing here touches the network, because urlopen is replaced in every test.
"""

import http.client
import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

import autonomy_usdcad_campaign as campaign
import autonomy_usdcad_forward_test as runner
from autonomy_usdcad_wiring import build_dependencies
from brokers.oanda_broker import OandaBroker
from execution import trading_control, trading_session
from execution.trade_orchestrator import TradeOrchestrator
from execution.trade_state_manager import TradeStateManager

ORDER = {
    "currency_pair": "USD/CAD",
    "direction": "Long",
    "position_size": 5000,
    "stop_loss_price": 1.358,
}


class Reply(io.BytesIO):
    """An answer from OANDA. If it holds an error, reading it breaks off."""

    def __init__(self, text="", error=None):
        super().__init__(text.encode())
        self.error = error

    def read(self, *args):
        if self.error:
            raise self.error
        return super().read(*args)


def http_error(code, reply):
    return urllib.error.HTTPError("https://example.invalid", code, "", {}, reply)


# The request went out. What OANDA did with it, nobody knows.
NO_ANSWER = {
    "silence": lambda: TimeoutError("timed out"),
    "hung up": lambda: http.client.RemoteDisconnected("no response"),
    "connection cut": lambda: ConnectionAbortedError("aborted"),
    "not even HTTP": lambda: http.client.BadStatusLine("?"),
    "silence half way": lambda: Reply(error=TimeoutError("timed out")),
    "cut half way": lambda: Reply(error=http.client.IncompleteRead(b"{", 20)),
    "half a text": lambda: Reply('{"orderFillTransaction": {"id": "9'),
    "a server in between gave up": lambda: http_error(504, Reply("Timeout")),
}

# The request never got there, or OANDA said no.
CLEAR_NO = {
    "never reached": lambda: urllib.error.URLError(ConnectionRefusedError("refused")),
    "refused": lambda: http_error(400, Reply('{"errorMessage": "Invalid stop"}')),
    "refused, text lost": lambda: http_error(401, Reply(error=TimeoutError("timed out"))),
}


class Line:
    """The line to OANDA. Counts the requests and gives the chosen answer."""

    def __init__(self):
        self.requests, self.answer = [], None

    def urlopen(self, request, data=None, timeout=None):
        self.requests.append(request.get_method())
        answer = self.answer()
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def line(monkeypatch):
    line = Line()
    monkeypatch.setattr(urllib.request, "urlopen", line.urlopen)
    return line


@pytest.fixture
def broker(line):
    return OandaBroker(
        api_key="unused", account_id="TEST", base_url="https://example.invalid"
    )


# The broker


@pytest.mark.parametrize("trouble", NO_ANSWER)
def test_an_order_without_an_answer_may_have_been_filled(line, broker, trouble):
    line.answer = NO_ANSWER[trouble]
    result = broker.place_order(dict(ORDER))
    assert result["execution_status"] == "Unknown"
    assert "may have been filled" in result["reason"]
    assert line.requests == ["POST"]  # never sent twice
    assert not broker.health.connected


@pytest.mark.parametrize("trouble", NO_ANSWER)
def test_a_close_without_an_answer_may_have_worked(line, broker, trouble):
    line.answer = NO_ANSWER[trouble]
    result = broker.close_position("USD/CAD", 5000, "Long")
    assert result["status"] == "UNKNOWN"
    assert "may already be closed" in result["reason"]
    assert line.requests == ["POST"]
    assert not broker.health.connected


@pytest.mark.parametrize("trouble", CLEAR_NO)
def test_a_clear_no_stays_a_no(line, broker, trouble):
    line.answer = CLEAR_NO[trouble]
    order = broker.place_order(dict(ORDER))
    close = broker.close_position("USD/CAD", 5000, "Long")
    assert (order["execution_status"], close["status"]) == ("Rejected", "FAILED")
    assert "may" not in order["reason"] + close["reason"]
    assert not broker.health.connected


@pytest.mark.parametrize(
    "fill", [None, {"id": "9", "price": "?", "units": "5000"}]
)
def test_an_order_with_an_unreadable_answer_may_have_been_filled(
    line, broker, fill
):
    line.answer = lambda: Reply(json.dumps({"orderFillTransaction": fill}))
    assert broker.place_order(dict(ORDER))["execution_status"] == "Unknown"


def test_a_close_with_an_unreadable_answer_may_have_worked(line, broker):
    line.answer = lambda: Reply("{}")
    assert broker.close_position("USD/CAD", 5000, "Long")["status"] == "UNKNOWN"


@pytest.mark.parametrize("trouble", {**NO_ANSWER, **CLEAR_NO})
@pytest.mark.parametrize(
    "ask",
    [
        lambda broker: broker.get_account_balance(),
        lambda broker: broker.get_account_snapshot(),
        lambda broker: broker.get_open_positions(),
        lambda broker: broker.get_open_trades(),
        lambda broker: broker.get_quote("USD/CAD"),
    ],
    ids=["balance", "snapshot", "positions", "trades", "quote"],
)
def test_a_question_without_an_answer_is_the_error_callers_expect(
    line, broker, trouble, ask
):
    line.answer = {**NO_ANSWER, **CLEAR_NO}[trouble]
    with pytest.raises(RuntimeError):
        ask(broker)
    # The dashboard shows this, and the orchestrator sends no order meanwhile.
    assert not broker.health.connected


@pytest.mark.parametrize("trouble", NO_ANSWER)
def test_a_trade_lookup_without_an_answer_proves_nothing(line, broker, trouble):
    line.answer = NO_ANSWER[trouble]
    assert broker.get_trade_details("777")["lookup_status"] == "ERROR"
    assert line.requests == ["GET"]  # the history is not searched either


# The orchestrator


@pytest.fixture
def ledger():
    return TradeStateManager()


def _send(broker, ledger, orchestrator=None):
    return (orchestrator or TradeOrchestrator(broker)).process_trade(
        state_manager=ledger,
        request_id="a",
        proposed_trade={
            "currency_pair": "USD/CAD",
            "direction": "Long",
            "approved_position_size": 5000,
            "stop_loss_price": 1.358,
            "nav": 100_000.0,
            "account_currency": "CAD",
            "risk_fraction": 0.005,
            "risk_budget_amount": 500.0,
            "loss_per_unit_at_stop": 0.002,
        },
        max_currency_exposure=100.0,
    )


def test_the_ledger_does_not_call_an_unknown_order_refused(
    line, broker, ledger, capsys
):
    line.answer = NO_ANSWER["silence"]
    orchestrator = TradeOrchestrator(broker)
    first = _send(broker, ledger, orchestrator)
    assert first["approval_status"] == "Failed"
    assert "may have been filled" in first["reason"]
    (row,) = ledger.get_all_trades()
    assert (row["status"], row["execution_status"]) == ("FAILED", "Unknown")
    assert "ALERT: " in capsys.readouterr().out

    # Clicking again must never send a second order.
    assert _send(broker, ledger, orchestrator) == first
    assert line.requests == ["POST"]


def test_a_refused_order_gives_the_reason_of_the_broker(line, broker, ledger):
    """Not the words of the risk check, which had nothing against it."""
    line.answer = lambda: Reply(
        '{"orderCancelTransaction": {"reason": "INSUFFICIENT_MARGIN"}}'
    )
    assert _send(broker, ledger)["reason"] == "INSUFFICIENT_MARGIN"


@pytest.mark.parametrize(
    "age, status", [(5, "PENDING"), (61, "FAILED")], ids=["fresh", "too old"]
)
def test_silence_does_not_settle_a_pending_order(
    line, broker, ledger, age, status
):
    """The next start asks again, until the existing time limit is over."""
    line.answer = NO_ANSWER["silence"]
    sent = datetime.now(timezone.utc) - timedelta(seconds=age)
    ledger.record_trade(
        {"request_id": "a", "status": "PENDING", "created_at": sent.isoformat()}
    )
    TradeOrchestrator(broker).reconcile_pending_trades(ledger)
    assert ledger.get_all_trades()[0]["status"] == status
    assert ledger.has_processed("a") is (status == "FAILED")


# The campaign runner, with its real order path and a small server


class PracticeServer:
    """Fills orders, but can lose the order or its own answer."""

    def __init__(self):
        self.orders, self.units = [], 0
        self.fills = self.answers = True

    def urlopen(self, request, data=None, timeout=None):
        path = request.full_url.partition("/accounts/TEST/")[2].partition("?")[0]
        answer = {
            "orders": self._fill,
            "openPositions": self._positions,
            "summary": self._account,
            "pricing": self._price,
            "trades/10": self._trade,
        }[path](data)
        return Reply(json.dumps(answer))

    def _fill(self, data):
        order = json.loads(data)["order"]
        self.orders.append(order)
        if self.fills:
            self.units += int(order["units"])
        if not self.answers:
            raise TimeoutError("timed out")
        return {
            "orderFillTransaction": {
                "id": "9",
                "units": order["units"],
                "price": "1.36010",
                "time": self._now(),
                "tradeOpened": {"tradeID": "10"},
            }
        }

    def _positions(self, data):
        long = {"units": str(self.units), "averagePrice": "1.36010"}
        if not self.units:
            return {"positions": []}
        return {"positions": [{"instrument": "USD_CAD", "long": long, "short": {}}]}

    def _account(self, data):
        account = dict.fromkeys(("NAV", "balance", "marginAvailable"), "100000")
        return {"account": {**account, "currency": "CAD"}}

    def _price(self, data):
        price = {
            "instrument": "USD_CAD",
            "time": self._now(),
            "bids": [{"price": "1.36000"}],
            "asks": [{"price": "1.36010"}],
        }
        return {"prices": [price]}

    def _trade(self, data):
        return {
            "trade": {
                "id": "10",
                "instrument": "USD_CAD",
                "state": "OPEN" if self.units else "CLOSED",
                "price": "1.36010",
                "openTime": self._now(),
                "initialUnits": self.orders[0]["units"],
                "currentUnits": str(self.units),
                "realizedPL": "-25.0",
                "averageClosePrice": "1.36000",
                "closeTime": self._now(),
                "closingTransactionIDs": ["11"],
            }
        }

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def server(monkeypatch):
    server = PracticeServer()
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


@pytest.fixture
def desk(monkeypatch, tmp_path, server):
    """The campaign with an empty ledger. look() is one pass of the runner."""
    monkeypatch.setattr(trading_control, "FLAG_FILE", str(tmp_path / "flag"))
    parts = build_dependencies(
        api_key="unused", account_id="TEST", repo_root=tmp_path
    )
    parts["signal_provider"] = lambda pair: {
        "trade_bias": "LONG",
        "confidence": 90,
        "execution_allowed": True,
    }

    class Desk:
        state = campaign.new_campaign()

        def look(self):
            return runner.poll_once(dependencies=parts, state=self.state)

    yield Desk()
    parts["state_manager"].close()
    parts["proposal_queue"].close()


@pytest.mark.parametrize("filled", [True, False])
def test_the_campaign_after_an_order_without_an_answer(server, desk, filled):
    server.answers, server.fills = False, filled
    first = desk.look()
    assert first.startswith("BLOCKED_EXECUTION_FAILED")
    assert "may have been filled" in first

    server.answers = server.fills = True
    second = desk.look()
    if filled:
        # A trade the ledger does not know. Nothing new, and the log says why.
        assert second.startswith("BLOCKED_STATE_MISMATCH")
        assert len(server.orders) == 1
    else:
        assert second == "PROPOSAL_EXECUTED"
        assert len(server.orders) == 2


FRIDAY_EVENING = datetime(2026, 8, 14, 20, 0, tzinfo=timezone.utc)


def test_an_unknown_position_is_reported_and_not_touched_on_friday(
    monkeypatch, server, desk
):
    server.units = 5000
    monkeypatch.setattr(trading_session, "utc_now", lambda: FRIDAY_EVENING)
    assert desk.look().startswith("BLOCKED_STATE_MISMATCH")
    assert not server.orders


@pytest.mark.parametrize("closed", [True, False])
def test_a_weekend_close_without_an_answer(monkeypatch, server, desk, closed):
    assert desk.look() == "PROPOSAL_EXECUTED"
    monkeypatch.setattr(trading_session, "utc_now", lambda: FRIDAY_EVENING)
    server.answers, server.fills = False, closed
    assert desk.look().startswith("WEEKEND_FLATTEN_UNKNOWN")

    server.answers = server.fills = True
    if not closed:
        assert desk.look() == "WEEKEND_FLATTENED"
    assert desk.look() == "COUNTED"
    assert not server.units
    (trade,) = desk.state["trades"]
    assert trade["exit_reason"] == (
        "WEEKEND_FLATTEN_UNCONFIRMED" if closed else "WEEKEND_FLATTEN"
    )


def test_a_weekend_close_that_failed_after_all_leaves_no_reason(
    monkeypatch, server, desk
):
    """The stop may close this trade on Monday, so no weekend is noted."""
    assert desk.look() == "PROPOSAL_EXECUTED"
    monkeypatch.setattr(trading_session, "utc_now", lambda: FRIDAY_EVENING)
    server.answers = server.fills = False
    assert desk.look().startswith("WEEKEND_FLATTEN_UNKNOWN")
    monkeypatch.setattr(
        OandaBroker,
        "close_position",
        lambda *args: {"status": "FAILED", "reason": "MARKET_HALTED"},
    )
    assert desk.look() == "WEEKEND_FLATTEN_FAILED: MARKET_HALTED"
    assert "exit_reason" not in desk.state["open_context"]["10"]
