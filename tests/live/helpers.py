"""A made up morning for the app's tests: a journal, prices and a clock."""

import json
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from brokers.oanda_market_data import LivePrice
from dashboard.live.facts import Sources
from execution.council.chamber import write_seating
from execution.council.day_table import BAR_SECONDS, build_day_table
from execution.council.journal import Journal
from execution.council.mind import study_market
from execution.instrument_rules import InstrumentRules
from tests.council.helpers import known_at, made_up_candles, small_settings

PAID, UNPAID = "SPX500_USD:US", "EUR_USD:LON"   # one market has money, one has none
SETTINGS = small_settings(PAID, UNPAID)
NEW_YORK = ZoneInfo("America/New_York")
START = 100_000.0
DIGITS = {"SPX500_USD": 1, "EUR_USD": 5}


def learn() -> tuple:
    """(candles, plan) of a quiet Wednesday. This takes a second, so do it once."""
    candles = {
        "SPX500_USD": made_up_candles(31),
        "EUR_USD": made_up_candles(32, price=1.1, move=0.0005),
    }
    plan = {}
    for key, risk in ((PAID, 0.003), (UNPAID, 0.0)):
        market = SETTINGS.market(key)
        table = build_day_table(candles[market.instrument], market.session)
        row = int((table.days == pd.Timestamp("2024-05-22")).argmax())
        study = study_market(market, table, SETTINGS, spread=1e-4, learned_days=row)
        plan[key] = {
            "name": market.name, "design": SETTINGS.design_version, "risk": risk,
            "trust": 0.9 if risk else 0.0, "cost": study.cost,
            "seating": write_seating(study, SETTINGS),
        }
    return candles, json.loads(json.dumps(plan))


class FakeDesk:
    """Answers like a PriceDesk. Nothing after the present moment is known."""

    def __init__(self, candles: dict, clock):
        self.candles, self.clock, self.broken = candles, clock, False
        self.asked = []

    def _ask(self, what):
        self.asked.append(what)
        if self.broken:
            raise RuntimeError("OANDA could not be reached")

    def price(self, instrument: str) -> float:
        return float(known_at(self.candles[instrument], self.clock()).close[-1])

    def quotes(self):
        self._ask("quotes")
        quotes = {}
        for name in self.candles:
            price = self.price(name)
            quotes[name] = LivePrice(name, price * 0.9999, price * 1.0001, self.clock(), True)
        return quotes, {}

    def rules(self):
        self._ask("rules")
        return {
            name: InstrumentRules(name.replace("_", "/"), 1, digits, 0.1, 1e6, 0.05)
            for name, digits in DIGITS.items()
        }

    def half_hours(self, instrument):
        self._ask("half hours")
        return known_at(self.candles[instrument], self.clock())

    def stored(self, instrument):
        self.asked.append("stored")
        return self.candles[instrument]

    def track(self, instrument, opens, closes):
        self._ask("track")
        now = self.clock()
        known = known_at(self.candles[instrument], now)
        inside = (known.time >= opens.timestamp()) & (known.time < closes.timestamp())
        points = [(int(t), float(p)) for t, p in zip(known.time[inside], known.open[inside])]
        if points:
            points.append((min(now, closes).timestamp(), float(known.close[inside][-1])))
        return points


class World:
    """The council at 11:40 in New York, ten minutes after its fourth vote."""

    def __init__(self, folder, candles, plan):
        self.day = pd.Timestamp("2024-05-22")
        self.now = self.mark(4) + timedelta(minutes=10)
        self.running = True
        self.help = "The app starts it in a moment."
        self.desk = FakeDesk(candles, lambda: self.now)
        self.path = folder / "journal.db"
        self.journal = Journal(self.path)
        self.journal.save_plan(self.day, plan)
        for name, value in (
            ("mode", "watch"), ("currency", "CAD"), ("mind_day", "2024-05-22"),
            ("nav", START), ("paper_start", {"nav": START}),
        ):
            self.journal.set_fact(name, value)
        self.beat()

    def beat(self) -> None:
        self.journal.set_fact("heartbeat", self.now)

    def mark(self, slot: int, key: str = PAID) -> datetime:
        session = SETTINGS.market(key).session
        opens = (self.day + pd.Timedelta(hours=session.open_hour)).tz_localize(session.timezone)
        return opens.tz_convert("UTC").to_pydatetime() + timedelta(seconds=BAR_SECONDS * slot)

    def sources(self) -> Sources:
        return Sources(
            journal=self.path, settings=SETTINGS, prices=self.desk,
            is_running=lambda: self.running, help=lambda: self.help,
            clock=lambda: self.now, zone=NEW_YORK,
        )

    def decide(self, slot, action, *, support=-0.3, reason="", key=PAID, late=5, days_ago=0) -> None:
        ago = timedelta(days=days_ago)
        self.journal.decide(
            mode="watch", moment=self.mark(slot, key) - ago + timedelta(seconds=late),
            market=key, day=self.day - ago, slot=slot, support=support,
            wanted=0, action=action, reason=reason, price=5000.0,
        )

    def trade(self, opened, *, closed=None, side=-1, price=5000.0, profit=0.0,
              mode="watch", reason="the votes no longer support it", day=None,
              market=PAID, **why) -> int:
        """A trade of 2 units that risks 100, with its stop 50 points away."""
        trade_id = self.journal.open_trade(
            mode=mode, market=market, pair="SPX500/USD", day=day or self.day, side=side,
            units=2.0, opened=opened, asked_price=price, open_price=price,
            stop_price=price - side * 50, risk_fraction=0.001, risk_amount=100.0,
            request_id=f"{mode}-{market}-{opened.isoformat()}", broker_trade_id="",
            why={"loss_per_unit": 50.0, **why},
        )
        if closed:
            self.journal.close_trade(
                trade_id, closed=closed, close_price=price + side * profit / 2,
                profit=profit, result_r=profit / 100, close_reason=reason,
            )
        return trade_id


def month_end_at_work(world: World) -> None:
    """The second apprentice: done with April, and in the middle of May."""
    day = timedelta(days=1)
    april = world.mark(12) - 28 * day                       # April 24
    for market, side, profit in ((PAID, -1, 60.0), (UNPAID, 1, -20.0), ("DE30_EUR:DE", -1, 5.0)):
        for late, reason in ((0, "next look"), (5, "month end")):
            opened = april + late * day
            world.trade(
                opened, closed=opened + day, side=side, profit=profit, mode="month_end",
                reason=reason, day=opened.date(), market=market, lead=-0.03 * side,
            )
    world.trade(world.mark(2), side=1, mode="month_end", lead=-0.021)


def serve(server) -> None:
    """Run a server in the background, one that can be stopped quickly."""
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    ).start()


def utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)
