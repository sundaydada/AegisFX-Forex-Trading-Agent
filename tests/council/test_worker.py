"""The council at work in a made up market, from the first look to the last.

No network, no files outside a temporary folder, and no real broker.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from brokers.broker_interface import AccountSnapshot
from brokers.oanda_market_data import LivePrice
from execution import trading_control
from execution.council.critic import Verdict
from execution.council.history import PriceHistory
from execution.council.journal import Journal
from execution.council.settings import load_settings
from execution.instrument_rules import InstrumentRules
from execution.persistent_start_of_day_nav_provider import PersistentStartOfDayNavProvider
from execution.persistent_trade_state_manager import PersistentTradeStateManager
from execution.trade_orchestrator import TradeOrchestrator
from services.worker import council_night
from services.worker.council_books import PaperBook, PracticeBook
from services.worker.council_night import NightShift
from services.worker.council_wiring import PaperAccount
from services.worker.council_worker import CouncilWorker, trading_day
from tests.council.helpers import made_up_candles, seen_at, small_settings

KEY = "SPX500_USD:US"
SETTINGS = small_settings(KEY)
CANDLES = made_up_candles(21, end="2024-07-01", spread=0.0001)
RULES = {"SPX500_USD": InstrumentRules("SPX500/USD", 2, 1, 0.01, 1000.0, 0.12)}
RATE = 1.4  # one US dollar is worth 1.40 in the account's currency


class World:
    """One moment in a made up market, shared by every fake."""

    def __init__(self):
        self.now = None
        self.spread = 0.0001
        self.tradeable = True
        self.unreadable = ()

    def candles(self, instrument, *, start):
        if instrument in self.unreadable:
            raise RuntimeError("no answer from OANDA")
        return [r for r in seen_at(CANDLES, self.now) if r[0] >= start.timestamp()]

    @property
    def price(self):
        begun = np.flatnonzero(CANDLES.time <= self.now.timestamp())[-1]
        return CANDLES.open[begun]

    def prices(self, instruments):
        half = self.price * self.spread / 2
        quote = LivePrice("SPX500_USD", self.price - half, self.price + half, self.now, self.tradeable)
        return {"SPX500_USD": quote}, {"USD": RATE}


class FakeBroker:
    """Fills at the asked price and holds stops, like the practice server."""

    def __init__(self, world):
        self.world, self.trades, self.orders = world, {}, []
        self.lose_answers = self.refuse_close = False
        self.silent_after_order = self.silent = 0  # questions left without an answer

    def _stamp(self):
        return self.world.now.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")

    def place_order(self, order):
        self.orders.append(order)
        quote = self.world.prices([])[0]["SPX500_USD"]
        side = 1 if order["direction"] == "Long" else -1
        trade_id = str(100 + len(self.orders))
        self.trades[trade_id] = dict(
            broker_trade_id=trade_id, currency_pair=order["currency_pair"],
            direction=order["direction"], units=order["position_size"], side=side,
            open_price=quote.ask if side > 0 else quote.bid, open_time=self._stamp(),
            stop=order["stop_loss_price"], state="OPEN",
        )
        if self.lose_answers:
            self.silent = self.silent_after_order
            return {"execution_status": "Unknown", "reason": "no clear answer"}
        return {
            "execution_status": "Filled", "broker_trade_id": trade_id,
            "fill_price": self.trades[trade_id]["open_price"], "timestamp": self._stamp(),
        }

    def open_now(self):
        return [t for t in self.trades.values() if t["state"] == "OPEN"]

    def get_open_trades(self):
        if self.silent:
            self.silent -= 1
            raise RuntimeError("OANDA did not answer: timed out")
        return self.open_now()

    def _finish(self, trade, price):
        gain = trade["side"] * (price - trade["open_price"]) * trade["units"] * RATE
        trade.update(
            state="CLOSED", average_close_price=price, close_time=self._stamp(), realized_pl=gain
        )

    def close_position(self, pair, units, direction, units_precision=0):
        if self.refuse_close:
            return {"status": "FAILED", "reason": "MARKET_HALTED"}
        assert units_precision == 2
        (trade,) = [t for t in self.open_now() if t["direction"] == direction]
        assert trade["units"] == units
        quote = self.world.prices([])[0]["SPX500_USD"]
        self._finish(trade, quote.bid if trade["side"] > 0 else quote.ask)
        return {"status": "SUCCESS", "close_price": trade["average_close_price"], "timestamp": self._stamp()}

    def hit_stops(self):
        """The broker watches its stops all the time, awake or not."""
        now = self.world.now.timestamp()
        for trade in self.open_now():
            opened = datetime.fromisoformat(trade["open_time"][:19]).replace(tzinfo=timezone.utc)
            seen = (CANDLES.time + 1800 <= now) & (CANDLES.time + 1800 > opened.timestamp())
            touched = CANDLES.low[seen] <= trade["stop"] if trade["side"] > 0 else CANDLES.high[seen] >= trade["stop"]
            if touched.any():
                self._finish(trade, trade["stop"])

    def get_trade_details(self, trade_id, currency_pair):
        return {"lookup_status": "FOUND", **self.trades[trade_id]}


class PlainAccount:
    def __init__(self, broker=None):
        self.broker, self.fall = broker, 0.0

    def snapshot(self):
        done = [t["realized_pl"] for t in self.broker.trades.values() if t["state"] == "CLOSED"]
        nav = 100_000.0 + sum(done)
        return AccountSnapshot(nav, nav, "CAD", nav)

    def drawdown(self, snapshot):
        return self.fall


class Desk:
    """Everything a worker needs, with a clock the test can move."""

    def __init__(self, folder, monkeypatch, mode="watch", settings=SETTINGS):
        self.settings = settings
        monkeypatch.setattr(council_night, "load_settings", lambda: self.settings)
        monkeypatch.setattr(trading_control, "is_trading_enabled", lambda: True)
        self.world, self.folder, self.mode = World(), folder, mode
        self.history = PriceHistory(folder / "prices")
        self.history.update = self._download
        self.journal = Journal(folder / "journal.db")
        self.broker, self.owned = FakeBroker(self.world), [self.journal]
        if mode == "watch":
            self.account = PaperAccount(
                self.journal, lambda: AccountSnapshot(100_000.0, 100_000.0, "CAD", 1.0)
            )
            self.book = PaperBook(
                stop_slippage=5e-5, nav_when_day_began=self.account.nav_when_day_began
            )
        else:
            self.account = PlainAccount(self.broker)
            ledger = PersistentTradeStateManager(db_path=str(folder / "ledger.db"))
            day_start = PersistentStartOfDayNavProvider(
                db_path=str(folder / "day.db"), account_id="test",
                clock=lambda: self.world.now,
            )
            self.owned += [ledger, day_start]
            self.ledger = ledger
            self.orchestrator = TradeOrchestrator(
                self.broker, start_of_day_nav_provider=day_start
            )
            self.book = PracticeBook(
                broker=self.broker, orchestrator=self.orchestrator, ledger=ledger
            )
        self.start()

    def _download(self, name, source):
        """The cache may only ever hold candles that are already finished."""
        finished = CANDLES.time + 1800 <= self.world.now.timestamp()
        self.history.save(name, CANDLES.take(finished))

    def start(self):
        """A fresh worker, as after a restart. Only journal and broker remain."""
        night = NightShift(
            settings=self.settings, history=self.history, market_data=self.world,
            journal=self.journal, account=self.account, mode=self.mode, processes=1,
            clock=lambda: self.world.now, say=lambda words: None,
        )

        def learn(day):
            mind = night.learn(day)
            only_the_first = np.eye(len(self.settings.markets))[0]
            return replace(mind, beliefs=replace(mind.beliefs, trust=only_the_first))

        self.worker = CouncilWorker(
            settings=self.settings, market_data=self.world, history=self.history,
            journal=self.journal, book=self.book, account=self.account, learn=learn,
            review=night.review, rules=RULES, clock=lambda: self.world.now,
            say=lambda words: None,
        )

    def look(self, moment):
        self.world.now = moment
        if self.mode == "practice":
            self.broker.hit_stops()
        self.worker.tick(moment)

    def live_through(self, first, days, *, late=5):
        """Look at the market at every half hour mark, evening included."""
        moment = pd.Timestamp(first, tz="America/New_York") + pd.Timedelta(hours=9.5)
        for _ in range(days):
            if moment.dayofweek < 5:
                for slot in range(15):
                    self.look((moment + pd.Timedelta(minutes=30 * slot, seconds=late))
                              .tz_convert("UTC").to_pydatetime())
                self.look((moment + pd.Timedelta(hours=8.5)).tz_convert("UTC").to_pydatetime())
            moment += pd.Timedelta(days=1)

    def close(self):
        for part in self.owned:
            part.close()


@pytest.fixture
def make_desk(tmp_path, monkeypatch):
    made = []

    def make(mode="watch", **options):
        folder = tmp_path / str(len(made))
        folder.mkdir()
        made.append(Desk(folder, monkeypatch, mode, **options))
        return made[-1]

    yield make
    for desk in made:
        desk.close()


def _by_day(trades):
    result = {}
    for trade in trades:
        result[trade["day"]] = result.get(trade["day"], 0.0) + trade["result_r"]
    return result


@pytest.mark.parametrize("mode", ["watch", "practice"])
def test_two_weeks_of_work_match_the_replay(make_desk, mode):
    """The heart of it: what the worker does is what the replay promised."""
    desk = make_desk(mode)
    desk.live_through("2024-06-03", 14)
    trades = desk.journal.finished(mode)
    assert len(trades) >= 5 and not desk.journal.open_trades(mode)

    study = desk.worker.mind.studies[KEY]
    real, compared = _by_day(trades), 0
    for row, day in enumerate(study.days):
        if day < pd.Timestamp("2024-06-03"):
            continue
        name = str(day.date())
        assert (name in real) == (study.trades[row] > 0), name
        if name in real:
            assert real[name] == pytest.approx(study.results[row], abs=0.06), name
            compared += 1
    assert compared >= 5

    # Every trade stayed inside the plan, and every full day has its review.
    for trade in trades:
        assert trade["risk_amount"] <= 100_000 * 1.05 * trade["risk_fraction"]
        assert trade["risk_fraction"] <= 0.005
        assert (trade["open_price"] - trade["stop_price"]) * trade["side"] > 0
    reviews = desk.journal.reviews()
    assert len(reviews) == 10
    assert not [n for n in desk.journal.notes() if n["level"] == "problem"]
    gaps = [g for r in reviews for g in r["facts"]["gaps"].values()]
    assert len(gaps) >= 5 and max(map(abs, gaps)) < 0.06
    if mode == "practice":
        assert not desk.broker.get_open_trades()
        assert {t["status"] for t in desk.ledger.get_all_trades()} == {"CLOSED"}
        assert all(o["units_precision"] == 2 for o in desk.broker.orders)
        assert sum(t["profit"] for t in trades) == pytest.approx(
            sum(t["realized_pl"] for t in desk.broker.trades.values())
        )


def _first_trade(desk, first="2024-06-03", days=10):
    """Moves the clock mark by mark until a trade is open."""
    moment = pd.Timestamp(first, tz="America/New_York") + pd.Timedelta(hours=9.5)
    for _ in range(days):
        if moment.dayofweek < 5:
            for slot in range(13):
                now = (moment + pd.Timedelta(minutes=30 * slot, seconds=5)).tz_convert("UTC").to_pydatetime()
                desk.look(now)
                held = desk.journal.open_trades(desk.mode)
                if held:
                    return held[0], now
        moment += pd.Timedelta(days=1)
    raise AssertionError("the made up market never gave a trade")


def test_a_restart_in_the_middle_of_a_trade_changes_nothing(make_desk):
    steady, restarted = make_desk(), make_desk()
    trade, now = _first_trade(steady)
    _first_trade(restarted)
    restarted.start()
    day = pd.Timestamp(trade["day"])
    for desk in (steady, restarted):
        desk.live_through(day, 1)
    keep = ("day", "side", "units", "open_price", "close_price", "close_reason", "result_r")
    ours, theirs = (
        [{k: t[k] for k in keep} for t in d.journal.finished("watch")] for d in (steady, restarted)
    )
    assert ours == theirs and ours


def test_a_late_look_does_not_enter(make_desk):
    on_time, late = make_desk(), make_desk()
    trade, now = _first_trade(on_time)
    late.look(now + timedelta(minutes=6))
    assert not late.journal.open_trades("watch")
    (decision,) = late.journal.decisions(limit=1)
    assert decision["action"] == "skips" and "too late" in decision["reason"]


@pytest.mark.parametrize(
    "trouble, words",
    [
        (lambda d: setattr(d.world, "spread", 0.003), "spread is far wider"),
        (lambda d: setattr(d.world, "tradeable", False), "not open for trading"),
        (lambda d: setattr(d.account, "drawdown", lambda s: 0.1001), "maximum loss"),
        (lambda d: d.journal.open_trade(
            why={}, opened=datetime(2024, 6, 3, tzinfo=timezone.utc), day="2099-01-01",
            mode="watch", market="JP225_USD:US", pair="JP225/USD", side=1, units=1,
            asked_price=1, open_price=1, stop_price=0.5, risk_fraction=0.01, risk_amount=990,
            request_id="other", broker_trade_id=""), "already use the allowed risk"),
        (lambda d: _brake(d), "the critic has stopped all new trades"),
    ],
)
def test_reasons_to_stay_out(make_desk, monkeypatch, trouble, words):
    good, bad = make_desk(), make_desk()
    _, now = _first_trade(good)
    monkeypatch.setattr(CouncilWorker, "_look_after_trades", lambda self, now: None)
    trouble(bad)
    bad.look(now)
    (decision,) = bad.journal.decisions(limit=1)
    assert decision["action"] == "skips" and words in decision["reason"]


def _brake(desk):
    learn, stop = desk.worker.learn, Verdict(0.0, "real trades do worse", 12, -0.5)
    desk.worker.learn = lambda day: replace(learn(day), verdict=stop)


def test_paper_trading_also_stops_after_a_two_percent_day(make_desk):
    good, bad = make_desk(), make_desk()
    _, now = _first_trade(good)
    bad.account._start()
    lost = bad.journal.open_trade(
        why={}, opened=now, day=now.date(), mode="watch", market=KEY, pair="SPX500/USD",
        side=1, units=1, asked_price=1, open_price=1, stop_price=0.5, risk_fraction=0.005,
        risk_amount=500, request_id="bad morning", broker_trade_id="",
    )
    bad.journal.close_trade(
        lost, closed=now, close_price=1, profit=-2001.0, result_r=-4, close_reason="stop"
    )
    bad.look(now)
    (decision,) = bad.journal.decisions(limit=1)
    assert decision["action"] == "refused" and "Daily-loss" in decision["reason"]


def test_nothing_is_held_after_the_session_even_if_every_mark_was_missed(make_desk):
    desk = make_desk()
    trade, now = _first_trade(desk)
    evening = pd.Timestamp(trade["day"], tz="America/New_York") + pd.Timedelta(hours=16, minutes=1)
    desk.world.candles = lambda *a, **k: []  # and even without new candles
    desk.look(evening.tz_convert("UTC").to_pydatetime())
    (done,) = desk.journal.finished("watch")
    assert done["close_reason"] == "the session ended"


def _evening_of(trade):
    """One minute after the session in which this trade was opened."""
    close = pd.Timestamp(trade["day"], tz="America/New_York") + pd.Timedelta(hours=16, minutes=1)
    return close.tz_convert("UTC").to_pydatetime()


@pytest.mark.parametrize("mode", ["watch", "practice"])
def test_leaving_never_waits_for_learning(make_desk, mode):
    """A restart while OANDA's price history cannot be downloaded."""
    desk = make_desk(mode)
    trade, _ = _first_trade(desk)
    desk.start()

    def no_network(day):
        raise RuntimeError("OANDA could not be reached")

    desk.worker.learn = no_network
    with pytest.raises(RuntimeError, match="could not be reached"):
        desk.look(_evening_of(trade))
    assert not desk.journal.open_trades(mode)
    assert not (mode == "practice" and desk.broker.get_open_trades())


