"""Weekend rule, maximum drawdown halt, and context kept at close.

No OANDA call, no network, no real database, no real sleeping.
"""

import ast
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

import autonomy_usdcad_campaign as campaign
import autonomy_usdcad_cycle as cycle
import autonomy_usdcad_forward_test as runner
from execution import trading_session
from execution.trading_session import (
    must_flatten_for_weekend,
    new_entries_allowed,
)


def _utc(day, hour, minute=0):
    # August 2026: the 21st is a Friday, the 23rd a Sunday.
    return datetime(2026, 8, day, hour, minute, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "now, entries, flatten",
    [
        (_utc(20, 23, 59), True, False),
        (_utc(21, 15, 59), True, False),
        (_utc(21, 16), False, False),
        (_utc(21, 19, 59), False, False),
        (_utc(21, 20), False, True),
        (_utc(22, 12), False, False),
        (_utc(23, 22, 59), False, False),
        (_utc(23, 23), True, False),
        (_utc(24, 0), True, False),
    ],
)
def test_weekend_boundaries(now, entries, flatten):
    assert new_entries_allowed(now) is entries
    assert must_flatten_for_weekend(now) is flatten


def test_naive_time_is_rejected():
    with pytest.raises(ValueError):
        new_entries_allowed(datetime(2026, 8, 21, 12))


class _Broker:
    base_url = "https://api-fxpractice.oanda.com"

    def __init__(self, close_status="SUCCESS"):
        self.close_status = close_status
        self.closes = []

    def get_open_positions(self):
        return []

    def close_position(self, pair, units, direction):
        self.closes.append((pair, units, direction))
        return {"status": self.close_status, "reason": "MARKET_HALTED"}


class _EmptyLedger:
    def get_all_trades(self):
        return []


def _never(*args, **kwargs):
    raise AssertionError("must not be called")


def test_cycle_blocks_before_signal_on_friday_afternoon(monkeypatch):
    # Trade 25 opened at this time and gapped 35 pips past its stop.
    monkeypatch.setattr(
        trading_session, "utc_now", lambda: _utc(21, 19, 56)
    )
    result = cycle.run_cycle(
        broker=_Broker(),
        state_manager=_EmptyLedger(),
        signal_provider=_never,
        proposal_queue=None,
        executor=_never,
    )
    assert result["outcome"] == "BLOCKED_WEEKEND_WINDOW"


def _flatten(monkeypatch, broker, now, pair="USD/CAD", known=True):
    monkeypatch.setattr(trading_session, "utc_now", lambda: now)
    state = campaign.new_campaign()
    if known:
        campaign.remember_open_context(state, "428", {"confidence": 85})
    status = runner.run_one_pass(
        dependencies={"broker": broker},
        state=state,
        broker_positions=[
            {"currency_pair": pair, "direction": "Short", "units": 5000.0}
        ],
        filled=[{"status": "FILLED", "broker_trade_id": "428"}],
    )
    return status, state


def test_campaign_trade_is_closed_before_the_weekend(monkeypatch):
    broker = _Broker()
    status, state = _flatten(monkeypatch, broker, _utc(21, 20))
    assert status == "WEEKEND_FLATTENED"
    assert broker.closes == [("USD/CAD", 5000.0, "Short")]

    # Counted only after broker confirmation, with the reason kept.
    assert campaign.completed_closed_trades(state) == 0
    campaign.record_closed_trade(
        state, {"broker_trade_id": "428", "realized_pl": -1.0}
    )
    assert state["trades"][0]["exit_reason"] == "WEEKEND_FLATTEN"


def test_failed_close_is_reported_and_not_marked(monkeypatch):
    status, state = _flatten(monkeypatch, _Broker("FAILED"), _utc(21, 20))
    assert status == "WEEKEND_FLATTEN_FAILED: MARKET_HALTED"
    assert "exit_reason" not in state["open_context"]["428"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"now": _utc(21, 19, 59)},
        {"now": _utc(21, 20), "pair": "EUR/USD"},
        {"now": _utc(21, 20), "known": False},
    ],
)
def test_other_positions_and_times_are_left_alone(monkeypatch, kwargs):
    broker = _Broker()
    status, _ = _flatten(monkeypatch, broker, **kwargs)
    assert status == "POSITION_PRESENT"
    assert broker.closes == []


def test_drawdown_halt_stops_the_campaign_without_sleeping(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        runner,
        "run_cycle",
        lambda **kwargs: {
            "outcome": "BLOCKED_EXECUTION_FAILED",
            "execution_result": {
                "success": False,
                "halt_reason": "MAX_DRAWDOWN",
            },
        },
    )
    state = campaign.new_campaign()
    summary = runner.run_campaign(
        dependencies={
            "broker": _Broker(),
            "state_manager": _EmptyLedger(),
            "signal_provider": _never,
            "proposal_queue": None,
            "executor": _never,
        },
        state=state,
        state_path=str(tmp_path / "state.json"),
        sleep=_never,
    )
    assert summary["status"] == "RUNNING"
    assert summary["completed_closed_trades"] == 0


def test_every_context_field_survives_close():
    context = {
        field: f"value-{field}" for field in campaign.OBSERVATIONAL_FIELDS
    }
    state = campaign.new_campaign()
    campaign.remember_open_context(state, "901", context)
    campaign.record_closed_trade(
        state, {"broker_trade_id": "901", "realized_pl": 1.0}
    )
    row = state["trades"][0]
    assert {field: row[field] for field in context} == context
    assert state["open_context"] == {}


def test_runner_context_has_no_field_the_closed_row_would_drop():
    from tests.test_autonomy_usdcad_campaign import EXPECTED_CONTEXT_KEYS

    kept = set(campaign.OBSERVATIONAL_FIELDS) | {
        "confidence",
        "stop_loss_price",
        "take_profit_price",
    }
    assert EXPECTED_CONTEXT_KEYS <= kept


def test_shared_fixtures_do_not_preload_the_project():
    """conftest must stay light, or import safety tests go blind.

    Those tests compare the loaded modules before and after an import. A
    module that conftest already loaded can hide a banned import.
    """
    code = "import sys, tests.conftest; print(*sys.modules)"
    loaded = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()

    roots = {name.partition(".")[0] for name in loaded}
    assert not roots & {"ai", "brokers", "dashboard", "market_data"}
    assert not [name for name in loaded if name.startswith("autonomy_")]


def test_no_test_file_loads_streamlit_while_it_is_read():
    """pytest reads every test file before it runs the first test.

    So one such import would blind the tests that look for Streamlit. The
    app_test fixture in conftest.py loads it late enough.
    """
    for file in sorted(Path(__file__).parent.rglob("*.py")):
        for node in ast.parse(file.read_text(encoding="utf-8-sig")).body:
            names = [getattr(node, "module", None) or ""]
            names += [part.name for part in getattr(node, "names", ())]
            roots = {name.partition(".")[0] for name in names}
            assert "streamlit" not in roots, f"{file}, line {node.lineno}"
