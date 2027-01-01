"""Builds the council's parts and connects them. Nothing is decided here.

Watch mode is given a price reader and nothing else, so it has no way to
place an order. Practice mode adds the broker, and only ever the OANDA
practice server: the address is a constant, not a setting.
"""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from brokers.broker_interface import AccountSnapshot
from brokers.oanda_market_data import PRACTICE_BASE_URL, OandaMarketData
from execution.council.critic import judge_execution
from execution.council.history import PriceHistory
from execution.council.journal import Journal
from execution.council.settings import load_settings
from execution.trading_session import utc_now
from services.worker.council_apprentice import Apprentice
from services.worker.council_books import PaperBook, PracticeBook
from services.worker.council_month_end import MonthEndApprentice
from services.worker.council_night import NightShift
from services.worker.council_worker import CouncilWorker

ROOT = Path(__file__).resolve().parents[2]
JOURNAL_NAME = "council_journal.db"
LOCK_NAME = "council_lock.db"
DIRECTIVE = Path("directives") / "council_engine.md"
LEAST_WATCH_DAYS = 5
APPROVAL_WORDS = "I approve practice trading"


def read_credentials() -> dict:
    """The practice account's keys, from .env or the environment."""
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    found = {
        "api_key": os.getenv("OANDA_DEMO_API_KEY", "").strip(),
        "account_id": os.getenv("OANDA_ACCOUNT_ID", "").strip(),
    }
    if not all(found.values()):
        raise SystemExit(
            "OANDA_DEMO_API_KEY and OANDA_ACCOUNT_ID must be set in .env"
        )
    return found


class OnlyOne:
    """Lets a single council work at a time.

    Holds a lock on a small database file. The system frees it when the
    process ends, even after a crash, so it can never be left behind.
    """

    def __init__(self, path):
        self._db = sqlite3.connect(str(path), timeout=0.5, isolation_level=None)
        try:
            self._db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            self._db.close()
            raise SystemExit("Another council is already running.") from exc

    def release(self) -> None:
        self._db.close()


def is_council_running(root=None) -> bool:
    """Does a council hold the lock right now? Looks without taking it."""
    path = Path(root or ROOT) / LOCK_NAME
    if not path.exists():
        return False
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=0)
    try:
        db.execute("SELECT name FROM sqlite_master").fetchall()
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        db.close()


class PaperAccount:
    """A pretend account. It starts at the practice account's size with a
    clean slate, and from then on only paper results change it."""

    def __init__(self, journal: Journal, read_real_account):
        self._journal = journal
        self._read_real_account = read_real_account

    def _start(self) -> dict:
        start = self._journal.fact("paper_start")
        if start is None:
            real = self._read_real_account()
            start = {"nav": real.nav, "currency": real.currency}
            self._journal.set_fact("paper_start", start)
        return start

    def snapshot(self) -> AccountSnapshot:
        start = self._start()
        nav = start["nav"] + sum(
            trade["profit"] for trade in self._journal.finished("watch")
        )
        return AccountSnapshot(
            nav=nav, balance=nav, currency=start["currency"], margin_available=nav
        )

    def drawdown(self, snapshot: AccountSnapshot) -> float:
        value = peak = self._start()["nav"]
        for trade in self._journal.finished("watch"):
            value += trade["profit"]
            peak = max(peak, value)
        return max(0.0, 1 - snapshot.nav / peak)

    def nav_when_day_began(self, now: datetime) -> float:
        today = now.astimezone(timezone.utc).date().isoformat()
        return self._start()["nav"] + sum(
            trade["profit"]
            for trade in self._journal.finished("watch")
            if trade["closed"][:10] < today
        )


class PracticeAccount:
    def __init__(self, broker, drawdown_provider):
        self._broker = broker
        self._drawdown = drawdown_provider

    def snapshot(self) -> AccountSnapshot:
        return self._broker.get_account_snapshot()

    def drawdown(self, snapshot: AccountSnapshot) -> float:
        return self._drawdown.get_drawdown_fraction(snapshot)


def full_days(journal: Journal, settings, mode: str) -> list:
    """Days on which it followed a market it may trade from open to close.

    A holiday, a few minutes of work or a day of another design do not
    count. The first mark of a session may be missing, because nothing is
    ever decided there.
    """
    full = []
    for day in journal.days_at_work(mode):
        if not journal.was_planned_by(settings.design_version, day):
            continue
        plan = journal.plan(day)
        for key, seen in journal.looks(mode, day).items():
            funded = (plan.get(key) or {}).get("risk", 0) > 0
            if funded and seen >= settings.market(key).session.slots - 1:
                full.append(day)
                break
    return full