def test_one_stubborn_trade_does_not_keep_another_open(make_desk):
    desk = make_desk()
    trade, now = _first_trade(desk)
    stubborn = desk.journal.open_trade(
        why={}, opened=now, day=trade["day"], mode="watch", market="US30_USD:US",
        pair="US30/USD", side=1, units=1, asked_price=1, open_price=1, stop_price=0.5,
        risk_fraction=0.001, risk_amount=1, request_id="stubborn", broker_trade_id="",
    )
    real_book = desk.book.close

    def close(which, *rest):
        if which["id"] == stubborn:
            raise RuntimeError("no answer")
        return real_book(which, *rest)

    # The stubborn one comes first, so it is asked before the other.
    desk.book.close = close
    in_order = desk.journal.open_trades
    desk.journal.open_trades = lambda mode: in_order(mode)[::-1]
    desk.world.prices = _any_price(desk.world.prices)
    desk.worker.rules = {**RULES, "US30_USD": RULES["SPX500_USD"]}
    markets = desk.worker.settings.markets + (load_settings().market("US30_USD:US"),)
    desk.worker.settings = replace(desk.worker.settings, markets=markets)
    with pytest.raises(RuntimeError, match="US30_USD:US: no answer"):
        desk.look(_evening_of(trade))
    assert [t["id"] for t in desk.journal.open_trades("watch")] == [stubborn]


