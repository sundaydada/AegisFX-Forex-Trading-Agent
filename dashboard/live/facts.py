"""What the app shows about today, as plain data.

Everything here only reads. The journal is opened read only, and prices come
from a reader that cannot place orders. Moments are seconds since 1970, days
are texts like 2026-12-31, and all words come from words.py.
"""

import math
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dashboard.live import words
from dashboard.live.daymap import clock_of_day, draw_day, half_hour_track, seconds
from execution.council.calendar import closed_all_day
from execution.council.chamber import hold_sitting
from execution.council.critic import judge_edge
from execution.council.day_table import BAR_SECONDS
from execution.council.journal import Journal
from execution.council.live import TAIL_DAYS, read_clock
from execution.council.replay import unpack
from execution.risk_budget import HALT_DRAWDOWN_FRACTION
from execution.trading_session import utc_now
from services.worker.council_books import result_at
from services.worker.council_month_end import month_ends

APPRENTICE = "apprentice"
_QUIET_SECONDS = 60          # the council writes a sign of life every few seconds
_LOOK_AHEAD_DAYS = 12
_DAYS_TO_TRY = 6             # holidays and weekends have plans but no prices
_LOG_LENGTH = 60
_LONG_AGO = timedelta(days=TAIL_DAYS // 3)
_MISSED = ("skips", "refused", "leaving")


@dataclass(frozen=True)
class Sources:
    """Where the app reads. Tests put made up sources here."""

    journal: Path
    settings: object
    prices: object               # a PriceDesk
    is_running: object           # () -> does a council hold the lock?
    help: object = lambda: ""    # () -> what is being done while it is away
    clock: object = utc_now
    zone: object = None          # None is this computer's own time zone

    def digits(self, pair: str, price: float) -> int:
        """How many decimals this market's price has. While the broker does
        not say so, enough for six figures."""
        try:
            return self.prices.rules()[pair.replace("/", "_")].price_precision
        except (RuntimeError, KeyError):
            return max(0, 5 - math.floor(math.log10(abs(price))))

    def price_text(self, pair: str, price: float) -> str:
        return words.price_text(price, self.digits(pair, price))


@contextmanager
def open_journal(path):
    """The journal, or None while there is none. Always read only."""
    if not Path(path).exists():
        yield None
        return
    journal = Journal(path, read_only=True)
    try:
        yield journal
    finally:
        journal.close()


def next_open(session, now: datetime):
    """When the council can next trade in this session, or None."""
    for days in range(_LOOK_AHEAD_DAYS):
        clock = read_clock(session, now + timedelta(days=days))
        closed = closed_all_day(session.calendar, clock.day.date())
        if clock.is_trading_day and clock.opens > now and not (closed or clock.short_day):
            return clock.opens
    return None


def state_of(journal, running: bool, now: datetime) -> str:
    """new, away, learning, trouble or at work"""
    if journal is None or not journal.fact("mind_day"):
        return "new" if running or journal is None else "away"
    if not running:
        return "away"
    # While it learns it does not look at the markets, so there is no heartbeat.
    beat = journal.fact("heartbeat")
    looked = seconds(beat) if beat else 0
    learned = (journal.fact("learning") or {}).get("moment")
    learned = seconds(learned) if learned else 0
    if looked > learned and now.timestamp() - looked <= _QUIET_SECONDS:
        return "at work"
    problems = [n for n in journal.notes(limit=5) if n["level"] == "problem"]
    if beat and problems and seconds(problems[0]["moment"]) >= max(looked, learned) - 1:
        return "trouble"
    return "learning"


class Today:
    """One look at the council, all from the same moment."""

    def __init__(self, sources: Sources, journal: Journal):
        self.sources, self.journal = sources, journal
        self.settings, self.zone = sources.settings, sources.zone
        self.now = sources.clock()
        self.date = self.now.astimezone(self.zone).date()
        self.mode = journal.fact("mode", "watch")
        self.currency = journal.fact("currency", "")
        self.plan = {
            key: row for key, row in journal.plan().items() if self._is_known(key)
        }
        self.names = {m.key: m.name for m in self.settings.markets}
        self.clocks = {
            m.key: read_clock(m.session, self.now) for m in self.settings.markets
        }
        self.trouble = ""
        try:
            self.quotes, _ = sources.prices.quotes()
        except RuntimeError as exc:
            self.quotes, self.trouble = {}, f"There are no live prices: {exc}."
        self.finished = journal.finished(self.mode)
        self.open = [self._with_result(t) for t in journal.open_trades(self.mode)]

    def _is_known(self, key: str) -> bool:
        return any(market.key == key for market in self.settings.markets)

    # Small questions

    def is_paid(self, key: str) -> bool:
        return self.plan.get(key, {}).get("risk", 0) > 0

    def local_day(self, moment) -> date:
        if isinstance(moment, str):
            moment = datetime.fromisoformat(moment)
        return moment.astimezone(self.zone).date()

    def time(self, moment) -> str:
        if isinstance(moment, str):
            moment = datetime.fromisoformat(moment)
        return words.clock_time(moment, self.zone)

    def _with_result(self, trade: dict) -> dict:
        """An open trade with its price and result at this moment."""
        quote = self.quotes.get(trade["pair"].replace("/", "_"))
        price = result = None
        if quote:
            price = quote.bid if trade["side"] > 0 else quote.ask
            result = result_at(trade, price)
        return {**trade, "price_now": price, "result_now": result}

    # The headline

    def view(self) -> words.View:
        state = state_of(self.journal, self.sources.is_running(), self.now)
        results = [t["result_now"] for t in self.open]
        last_day = self._last_day()
        done = [t for t in self.finished if self.local_day(t["closed"]) == last_day]
        learning = self.journal.fact("learning") or {}
        paid = [key for key in self.plan if self.is_paid(key)]
        running = [key for key in paid if self._can_trade_now(key)]
        return words.View(
            state=state,
            help=self.sources.help(),
            learned=(learning["done"], learning["of"]) if learning else (),
            open=tuple((self.names.get(t["market"], t["pair"]), t["side"]) for t in self.open),
            open_result=None if None in results else sum(results),
            open_today=all(self._closes_today(t["market"]) for t in self.open),
            finished=len(done),
            finished_result=sum(t["profit"] for t in done),
            last_day=words.day_words(last_day, self.date),
            running=tuple(self.names[key] for key in running),
            first_vote=self._first_vote(running),
            strongest=self._strongest(running),
            enter_at=self.settings.committee["enter_at"],
            next_open=self._next_open(paid),
            blocked=self._blocked(),
            currency=self.currency,
        )

    def _can_trade_now(self, key: str) -> bool:
        """Is this session open, with at least one vote left today?"""
        clock = self.clocks[key]
        closed = closed_all_day(clock.session.calendar, clock.day.date())
        last_vote = clock.session.slots - 1
        return clock.running and clock.slot < last_vote and not (closed or clock.short_day)

    def _closes_today(self, key: str) -> bool:
        return self.local_day(self.clocks[key].closes) == self.date

    def _last_day(self) -> date:
        """The local day on which it last looked at a market it may trade."""
        for decision in self.journal.decisions(limit=400, mode=self.mode):
            if self.is_paid(decision["market"]):
                return self.local_day(decision["moment"])
        return self.date

    def _latest_vote(self, key: str):
        """The council's latest decision about a market today, or None."""
        for row in self.journal.decisions(limit=1, mode=self.mode, market=key):
            if row["day"] == str(self.clocks[key].day.date()):
                return row
        return None

    def _first_vote(self, running: list) -> str:
        """When the first vote comes, while no open market had one today."""
        if not running or any(self.clocks[key].slot for key in running):
            return ""
        first = min(self.clocks[key].opens for key in running)
        return self.time(first + timedelta(seconds=BAR_SECONDS))

    def _strongest(self, running: list) -> tuple:
        votes = [
            (self.names[key], row["support"] or 0.0)
            for key in running if (row := self._latest_vote(key))
        ]
        return max(votes, key=lambda vote: abs(vote[1]), default=())

    def _next_open(self, paid: list) -> tuple:
        opens = {}
        for key in paid:
            moment = next_open(self.settings.market(key).session, self.now)
            if moment:
                opens.setdefault(moment, []).append(self.names[key])
        if not opens:
            return ()
        first = min(opens)
        day = words.day_words(self.local_day(first), self.date)
        return day, self.time(first), tuple(opens[first])

    def _blocked(self) -> str:
        brake = self.journal.fact("brake") or {}
        if brake.get("size", 1) <= 0:
            return brake["reason"]
        if (self.journal.fact("drawdown") or 0) >= HALT_DRAWDOWN_FRACTION:
            return (
                f"the account is {HALT_DRAWDOWN_FRACTION:.0%} below its highest"
                " value, and a person has to decide what happens next"
            )
        return ""

    def doubt(self) -> str:
        """The council's bad news about its own rules, or an empty text."""
        replay = self.journal.fact("replay")
        return words.doubt(judge_edge(unpack(replay))) if replay else ""

    # The money

    def money(self) -> dict:
        start = self.journal.fact("paper_start") or {}
        finished = sum(t["profit"] for t in self.finished)
        results = [t["result_now"] for t in self.open]
        now = None if None in results else sum(results)
        if self.mode == "watch":
            value = start.get("nav", 0.0) + finished + (now or 0.0)
        else:
            value = self.journal.fact("nav", 0.0)
        today = sum(
            t["profit"] for t in self.finished if self.local_day(t["closed"]) == self.date
        )
        return {
            "currency": self.currency,
            "value": value,
            "words": words.account(
                self.currency, today + (now or 0.0), finished + (now or 0.0),
                paper=self.mode == "watch", unknown=now is None,
            ),
        }

    def trade_cards(self) -> list:
        """Open trades and the ones finished today, in plain words."""
        cards = []
        ended = [t for t in self.finished if self.local_day(t["closed"]) == self.date]
        for trade in [*self.open, *reversed(ended)]:

            def price(value):
                return self.sources.price_text(trade["pair"], value)

            start = words.trade_opened(
                trade["side"], trade["units"], price(trade["open_price"]),
                self.time(trade["opened"]),
            )
            if trade["closed"]:
                result = trade["profit"]
                lines = [
                    start,
                    f"Out at {price(trade['close_price'])}, {self.time(trade['closed'])}."
                    f" {words.why_closed(trade['close_reason'])}",
                ]
            else:
                result, now = trade["result_now"], trade["price_now"]
                lines = [
                    f"{start} {words.trade_now(price(now) if now else '')}",
                    words.trade_stop(
                        price(trade["stop_price"]), trade["risk_amount"], self.currency
                    ),
                ]
            cards.append({
                "market": trade["market"],
                "day": trade["day"],
                "name": self.names.get(trade["market"], trade["pair"]),
                "open": trade["closed"] is None,
                "side": trade["side"],
                "result": result,
                "lines": lines,
            })
        return cards

    # All markets

    def _opens(self, market) -> str:
        """Day and time of the next session, such as Monday 3:00 am."""
        moment = next_open(market.session, self.now)
        if not moment:
            return ""
        return f"{words.short_day(self.local_day(moment), self.date)} {self.time(moment)}"

    def markets(self) -> list:
        rows = []
        value = self.money()["value"]
        for market in self.settings.markets:
            plan, clock = self.plan.get(market.key, {}), self.clocks[market.key]
            decision = self._latest_vote(market.key) or {}
            support = decision.get("support")
            quote = self.quotes.get(market.instrument)
            holiday = closed_all_day(market.session.calendar, clock.day.date())
            running = clock.running and not holiday
            rows.append({
                "key": market.key,
                "name": market.name,
                "group": market.group,
                "trust": plan.get("trust", 0.0),
                "risk_money": plan.get("risk", 0.0) * value,
                "running": running,
                "price": quote and self.sources.price_text(
                    market.instrument, quote.middle
                ),
                "support": support if running else None,
                "now": words.market_now(
                    running=running,
                    support=support,
                    held=any(t["market"] == market.key for t in self.open),
                    action=decision.get("action"),
                    reason=decision.get("reason"),
                    opens=self._opens(market),
                    prices_missing=decision.get("action") == "no view",
                    stands_aside=running and clock.short_day,
                ),
            })
        # Money first, then the open markets with the strongest votes.
        return sorted(rows, key=lambda row: (
            -row["risk_money"], -row["trust"], not row["running"],
            -abs(row["support"] or 0.0),
        ))

    # The log

    def log(self) -> list:
        """What it did, the latest first, in plain words."""
        found = []

        def add(moment, text, kind):
            found.append({"time": seconds(moment), "words": text, "kind": kind})

        for mode in (self.mode, APPRENTICE):
            for trade in self.journal.trades(mode=mode, limit=_LOG_LENGTH):
                self._log_trade(trade, mode == APPRENTICE, add)
        for month in month_ends(self.journal):
            began = words.event_month_began(month["bought"], month["sold"])
            add(month["began"], began, "trade")
            if month["ended"]:
                over = words.event_month_over(month["month"], month["profit"], self.currency)
                add(month["ended"], over, "trade")
        rounds = {}
        for row in self.journal.decisions(limit=500, mode=self.mode):
            if not self.is_paid(row["market"]):
                continue
            if row["action"] in _MISSED:
                add(
                    row["moment"],
                    words.event_missed(self.names[row["market"]], row["action"], row["reason"]),
                    "missed",
                )
            elif row["action"] in ("holds", "waits") and row["slot"]:
                half_hour = seconds(row["moment"]) // 1800
                rounds.setdefault(half_hour, []).append(row)
        for rows in rounds.values():
            text = words.vote_round(
                [self.names[r["market"]] for r in rows if r["action"] == "holds"],
                [
                    (self.names[r["market"]], r["support"] or 0.0)
                    for r in rows if r["action"] == "waits"
                ],
            )
            add(rows[0]["moment"], text, "vote")
        for note in self.journal.notes(limit=40):
            if note["level"] == "problem":
                add(note["moment"], note["words"], "problem")
        rows = []
        for item in sorted(found, key=lambda item: -item["time"]):
            moment = datetime.fromtimestamp(item["time"], timezone.utc)
            item["clock"] = self.time(moment)
            item["day"] = words.day_words(self.local_day(moment), self.date)
            last = rows[-1] if rows else {}
            if item["kind"] == "vote" and all(
                last.get(name) == item[name] for name in ("kind", "words", "day")
            ):
                last["times"] += 1
            else:
                rows.append({**item, "times": 0})
        return [
            {**row, "words": words.as_before(row["words"], row.pop("times"))}
            for row in rows[:_LOG_LENGTH]
        ]

    def _log_trade(self, trade: dict, apprentice: bool, add) -> None:
        name = self.names.get(trade["market"], trade["pair"])
        add(
            trade["opened"],
            words.event_opened(
                name, trade["side"],
                self.sources.price_text(trade["pair"], trade["open_price"]), apprentice,
            ),
            "trade",
        )
        if trade["closed"]:
            add(
                trade["closed"],
                words.event_closed(
                    name, self.sources.price_text(trade["pair"], trade["close_price"]),
                    trade["profit"], self.currency, trade["close_reason"], apprentice,
                ),
                "trade",
            )

    # The map

    def first_choice(self) -> str:
        """The market most worth looking at when none was chosen."""

        def interest(market):
            held = any(t["market"] == market.key for t in self.open)
            plan = self.plan.get(market.key, {})
            paid = plan.get("risk", 0) > 0
            return held, paid and self.clocks[market.key].running, plan.get("risk", 0)

        return max(self.settings.markets, key=interest).key

    def draw(self, key: str = None, day: str = None) -> tuple:
        """(the map, words about why there is none)"""
        market = self.settings.market(key or self.first_choice())
        days = [day] if day else self.journal.plan_days()[:_DAYS_TO_TRY]
        reason = "There is no plan for that day." if day else "The council has no plan yet."
        for one_day in days:
            clock = clock_of_day(market.session, date.fromisoformat(one_day))
            if clock.opens > self.now:
                continue
            if clock.closes > self.now:
                clock = self.clocks[market.key]
            row = self.journal.plan(one_day).get(market.key)
            if not row:
                continue
            try:
                return self._draw_day(market, clock, row), ""
            except (ValueError, RuntimeError) as exc:
                reason = words.no_map(market.name, str(exc), self._opens(market))
        return None, reason

    def _draw_day(self, market, clock, row: dict) -> dict:
        prices = self.sources.prices
        long_ago = self.now - clock.closes > _LONG_AGO
        candles = (prices.stored if long_ago else prices.half_hours)(market.instrument)
        sitting = hold_sitting(candles, market, clock.day, row, self.settings)
        try:
            track = prices.track(market.instrument, clock.opens, clock.closes)
        except RuntimeError:
            track = []
        day = str(clock.day.date())
        return draw_day(
            sitting, clock,
            now=self.now,
            decisions=self.journal.decisions(limit=60, mode=self.mode, market=market.key, day=day),
            trades=self.journal.trades(mode=self.mode, market=market.key, day=day),
            track=track or half_hour_track(sitting, clock),
            digits=self.sources.digits(
                market.instrument, sitting.table.mark[sitting.row, 0]
            ),
            paid=row["risk"] > 0,
            zone=self.zone,
        )


def today(sources: Sources, key: str = None, day: str = None) -> dict:
    """Everything on the first page. key and day choose the map."""
    with open_journal(sources.journal) as journal:
        running = sources.is_running()
        if journal is None or not journal.fact("mind_day"):
            learned = (journal and journal.fact("learning")) or {}
            view = words.View(
                state="new" if running else "away",
                help=sources.help(),
                learned=(learned["done"], learned["of"]) if learned else (),
            )
            return {
                "state": view.state, "status": words.status(view.state, ""),
                "headline": words.headline(view), "now": sources.clock().timestamp(),
                "map": None, "why_no_map": "", "markets": [], "log": [], "trades": [],
                "money": None, "trouble": "", "doubt": "",
            }
        look = Today(sources, journal)
        view = look.view()
        picture, why_not = look.draw(key, day)
        if picture and picture["next"] and view.state == "away":
            picture.update(next=None, next_words=words.NO_VOTE_WHILE_AWAY)
        return {
            "now": look.now.timestamp(),
            "state": view.state,
            "status": words.status(view.state, look.mode),
            "headline": words.headline(view),
            "doubt": look.doubt(),
            "trouble": look.trouble,
            "money": look.money(),
            "trades": look.trade_cards(),
            "markets": look.markets(),
            "log": look.log(),
            "map": picture,
            "why_no_map": why_not,
        }