def missing_for_practice(journal: Journal, settings, root=ROOT) -> list:
    """What still has to happen before practice orders are allowed."""
    missing = []
    directive = Path(root) / DIRECTIVE
    version = f"Design version: {settings.design_version}"
    if not directive.exists():
        missing.append(
            f"there is no {DIRECTIVE.as_posix()} yet, so no directive permits"
            " unattended trading by the council"
        )
    elif version not in directive.read_text(encoding="utf-8"):
        missing.append(
            f"{DIRECTIVE.as_posix()} does not name design version"
            f" {settings.design_version}"
        )
    approval = journal.fact("practice_approval") or {}
    if approval.get("design_version") != settings.design_version:
        missing.append(
            "practice trading with this design has not been approved, run:"
            " python council.py approve"
        )
    watched = full_days(journal, settings, "watch")
    if len(watched) < LEAST_WATCH_DAYS:
        missing.append(
            f"{len(watched)} of {LEAST_WATCH_DAYS} full days in watch mode"
        )
    gaps = [
        gap
        for review in journal.reviews(limit=250)
        if journal.was_planned_by(settings.design_version, review["day"])
        for gap in review["facts"]["gaps"].values()
    ]
    verdict = judge_execution(gaps)
    if verdict.brake < 1:
        missing.append(f"the paper record is not clean: {verdict.reason}")
    return missing


def build(mode: str, *, root=ROOT, say=print) -> tuple:
    """Returns (worker, close). mode is "watch" or "practice"."""
    if mode not in ("watch", "practice"):
        raise ValueError("mode must be watch or practice")
    root, settings, keys = Path(root), load_settings(), read_credentials()
    lock = OnlyOne(root / LOCK_NAME)
    journal = Journal(root / JOURNAL_NAME)
    market_data = OandaMarketData(**keys)
    owned = [journal]

    if mode == "watch":
        account = PaperAccount(journal, market_data.account)
        book = PaperBook(
            stop_slippage=settings.costs["stop_slippage"],
            nav_when_day_began=account.nav_when_day_began,
        )
    else:
        missing = missing_for_practice(journal, settings, root)
        if missing:
            raise SystemExit(
                "Practice mode is not allowed yet:\n  - " + "\n  - ".join(missing)
            )
        account, book, more = _practice_parts(keys, root)
        owned += more

    night = NightShift(
        settings=settings,
        history=PriceHistory(),
        market_data=market_data,
        journal=journal,
        account=account,
        mode=mode,
        clock=utc_now,
        say=say,
    )
    worker = CouncilWorker(
        settings=settings,
        market_data=market_data,
        history=night.history,
        journal=journal,
        book=book,
        account=account,
        learn=night.learn,
        review=night.review,
        rules=market_data.instrument_rules(),
        month_end=MonthEndApprentice(
            settings=settings,
            journal=journal,
            history=night.history,
            market_data=market_data,
            account=account,
            say=say,
        ),
        say=say,
    )
    worker.apprentice = Apprentice(
        settings=settings,
        journal=journal,
        market_data=market_data,
        candles=worker.candles,
        rules=worker.rules,
        account=account,
        stop_slippage=settings.costs["stop_slippage"],
        say=say,
    )

    def close():
        for part in owned:
            part.close()
        lock.release()

    return worker, close


def _practice_parts(keys: dict, root: Path) -> tuple:
    """The project's approved order path, exactly as the dashboard uses it."""
    from brokers.oanda_broker import OandaBroker
    from execution.persistent_drawdown_provider import (
        PersistentHighWaterDrawdownProvider,
    )
    from execution.persistent_start_of_day_nav_provider import (
        PersistentStartOfDayNavProvider,
    )
    from execution.persistent_trade_state_manager import (
        PersistentTradeStateManager,
    )
    from execution.trade_orchestrator import TradeOrchestrator

    broker = OandaBroker(base_url=PRACTICE_BASE_URL, **keys)
    ledger = PersistentTradeStateManager(db_path=str(root / "dry_run_sustained.db"))
    drawdown = PersistentHighWaterDrawdownProvider(
        db_path=str(root / "drawdown_high_water.db"), account_id=keys["account_id"]
    )
    day_start = PersistentStartOfDayNavProvider(
        db_path=str(root / "start_of_day_nav.db"), account_id=keys["account_id"]
    )
    orchestrator = TradeOrchestrator(broker, start_of_day_nav_provider=day_start)
    orchestrator.reconcile_pending_trades(ledger)
    return (
        PracticeAccount(broker, drawdown),
        PracticeBook(broker=broker, orchestrator=orchestrator, ledger=ledger),
        [ledger, drawdown, day_start],
    )