def test_one_unreadable_market_does_not_silence_the_others(make_desk):
    both = small_settings("US30_USD:US", KEY)
    both = replace(both, markets=both.markets[::-1])
    alone = make_desk()
    alone.live_through("2024-06-03", 5)
    ours = [t["request_id"] for t in alone.journal.finished("watch")]

    # Whichever of the two comes first in the list, the other keeps working.
    for markets in (both.markets, both.markets[::-1]):
        desk = make_desk(settings=replace(both, markets=markets))
        trusted = [float(m.key == KEY) for m in markets]
        learn = desk.worker.learn
        desk.worker.learn = lambda day: _trusting(learn(day), trusted)
        desk.world.unreadable = ("US30_USD",)
        desk.live_through("2024-06-03", 5)
        assert [t["request_id"] for t in desk.journal.finished("watch")] == ours and ours
        problems = [n["words"] for n in desk.journal.notes() if n["level"] == "problem"]
        assert problems == ["No answer for Dow Jones 30: no answer from OANDA"] * 5


def _trusting(mind, trust):
    return replace(mind, beliefs=replace(mind.beliefs, trust=np.array(trust)))


def test_two_unreadable_markets_end_the_look(make_desk):
    both = small_settings(KEY, "US30_USD:US")
    desk = make_desk(settings=both)
    desk.world.unreadable = ("SPX500_USD", "US30_USD")
    with pytest.raises(RuntimeError, match="S&P 500: no answer.*Dow Jones 30: no answer"):
        desk.look(datetime(2024, 6, 3, 15, 0, 5, tzinfo=timezone.utc))
    assert not desk.journal.decisions()


