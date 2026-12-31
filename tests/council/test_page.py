"""The council's dashboard page, run the way Streamlit runs it."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from dashboard import council_view
from execution.council.journal import Journal
from execution.council.replay import pack

PAGE = Path(council_view.__file__).parent / "pages" / "Council.py"
NOW = datetime.now(timezone.utc)
FADING = pd.Series(
    np.r_[np.tile([0.006, -0.005], 750), np.tile([0.005, -0.0055], 250)],
    pd.bdate_range(end="2026-12-30", periods=2000),
)


def _plan_row(name, trust):
    look = {"words": "buys and sells breaks", "votes": 0.2, "invented": False}
    return {
        "name": name, "group": "index", "risk": trust * 0.0035, "trust": trust,
        "seen": 0.8, "believed": trust / 2, "leaders": [look],
    }


@pytest.fixture
def show(tmp_path, monkeypatch):
    path = tmp_path / "journal.db"
    real = council_view.load
    monkeypatch.setattr(council_view, "load", lambda ignored: real(path))

    def run():
        shown = AppTest.from_file(str(PAGE), default_timeout=30).run()
        assert not shown.exception
        return shown

    return path, run


def _words_of(parts):
    return "\n".join(str(part.value) for part in parts)


def _words(shown):
    return _words_of(
        [*shown.markdown, *shown.info, *shown.success, *shown.warning, *shown.error, *shown.title]
    )


def test_before_the_first_start_the_page_says_how_to_start(show):
    _, run = show
    assert "python council.py watch" in _words(run())


def test_a_page_full_of_facts(show):
    path, run = show
    journal = Journal(path)
    for name, value in {
        "mode": "watch", "heartbeat": NOW, "nav": 94_123.0, "currency": "CAD",
        "drawdown": 0.012, "mind_day": NOW.date(),
        "brake": {"size": 0.5, "reason": "real trades do worse than the replay"},
        "replay": pack(FADING),
    }.items():
        journal.set_fact(name, value)
    journal.save_plan(NOW.date(), {"A": _plan_row("Alpha", 0.9), "B": _plan_row("Beta", 0.0)})
    trade = journal.open_trade(
        why={}, opened=NOW, day=NOW.date(), mode="watch", market="A", pair="SPX500/USD", side=-1,
        units=0.5, asked_price=6000, open_price=6000, stop_price=6040, risk_fraction=0.003,
        risk_amount=300, request_id="1", broker_trade_id="",
    )
    journal.decide(
        mode="watch", moment=NOW, market="A", day=NOW.date(), slot=2, support=-0.7, wanted=-1,
        action="sold", reason="70% net support in the votes", price=6000,
    )
    journal.save_review(NOW.date(), written=NOW, story="What happened\nA <b>calm</b> day.", facts={})
    journal.note(NOW, "The spread was wide.", level="problem")

    shown = run()
    numbers = {metric.label: metric.value for metric in shown.metric}
    assert numbers["Account value"] == "94,123 CAD"
    assert numbers["Below its highest value"] == "1.2%"
    assert numbers["Open trades"] == "1"
    words = _words(shown)
    assert "At work on paper, without real orders" in words
    assert "The spread was wide." in words
    assert "1 of 2 markets have earned money" in words
    assert "this is not proof" in words
    warnings = _words_of(shown.warning)
    assert "In the replay the last two years made" in warnings
    assert "The critic is braking: real trades do worse than the replay." in warnings
    assert "A &lt;b&gt;calm&lt;/b&gt; day." in words  # shown as text, never as code
    tables = [table.value for table in shown.dataframe]
    assert any("sold" in str(table.values) for table in tables)

    journal.close_trade(
        trade, closed=NOW, close_price=6040, profit=-300, result_r=-1, close_reason="stop"
    )
    journal.set_fact("heartbeat", NOW - timedelta(minutes=30))
    journal.close()
    shown = run()
    assert "Not running" in _words(shown)
    assert {m.label: m.value for m in shown.metric}["Result so far"] == "-300 CAD"


def test_the_page_cannot_write(tmp_path):
    path = tmp_path / "journal.db"
    Journal(path).close()
    before = path.read_bytes()
    council_view.load(path)
    assert path.read_bytes() == before
