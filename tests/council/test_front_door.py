"""Who may trade, and what the command line says."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import council
from brokers.broker_interface import AccountSnapshot
from execution.council.journal import Journal
from execution.council.replay import pack
from execution.council.settings import load_settings
from market_data import ten_year_yield
from services.worker import council_wiring as wiring

NOW = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)
SETTINGS = load_settings()
WORDS = wiring.APPROVAL_WORDS


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(wiring, "ROOT", tmp_path)
    monkeypatch.setattr(
        wiring, "read_credentials", lambda: {"api_key": "k", "account_id": "a"}
    )
    monkeypatch.setenv("AEGISFX_HISTORY_DIR", str(tmp_path / "prices"))
    monkeypatch.setattr(wiring.OandaMarketData, "instrument_rules", lambda self: {})
    monkeypatch.setattr(
        wiring.OandaMarketData, "account", lambda self: AccountSnapshot(1000.0, 1000.0, "CAD", 1.0)
    )
    return tmp_path


@pytest.fixture
def journal(root):
    book = Journal(root / wiring.JOURNAL_NAME)
    yield book
    book.close()


def _directive(root, version=SETTINGS.design_version):
    path = root / wiring.DIRECTIVE
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"# Council\n\nDesign version: {version}\n", encoding="utf-8")


def _watched(
    journal, days, gap=0.0, *, first=0, risk=0.003, marks=range(1, 13), price=1,
    design=SETTINGS.design_version,
):
    """Days in the journal. A New York session has 13 marks, 0 to 12."""
    key = "NAS100_USD:US"
    for i in range(first, first + days):
        day = (NOW + timedelta(days=i)).date()
        journal.save_plan(day, {key: {"risk": risk, "design": design}})
        for slot in marks:
            journal.decide(
                mode="watch", moment=NOW, market=key, day=day, slot=slot, support=0, wanted=0,
                action="waits", reason="", price=price,
            )
        journal.save_review(day, written=NOW, story="", facts={"gaps": {key: gap + 0.001 * i}})


def _approved(journal, words=WORDS):
    return council.approve(journal, SETTINGS, ask=lambda prompt: words, say=lambda w: None)


def test_watch_mode_holds_nothing_that_could_place_an_order(root):
    worker, close = wiring.build("watch", root=root, say=lambda words: None)
    try:
        assert worker.book.mode == "watch"
        assert not hasattr(worker.book, "_broker")
        parts = [
            worker, worker.book, worker.account, worker.learn.__self__,
            worker.apprentice, worker.month_end,
        ]
        owned = [value for part in parts for value in vars(part).values()]
        assert not any("Oanda" in type(v).__name__ and hasattr(v, "place_order") for v in owned)
        assert worker.market_data.base_url == "https://api-fxpractice.oanda.com"
    finally:
        close()


def test_only_one_council_can_work_at_a_time(root):
    _, close = wiring.build("watch", root=root, say=lambda words: None)
    with pytest.raises(SystemExit, match="already running"):
        wiring.build("watch", root=root, say=lambda words: None)
    close()
    wiring.build("watch", root=root, say=lambda words: None)[1]()


def test_practice_mode_needs_directive_approval_and_a_clean_watch(root, journal):
    def missing():
        return " | ".join(wiring.missing_for_practice(journal, SETTINGS, root))

    no_directive = "there is no directives/council_engine.md yet"
    assert all(w in missing() for w in (no_directive, "not been approved", "0 of 5"))
    with pytest.raises(SystemExit, match="not allowed yet"):
        wiring.build("practice", root=root, say=lambda words: None)

    _directive(root)
    assert no_directive not in missing()
    assert _approved(journal)
    assert "approved" not in missing()
    _watched(journal, 4)
    assert missing() == "4 of 5 full days in watch mode"
    _watched(journal, 1, first=10, marks=range(1, 12))   # stopped before the close
    _watched(journal, 1, first=11, price=None)           # a holiday without prices
    _watched(journal, 1, first=12, risk=0.0)             # had no money to trade with
    _watched(journal, 9, first=20, gap=-0.6, design="1.0")  # another design's days
    assert missing() == "4 of 5 full days in watch mode"
    _watched(journal, 1, first=13)
    assert missing() == ""


def test_an_approval_covers_one_design_only(root, journal):
    _directive(root, version="1.0")
    _approved(journal)
    _watched(journal, 5)
    journal.set_fact("practice_approval", {"design_version": "1.0"})
    problems = wiring.missing_for_practice(journal, SETTINGS, root)
    assert len(problems) == 2
    assert "design version" in problems[0] and "not been approved" in problems[1]


def test_a_paper_record_that_trails_the_replay_blocks_practice(root, journal):
    _directive(root)
    _approved(journal)
    _watched(journal, 15, gap=-0.6)
    (problem,) = wiring.missing_for_practice(journal, SETTINGS, root)
    assert "not clean" in problem


@pytest.mark.parametrize("words", ["", "yes", "y", WORDS.lower(), WORDS + "!"])
def test_only_the_exact_words_approve(root, journal, words):
    assert not _approved(journal, words)
    assert journal.fact("practice_approval") is None


def test_the_paper_account_starts_at_the_real_size_and_then_lives_alone(journal):
    asked = []

    def real():
        asked.append(1)
        return AccountSnapshot(1000.0, 1000.0, "CAD", 1.0)

    account = wiring.PaperAccount(journal, real)
    assert account.snapshot().nav == 1000.0
    for number, profit in enumerate((100.0, -220.0, 50.0)):
        trade = journal.open_trade(
            why={}, opened=NOW, day=NOW.date(), mode="watch", market="A", pair="A/B", side=1,
            units=1, asked_price=1, open_price=1, stop_price=0.5, risk_fraction=0.1,
            risk_amount=100, request_id=str(number), broker_trade_id="",
        )
        journal.close_trade(
            trade, closed=NOW + timedelta(days=number), close_price=1, profit=profit,
            result_r=1, close_reason="stop",
        )
    snapshot = account.snapshot()
    assert snapshot.nav == 930.0 and len(asked) == 1
    assert account.drawdown(snapshot) == pytest.approx(1 - 930 / 1100)
    assert account.nav_when_day_began(NOW + timedelta(days=1)) == 1100.0


def test_status_replay_and_review_in_words(journal):
    said = []
    council.show_review(journal, said.append)
    council.show_replay(journal, said.append)
    assert "No review yet" in said[0] and "No replay yet" in said[1]

    journal.set_fact("heartbeat", datetime.now(timezone.utc))
    for name, value in dict(mode="watch", nav=1000.0, currency="CAD", drawdown=0.05).items():
        journal.set_fact(name, value)
    journal.set_fact("mind_day", NOW.date())
    journal.set_fact("brake", {"size": 1.0, "reason": "real trades keep up"})
    row = {"name": "Alpha", "risk": 0.003, "trust": 0.9, "believed": 0.4}
    journal.save_plan(NOW.date(), {"A": row, "B": {**row, "risk": 0, "name": "Beta"}})
    returns = pd.Series([0.01, -0.02], pd.to_datetime(["2025-12-31", "2026-01-02"]))
    journal.set_fact("replay", pack(returns))
    journal.save_review(NOW.date(), written=NOW, story="All quiet.", facts={"gaps": {}})

    said.clear()
    council.show_status(journal, said.append)
    council.show_replay(journal, said.append)
    council.show_review(journal, said.append)
    text = "\n".join(said)
    for words in ("at work in watch mode", "1,000.00 CAD, 5.0% below", "Alpha", "1 other markets",
                  "2025", "-2.0%", "All quiet."):
        assert words in text
    assert "Beta" not in text and "the last two years" not in text
    assert "braking" not in text
    journal.set_fact("brake", {"size": 0.5, "reason": "real trades do worse"})
    said.clear()
    council.show_status(journal, said.append)
    assert "The critic is braking: real trades do worse." in said

    days = pd.bdate_range(end="2026-12-30", periods=2000)
    journal.set_fact("replay", pack(pd.Series(np.tile([0.01, -0.005], 1000), days)))
    said.clear()
    council.show_replay(journal, said.append)
    assert "within the usual ups and downs" in said[-1]


def test_the_second_idea_on_past_prices_keeps_its_exam_apart(root, monkeypatch):
    days = pd.to_datetime(["2022-06-28", "2023-12-28", "2024-06-27", "2025-06-26"])
    said = []
    council.show_apprentice(pack(pd.Series([0.02, 0.01, -0.01, -0.02], days)), said.append)
    chosen, exam = said[-3:-1]
    assert "up to 2023: +" in chosen and "worst fall 0.0%" in chosen
    assert "its exam:" in exam and "worst fall 3.0%" in exam and "-" in exam.split("exam:")[1]
    assert [line[:4] for line in said[2:6]] == ["2022", "2023", "2024", "2025"]

    def nobody_is_asked(address, timeout):
        raise AssertionError("asked for yields without having prices")

    monkeypatch.setattr(ten_year_yield, "_fetch", nobody_is_asked)
    with pytest.raises(SystemExit, match="no stored prices yet"):
        council.main(["apprentice"])