def test_after_learning_the_clock_is_read_again(make_desk):
    good, slow = make_desk(), make_desk()
    _, now = _first_trade(good)
    learn = slow.worker.learn

    def slowly(day):
        slow.world.now += timedelta(minutes=6)
        return learn(day)

    slow.worker.learn = slowly
    slow.look(now)
    assert not slow.journal.open_trades("watch")
    (decision,) = slow.journal.decisions(limit=1)
    assert "too late" in decision["reason"]


@pytest.mark.parametrize(
    "support, trades, reason",
    [
        (-0.49872, 0, "49.9% net support for selling, a trade needs 50%"),
        (0.3, 1, "30.0% net support for buying, a trade needs 50%"),
        (0.0, 0, "no votes for a trade"),
        (0.9, 3, "it has made all the trades allowed for one day"),
    ],
)
def test_the_reason_for_waiting_says_how_close_it_was(make_desk, support, trades, reason):
    opinion = SimpleNamespace(support=support, trades_today=trades)
    assert make_desk().worker._why_wait(opinion) == reason


def test_trades_of_another_design_are_not_compared_with_this_one(make_desk):
    desk = make_desk()
    desk.live_through("2024-06-03", 5)
    night, studies = desk.worker.review.__self__, desk.worker.mind.studies
    assert night._gaps(studies)
    for day in [review["day"] for review in desk.journal.reviews()]:
        rows = desk.journal.plan(day)
        desk.journal.save_plan(day, {k: {**row, "design": "1.0"} for k, row in rows.items()})
    assert night._gaps(studies) == []


