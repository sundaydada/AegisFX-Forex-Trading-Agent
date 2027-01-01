"""The council at work, one half hour mark after another.

Every few seconds the worker looks at the clock. When a market reaches a
half hour mark it asks the council what to hold, and acts on the answer:
enter, leave or wait. In the evening it learns from the day, writes a
review of its own work and makes a plan for tomorrow.

It keeps no secrets of its own. Positions are in the journal and at the
broker, and beliefs are rebuilt from prices, so it can be stopped and
started again at any moment.
"""

import time
from datetime import datetime

import pandas as pd

from execution import trading_session
from execution.council.allocation import (
    MAX_CURRENCY_RISK,
    MAX_PORTFOLIO_RISK,
)
from execution.council.live import form_opinion, read_clock
from execution.instrument_rules import round_size_down
from execution.risk_budget import HALT_DRAWDOWN_FRACTION
from services.worker.council_books import Order, result_at
from services.worker.council_prices import LiveCandles

POLL_SECONDS = 5.0
SETTLE_SECONDS = 4          # let the first price of the half hour arrive
LATEST_ENTRY_SECONDS = 300  # after this the moment has passed
STOP_CHECK_SECONDS = 30
WIDEST_SPREAD = 3.0         # times this market's usual cost
OLDEST_QUOTE_SECONDS = 120
RAN_AWAY = 0.25             # share of the stop distance price may have moved
SMALLEST_SHARE = 0.2        # of the planned risk, below this skip the trade
LOST_ORDER_SECONDS = 60     # an order without an answer may be filled late
EVENING_UTC = (21, 40)      # every session of the day has ended by now


def trading_day(now: datetime) -> pd.Timestamp:
    """The day the council should be ready for, as a calendar date.

    From the evening on that is the next weekday, because Sydney and Tokyo
    open their next day while it is still evening in New York.
    """
    day = pd.Timestamp(now.date())
    if (now.hour, now.minute) >= EVENING_UTC:
        day += pd.Timedelta(days=1)
    while day.dayofweek >= 5:
        day += pd.Timedelta(days=1)
    return day