@pytest.mark.parametrize(
    "side, support, note, reason",
    [
        (1, 0.1, "no new trades on Friday afternoon", "the votes no longer support it"),
        (-1, 0.6, "", "the votes no longer support it"),
        (1, 0.8, "flat before the weekend", "flat before the weekend"),
        (-1, -0.8, "", "in today's replay this trade has already ended"),
    ],
)
def test_the_reason_for_leaving_is_the_real_one(make_desk, side, support, note, reason):
    opinion = SimpleNamespace(support=support, note=note)
    assert make_desk().worker._why_leave(side, opinion) == reason


def _any_price(prices):
    """The same price under every name."""
    def answer(instruments):
        (quote,), rates = prices([])[0].values(), prices([])[1]
        return {name: quote for name in instruments}, rates
    return answer


def test_a_failing_apprentice_does_not_disturb_the_council(make_desk):
    class Clumsy:
        looks = 0

        def look(self, now):
            self.looks += 1
            raise RuntimeError("dropped the pencil")

    alone, helped = make_desk(), make_desk()
    helped.worker.apprentice = Clumsy()
    for desk in (alone, helped):
        desk.live_through("2024-06-03", 5)
    keep = ("day", "side", "units", "open_price", "close_price", "result_r")
    ours, theirs = (
        [{k: t[k] for k in keep} for t in d.journal.finished("watch")] for d in (alone, helped)
    )
    assert ours == theirs and ours
    assert helped.worker.apprentice.looks > 50
    notes = [n for n in helped.journal.notes() if n["level"] == "problem"]
    assert {n["words"] for n in notes} == {"The apprentice failed: dropped the pencil"}
    assert len(notes) <= 6  # once a day, not at every look


def test_the_month_end_apprentice_works_before_each_review_and_disturbs_nobody(make_desk):
    desk, order = make_desk(), []
    review = desk.worker.review

    class Clumsy:
        def catch_up(self, now):
            order.append("apprentice")
            raise RuntimeError("the bond yields could not be read")

    desk.worker.month_end = Clumsy()
    desk.worker.review = lambda mind: (order.append("review"), review(mind))
    desk.live_through("2024-06-03", 3)
    # Once at the start and once on each of the three evenings.
    assert order == ["apprentice", "review"] * 4
    assert desk.journal.finished("watch") and len(desk.journal.reviews()) == 3
    notes = [n["words"] for n in desk.journal.notes() if n["level"] == "problem"]
    assert set(notes) == {
        "The month end apprentice failed: the bond yields could not be read"
    }
    assert "How are my apprentices doing?" in desk.journal.reviews()[0]["story"]


# With the practice broker

def test_a_refused_close_is_tried_again_until_it_works(make_desk):
    desk = make_desk("practice")
    trade, now = _first_trade(desk)
    desk.broker.refuse_close = True
    evening = pd.Timestamp(trade["day"], tz="America/New_York") + pd.Timedelta(hours=16, minutes=1)
    after = evening.tz_convert("UTC").to_pydatetime()
    for second in (0, 5, 10):
        desk.look(after + timedelta(seconds=second))
    problems = [n for n in desk.journal.notes() if n["level"] == "problem"]
    assert len(problems) == 1 and "keep trying" in problems[0]["words"]
    desk.broker.refuse_close = False
    desk.look(after + timedelta(seconds=15))
    assert not desk.broker.get_open_trades()
    assert not desk.journal.open_trades("practice")