class CouncilWorker:
    def __init__(
        self, *, settings, market_data, history, journal, book, account,
        learn, review, rules, apprentice=None, month_end=None,
        clock=trading_session.utc_now, say=print,
    ):
        self.settings = settings
        self.market_data = market_data
        self.candles = LiveCandles(history, market_data)
        self.journal = journal
        self.book = book
        self.account = account
        self.learn = learn          # day -> Mind
        self.review = review        # Mind -> None
        self.rules = rules          # instrument -> InstrumentRules
        self.apprentice = apprentice    # looks at live prices all day
        self.month_end = month_end      # the second one, works in the evening
        self.clock = clock
        self.say = say
        self.mind = None
        self.must_close = {}        # trade id -> reason, tried until it works
        self._on_its_way = f"order on its way, {book.mode}"
        self._last_stop_check = None
        self._noted_on = {}         # who had a problem -> day it was noted
        self._index = {m.key: i for i, m in enumerate(settings.markets)}

    # The day

    def run(self, *, sleep=time.sleep, keep_going=lambda: True) -> None:
        failures = 0
        while keep_going():
            now = self.clock()
            try:
                self.tick(now)
                failures = 0
            except Exception as exc:
                # One failed look must not end the day. The stop held at
                # the broker protects every position in the meantime.
                failures += 1
                if failures in (1, 10, 100) or failures % 1000 == 0:
                    self._note(
                        now,
                        f"A look failed, {failures} in a row, and will be"
                        f" tried again: {exc}",
                        "problem",
                    )
            sleep(min(60.0, POLL_SECONDS * max(1, failures)))

    def tick(self, now: datetime) -> None:
        self._look_after_trades(now)
        if self._get_ready(now):
            now = self.clock()  # learning takes minutes
        self._decide_where_due(now)
        if self.apprentice is not None:
            self._let_work(now, "apprentice", self.apprentice.look)
        self.journal.set_fact("heartbeat", now)

    def _decide_where_due(self, now: datetime) -> None:
        """Ask the council about every market that has reached a new mark.

        One market that cannot be read does not silence the others. Two of
        them mean the connection is down. Then this look ends, because open
        trades come first and get their turn at the start of the next one.
        """
        failed = []
        for market in self.settings.markets:
            clock = read_clock(market.session, now)
            age = (now - clock.mark_time).total_seconds()
            if not clock.running or age < SETTLE_SECONDS:
                continue
            if self.journal.was_decided(
                self.book.mode, market.key, clock.day, clock.slot
            ):
                continue
            try:
                self._decide(market, clock, now)
            except Exception as exc:
                failed.append(f"{market.name}: {exc}")
                if len(failed) > 1:
                    raise RuntimeError("; ".join(failed)) from exc
                self._note_once_a_day(now, market.key, f"No answer for {failed[0]}")

    def _let_work(self, now: datetime, who: str, work) -> None:
        """Whatever goes wrong with an apprentice, the council works on."""
        try:
            work(now)
        except Exception as exc:
            self._note_once_a_day(now, who, f"The {who} failed: {exc}")

    def _get_ready(self, now: datetime) -> bool:
        """Learn once per trading day, before its first session opens.

        The day is ready only when its review and its plan are written too.
        If one of them fails, the next look starts over.
        """
        day = trading_day(now)
        if self.mind is not None and self.mind.day == day:
            return False
        self.say(f"Learning for {day.date()}")
        mind = self.learn(day)
        self.candles.forget()
        if self.month_end is not None:
            self._let_work(now, "month end apprentice", self.month_end.catch_up)
        self.review(mind)
        self._write_plan(mind, now)
        self.journal.set_fact("mind_day", day.date())
        self.journal.set_fact("mode", self.book.mode)
        self.mind = mind
        self._note(now, f"Ready for {day.date()}.")
        return True

    def _write_plan(self, mind, now: datetime) -> None:
        snapshot = self.account.snapshot()
        drawdown = self.account.drawdown(snapshot)
        self.journal.set_fact("nav", snapshot.nav)
        self.journal.set_fact("currency", snapshot.currency)
        self.journal.set_fact("drawdown", drawdown)
        self.journal.set_fact(
            "brake", {"size": mind.verdict.brake, "reason": mind.verdict.reason}
        )
        self.journal.save_plan(mind.day, mind.plan_rows(drawdown))
        if drawdown >= HALT_DRAWDOWN_FRACTION:
            self._note(
                now,
                f"The account is {drawdown:.1%} below its highest value."
                " No new trades until a person has decided what to do.",
                "problem",
            )

    # One market at one mark

    def _decide(self, market, clock, now: datetime) -> None:
        held = self._held(market.key)
        try:
            opinion = form_opinion(
                self.mind.studies[market.key],
                self.candles.upto(market.instrument, now),
                clock,
                self.settings,
            )
        except ValueError as exc:
            self._record(market, clock, now, None, "no view", str(exc))
            return

        side = held["side"] if held else 0
        if side == opinion.wanted and side:
            action, reason = "holds", "the votes still support it"
        else:
            action, reason = "waits", opinion.note or self._why_wait(opinion)
            if side:
                reason = self._why_leave(side, opinion)
                done = self._leave(held, reason, now)
                action = "left" if done else "leaving"
                side = 0 if done else side
            if not side and opinion.entered_now:
                before = "left, then " if action == "left" else ""
                action, reason = self._try_to_enter(market, clock, opinion, now)
                action = before + action
            elif opinion.wanted and action == "waits":
                reason = "the moment to enter has passed"
        self._record(market, clock, now, opinion, action, reason)

    def _why_wait(self, opinion) -> str:
        rules = self.settings.committee
        if opinion.trades_today >= rules["max_trades_per_day"]:
            return "it has made all the trades allowed for one day"
        if not opinion.support:
            return "no votes for a trade"
        side = "buying" if opinion.support > 0 else "selling"
        return (
            f"{abs(opinion.support):.1%} net support for {side},"
            f" a trade needs {rules['enter_at']:.0%}"
        )

    def _why_leave(self, side: int, opinion) -> str:
        if side * opinion.support < self.settings.committee["leave_below"]:
            return "the votes no longer support it"
        return opinion.note or "in today's replay this trade has already ended"

    def _record(self, market, clock, now, opinion, action, reason) -> None:
        detail = {}
        if opinion is not None:
            detail = {
                "seats_long": opinion.seats_long,
                "seats_short": opinion.seats_short,
                "gap": opinion.gap,
                "stop_distance": opinion.stop_distance,
            }
        self.journal.decide(
            mode=self.book.mode,
            moment=now,
            market=market.key,
            day=clock.day,
            slot=clock.slot,
            support=opinion.support if opinion else None,
            wanted=opinion.wanted if opinion else None,
            action=action,
            reason=reason,
            price=opinion.price if opinion else None,
            detail=detail,
        )
        if action not in ("waits", "holds", "no view"):
            self.say(f"{now:%H:%M} {market.name}: {action}, {reason}")

    # Entering

    def _planned_risk(self, market, drawdown: float) -> float:
        """Share of the account the plan puts at risk on this market."""
        return float(self.mind.plan(drawdown)[self._index[market.key]])

    def _room_left(self, market, nav: float) -> float:
        """What the limits leave, after the trades that are open now."""
        everything = same_currency = 0.0
        for trade in self.journal.open_trades(self.book.mode):
            everything += trade["risk_amount"]
            if set(trade["pair"].split("/")) & set(market.currencies):
                same_currency += trade["risk_amount"]
        return min(
            MAX_PORTFOLIO_RISK - everything / nav,
            MAX_CURRENCY_RISK - same_currency / nav,
        )

    def _try_to_enter(self, market, clock, opinion, now) -> tuple:
        """Returns (action, reason). Every refusal is written down."""
        if self.mind.verdict.brake <= 0:
            return "skips", "the critic has stopped all new trades"
        if self._planned_risk(market, 0.0) <= 0:
            return "watches", "this market has not earned any money to trade with"
        if (now - clock.mark_time).total_seconds() > LATEST_ENTRY_SECONDS:
            return "skips", "too late after the half hour mark"
        if not trading_session.new_entries_allowed(now):
            return "skips", "no new trades around the weekend"
        open_trades = self.journal.open_trades(self.book.mode)
        if any(trade["pair"] == market.pair for trade in open_trades):
            return "skips", "already in this market through another session"
        trouble = self.book.why_blocked(open_trades)
        if trouble:
            self._note(now, f"No new trades: {trouble}.", "problem", market.key)
            return "skips", trouble

        snapshot = self.account.snapshot()
        drawdown = self.account.drawdown(snapshot)
        if drawdown >= HALT_DRAWDOWN_FRACTION:
            return "skips", "the account is at its maximum loss, 10% below its high"
        planned = self._planned_risk(market, drawdown)
        risk = min(planned, self._room_left(market, snapshot.nav))
        if risk < SMALLEST_SHARE * planned:
            return "skips", "other open trades already use the allowed risk"

        prices, rates = self.market_data.prices([market.instrument])
        quote = prices.get(market.instrument)
        rate = rates.get(market.currencies[1])
        if quote is None or rate is None or not quote.tradeable:
            return "skips", "the market is not open for trading"
        if (now - quote.time).total_seconds() > OLDEST_QUOTE_SECONDS:
            return "skips", "the price on the screen is too old"
        if quote.spread > WIDEST_SPREAD * self.mind.studies[market.key].cost:
            return "skips", "the spread is far wider than usual"
        moved = abs(quote.middle / opinion.price - 1)
        if moved > RAN_AWAY * opinion.stop_distance:
            return "skips", "price ran away since the half hour mark"

        order = self._make_order(
            market, clock, opinion, quote, rate, risk, snapshot
        )
        if order is None:
            return "skips", "the size would be below the broker's smallest"
        # Written down before it is sent, and crossed off once it is settled.
        self.journal.set_fact(
            self._on_its_way,
            {
                "request_id": order.request_id,
                "pair": order.pair,
                "side": order.side,
                "units_precision": order.rules.units_precision,
                "moment": now,
                "market": market.key,
                "day": clock.day.date(),
                "slot": clock.slot,
            },
        )
        fill = self.book.open(order, now)
        if not fill.filled:
            lost = self._find_lost_order(now)
            if not lost:
                self._note(
                    now, f"Order refused: {fill.reason}", "problem", market.key
                )
            return "refused", lost or fill.reason
        self._remember(market, clock, opinion, order, fill, planned)
        self.journal.set_fact(self._on_its_way, None)
        word = "bought" if order.side > 0 else "sold"
        return word, f"{abs(opinion.support):.0%} net support in the votes"

    def _make_order(self, market, clock, opinion, quote, rate, risk, snapshot):
        rules, side = self.rules[market.instrument], opinion.wanted
        price = quote.ask if side > 0 else quote.bid
        stop = round(
            price * (1 - side * opinion.stop_distance), rules.price_precision
        )
        loss_per_unit = abs(price - stop) * rate
        units = round_size_down(
            snapshot.nav * risk / loss_per_unit, rules.units_precision
        )
        if units < rules.minimum_units or units <= 0:
            return None
        return Order(
            request_id=f"council-{market.key.replace(':', '-')}"
            f"-{clock.day:%Y%m%d}-{clock.slot:02d}",
            pair=market.pair,
            side=side,
            units=min(units, rules.maximum_units)
            if rules.units_precision
            else int(min(units, rules.maximum_units)),
            price=price,
            stop_price=stop,
            loss_per_unit=loss_per_unit,
            risk_fraction=risk,
            rules=rules,
            snapshot=snapshot,
        )

    def _remember(self, market, clock, opinion, order, fill, planned) -> None:
        self.journal.open_trade(
            mode=self.book.mode,
            market=market.key,
            pair=order.pair,
            day=clock.day,
            side=order.side,
            units=order.units,
            opened=fill.moment,
            asked_price=order.price,
            open_price=fill.price,
            stop_price=order.stop_price,
            risk_fraction=order.risk_fraction,
            risk_amount=order.units * order.loss_per_unit,
            request_id=order.request_id,
            broker_trade_id=fill.trade_id,
            why={
                "slot": clock.slot,
                "support": opinion.support,
                "seats_long": opinion.seats_long,
                "seats_short": opinion.seats_short,
                "gap": opinion.gap,
                "planned_risk": planned,
                "loss_per_unit": order.loss_per_unit,
            },
        )

    def _find_lost_order(self, now: datetime) -> str:
        """Settle an order that was sent but never written down as a trade.

        Its answer got lost, or the program stopped in that very second. If
        the broker filled it, nobody would look after the trade, so it is
        closed. Returns what was done in words, or an empty text.
        """
        sent = self.journal.fact(self._on_its_way)
        if not sent:
            return ""
        open_trades = self.journal.open_trades(self.book.mode)
        written = {trade["request_id"] for trade in open_trades}
        words = ""
        if sent["request_id"] not in written:
            words = self.book.undo(sent, open_trades)
            age = (now - datetime.fromisoformat(sent["moment"])).total_seconds()
            if not words and age <= LOST_ORDER_SECONDS:
                return ""  # it may still be filled, so ask again
        if words:
            self._note(now, f"Trouble with an order: {words}", "problem", sent["market"])
            self.journal.decide(
                mode=self.book.mode, moment=now, market=sent["market"],
                day=sent["day"], slot=sent["slot"], support=None, wanted=None,
                action="refused", reason=words, price=None,
            )
        self.journal.set_fact(self._on_its_way, None)
        return words

    # Leaving

    def _held(self, key: str):
        for trade in self.journal.open_trades(self.book.mode):
            if trade["market"] == key:
                return trade
        return None

    def _leave(self, trade: dict, reason: str, now: datetime) -> bool:
        """Close now, or keep trying on every later look."""
        instrument = trade["pair"].replace("/", "_")
        prices, _ = self.market_data.prices([instrument])
        quote = prices.get(instrument)
        if quote is None or not quote.tradeable:
            self.must_close[trade["id"]] = reason
            return False
        exit_ = self.book.close(trade, quote, self.rules[instrument], now)
        if not exit_.closed:
            if trade["id"] not in self.must_close:
                self._note(
                    now,
                    f"Could not close yet, will keep trying: {exit_.reason}",
                    "problem",
                    trade["market"],
                )
            self.must_close[trade["id"]] = reason
            return False
        self._write_exit(trade, exit_, reason)
        return True

    def _write_exit(self, trade: dict, exit_, reason: str) -> None:
        profit = exit_.profit
        if profit is None:
            profit = result_at(trade, exit_.price)
        self.journal.close_trade(
            trade["id"],
            closed=exit_.moment,
            close_price=exit_.price,
            profit=profit,
            result_r=profit / trade["risk_amount"],
            close_reason=reason,
        )
        self.must_close.pop(trade["id"], None)

    def _look_after_trades(self, now: datetime) -> None:
        """Leaving comes before everything else, and it needs no beliefs.

        So a failed download in the evening cannot keep a trade open. Every
        trade gets its turn, also when another one causes an error. The
        error is raised at the end, so nothing new is opened until it is
        solved.
        """
        steps, last = [self._leave_if_over], self._last_stop_check
        if last is None or (now - last).total_seconds() >= STOP_CHECK_SECONDS:
            self._last_stop_check = now
            steps.insert(0, self._leave_if_stopped)
        problems = []
        try:
            self._find_lost_order(now)
        except Exception as exc:
            problems.append(f"an order without an answer: {exc}")
        for trade in self.journal.open_trades(self.book.mode):
            for step in steps:
                try:
                    if step(trade, now):
                        break
                except Exception as exc:
                    problems.append(f"{trade['market']}: {exc}")
        if problems:
            raise RuntimeError("; ".join(problems))

    def _leave_if_stopped(self, trade: dict, now: datetime) -> bool:
        instrument, candles = trade["pair"].replace("/", "_"), None
        if self.book.mode == "watch":
            candles = self.candles.upto(instrument, now)
        exit_ = self.book.find_exit(trade, candles)
        if exit_.closed:
            self._write_exit(trade, exit_, exit_.reason)
            self.say(f"{now:%H:%M} {trade['market']}: the stop was hit")
        return exit_.closed

    def _leave_if_over(self, trade: dict, now: datetime) -> bool:
        """Nothing is held after its session, whatever happened before."""
        clock = read_clock(self.settings.market(trade["market"]).session, now)
        if trade["id"] in self.must_close:
            reason = self.must_close[trade["id"]]
        elif trading_session.must_flatten_for_weekend(now):
            reason = "before the weekend"
        elif not clock.running or str(clock.day.date()) != trade["day"]:
            reason = "the session ended"
        else:
            return False
        return self._leave(trade, reason, now)

    def _note_once_a_day(self, now, who: str, words: str) -> None:
        if self._noted_on.get(who) != now.date():
            self._noted_on[who] = now.date()
            self._note(now, words, "problem")

    def _note(self, now, words, level="info", market=None) -> None:
        self.journal.note(now, words, level=level, market=market)
        if level != "info":
            self.say(f"{now:%H:%M} {words}")