@pytest.mark.parametrize("silent", [0, 1])
def test_a_close_whose_answer_got_lost_is_settled_by_the_broker(make_desk, silent):
    """silent is the number of questions after the close without an answer."""
    desk = make_desk("practice")
    trade, now = _first_trade(desk)
    close_position, details = desk.broker.close_position, desk.broker.get_trade_details

    def lose_answer(*args, **kwargs):
        if not desk.broker.open_now():
            return {"status": "FAILED", "reason": "nothing to reduce"}
        close_position(*args, **kwargs)
        desk.broker.silent = silent
        return {"status": "UNKNOWN", "reason": "no clear answer"}

    def look_up(*args, **kwargs):
        if desk.broker.silent:
            desk.broker.silent -= 1
            return {"lookup_status": "ERROR", "reason": "timed out"}
        return details(*args, **kwargs)

    desk.broker.close_position, desk.broker.get_trade_details = lose_answer, look_up
    evening = pd.Timestamp(trade["day"], tz="America/New_York") + pd.Timedelta(hours=16, minutes=1)
    after = evening.tz_convert("UTC").to_pydatetime()
    for second in (0, 5, 40) if silent else (0,):
        desk.look(after + timedelta(seconds=second))
    assert not desk.broker.open_now() and not desk.journal.open_trades("practice")
    (closed,) = desk.journal.finished("practice")
    (there,) = desk.broker.trades.values()
    assert closed["profit"] == there["realized_pl"]
    assert {row["status"] for row in desk.ledger.get_all_trades()} == {"CLOSED"}
    if not silent:  # the critic would blame the stop for a loss
        assert closed["close_reason"] == "the session ended"


@pytest.mark.parametrize("raises", [False, True])
def test_an_order_whose_answer_got_lost_is_not_left_alone(make_desk, raises):
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    bad.broker.lose_answers = True
    place_order = bad.broker.place_order

    def break_off(order):
        place_order(order)
        raise ConnectionError("cut")

    if raises:  # not from this broker any more, but it must be safe too
        bad.broker.place_order = break_off
    bad.look(now)
    assert len(bad.broker.orders) == 1
    assert not bad.broker.get_open_trades()  # found and closed at once
    assert not bad.journal.open_trades("practice")
    (decision,) = bad.journal.decisions(limit=1)
    assert decision["action"] == "refused" and "was closed" in decision["reason"]


def test_a_lost_order_is_found_when_the_connection_returns(make_desk):
    """The order was filled, but the line went dead for a few seconds."""
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    bad.broker.lose_answers, bad.broker.silent_after_order = True, 2
    bad.look(now)
    assert len(bad.broker.open_now()) == 1  # filled, and nobody knows
    with pytest.raises(RuntimeError, match="timed out"):
        bad.look(now + timedelta(seconds=5))
    bad.look(now + timedelta(seconds=10))
    assert not bad.broker.open_now() and len(bad.broker.orders) == 1
    assert not bad.journal.open_trades("practice")
    (decision,) = bad.journal.decisions(limit=1)
    assert decision["action"] == "refused" and "was closed" in decision["reason"]


def test_an_order_that_is_filled_late_is_found_too(make_desk):
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    bad.broker.lose_answers = True
    place_order = bad.broker.place_order

    def slow_server(order):
        answer = place_order(order)
        bad.broker.trades["101"]["state"] = "ON ITS WAY"
        return answer

    bad.broker.place_order = slow_server
    bad.look(now)
    bad.broker.trades["101"]["state"] = "OPEN"
    bad.look(now + timedelta(seconds=20))
    assert not bad.broker.open_now()


@pytest.mark.parametrize("stopped", [False, True])
def test_a_crash_right_after_an_order_leaves_nothing_behind(make_desk, monkeypatch, stopped):
    """Also when its stop is hit before the council is started again."""
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)

    def crash(*anything):
        raise KeyboardInterrupt

    with monkeypatch.context() as moment:
        moment.setattr(CouncilWorker, "_remember", crash)
        with pytest.raises(KeyboardInterrupt):
            bad.look(now)
    (orphan,) = bad.broker.open_now()
    assert not bad.journal.open_trades("practice")
    if stopped:
        bad.broker._finish(orphan, orphan["stop"])
    bad.start()
    for seconds in (400, 430):  # too late to decide this mark again
        bad.look(now + timedelta(seconds=seconds))
    assert not bad.broker.open_now() and len(bad.broker.orders) == 1
    assert not bad.journal.open_trades("practice")
    assert {trade["status"] for trade in bad.ledger.get_all_trades()} == {"CLOSED"}


def test_a_trade_that_is_written_down_is_never_taken_for_a_lost_order(make_desk):
    """A crash after writing the trade down, but before crossing off the order."""
    desk = make_desk("practice")
    sent, set_fact = {}, desk.journal.set_fact

    def listen(name, value):
        if value and name.startswith("order on its way"):
            sent[name] = value
        set_fact(name, value)

    desk.journal.set_fact = listen
    trade, now = _first_trade(desk)
    ((name, value),) = sent.items()
    set_fact(name, value)
    desk.start()
    desk.look(now + timedelta(seconds=30))
    assert [t["id"] for t in desk.journal.open_trades("practice")] == [trade["id"]]
    assert len(desk.broker.open_now()) == 1
    assert {trade["status"] for trade in desk.ledger.get_all_trades()} == {"FILLED"}


def test_a_stranger_at_the_broker_blocks_new_trades(make_desk):
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    bad.world.now = now
    bad.broker.trades["7"] = {
        "broker_trade_id": "7", "currency_pair": "USD/CAD", "direction": "Long", "units": 1000,
        "open_time": "2024-06-01T00:00:00Z", "state": "OPEN", "side": 1, "stop": 0,
    }
    bad.worker.tick(now)
    assert not bad.broker.orders
    (decision,) = bad.journal.decisions(limit=1)
    assert "did not open" in decision["reason"]


def test_the_operator_switch_stops_practice_orders(make_desk, monkeypatch):
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    monkeypatch.setattr(trading_control, "is_trading_enabled", lambda: False)
    bad.look(now)
    assert not bad.broker.orders
    (decision,) = bad.journal.decisions(limit=1)
    assert "switched off" in decision["reason"]


def test_the_orchestrator_has_the_last_word(make_desk, monkeypatch):
    """Even a worker that ignores the limits cannot get past the project's."""
    good, bad = make_desk("practice"), make_desk("practice")
    _, now = _first_trade(good)
    monkeypatch.setattr(CouncilWorker, "_planned_risk", lambda self, market, fall: 0.02)
    monkeypatch.setattr(CouncilWorker, "_room_left", lambda self, market, nav: 1.0)
    bad.look(now)
    assert not bad.broker.orders
    (decision,) = bad.journal.decisions(limit=1)
    assert decision["action"] == "refused"


# The clock and the loop

@pytest.mark.parametrize(
    "now, day",
    [
        (datetime(2026, 12, 31, 14, 0), "2026-12-31"),
        (datetime(2026, 12, 31, 21, 39), "2026-12-31"),
        (datetime(2026, 12, 31, 21, 40), "2027-01-01"),
        (datetime(2027, 1, 1, 22, 0), "2027-01-04"),   # Friday evening
        (datetime(2027, 1, 2, 9, 0), "2027-01-04"),    # Saturday
        (datetime(2027, 1, 3, 23, 30), "2027-01-04"),  # Sunday evening
    ],
)
def test_the_day_the_council_prepares_for(now, day):
    assert trading_day(now.replace(tzinfo=timezone.utc)) == pd.Timestamp(day)


def test_a_failed_evening_is_done_again(make_desk):
    desk = make_desk()
    morning = datetime(2024, 6, 3, 13, 30, 5, tzinfo=timezone.utc)
    evening = datetime(2024, 6, 3, 21, 40, 5, tzinfo=timezone.utc)
    desk.look(morning)
    review, desk.worker.review = desk.worker.review, _no_answer
    with pytest.raises(RuntimeError, match="no answer"):
        desk.look(evening)
    assert not desk.journal.reviews() and not desk.journal.plan("2024-06-04")
    desk.worker.review = review
    desk.look(evening + timedelta(seconds=5))
    assert [r["day"] for r in desk.journal.reviews()] == ["2024-06-03"]
    assert desk.journal.plan("2024-06-04")


def _no_answer(*anything):
    raise RuntimeError("no answer")


def test_one_failed_look_does_not_end_the_day(make_desk):
    desk = make_desk()
    desk.world.now = datetime(2024, 6, 4, 3, 0, tzinfo=timezone.utc)
    looks, pauses = [], []

    def tick(now):
        looks.append(now)
        if len(looks) <= 12:
            raise RuntimeError("OANDA could not be reached")

    desk.worker.tick = tick
    desk.worker.run(sleep=pauses.append, keep_going=lambda: len(looks) < 14)
    notes = [n["words"] for n in desk.journal.notes()]
    assert len(notes) == 2  # the first failure and the tenth, not all twelve
    assert max(pauses) <= 60 and pauses[-1] == 5.0
