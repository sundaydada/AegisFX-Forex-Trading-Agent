"""An apprentice: a new idea that trades on paper until it has proven itself.

The council does not hand money to an idea because it looked good in the
past. A new idea first works next to the council without pay. Its trades
use live prices and real costs, go into the same journal under their own
mode, and are judged every evening. If the record becomes convincing, the
review says so and a person decides. The apprentice has no broker, so it
could not place an order if it tried.

The idea on trial is in execution/council/weak_close.py.
"""

import json
from datetime import datetime, timedelta

import pandas as pd

from execution import trading_session
from execution.council import weak_close
from execution.council.live import read_clock
from execution.instrument_rules import round_size_down
from services.worker.council_books import PaperBook
from services.worker.council_night import APPRENTICE_MODE as MODE

STAKE = 0.0025               # share of the account it pretends to risk
CLOSE_WINDOW_SECONDS = 300   # how long after the close it may still act
STOP_CHECK_SECONDS = 300


class Apprentice:
    def __init__(
        self, *, settings, journal, market_data, candles, rules, account,
        stop_slippage, say=print,
    ):
        self.markets = [settings.market(key) for key in weak_close.MARKETS]
        self.journal = journal
        self.market_data = market_data
        self.candles = candles      # LiveCandles
        self.rules = rules
        self.account = account
        self.book = PaperBook(
            stop_slippage=stop_slippage, nav_when_day_began=lambda now: 0.0
        )
        self.say = say
        self._last_stop_check = None

    def look(self, now: datetime) -> None:
        held = self.journal.open_trades(MODE)
        for trade in held:
            if self._weekend_since(trade, now):
                self._sell(trade, "weekend", now)
        self._check_stops(now)
        for market in self.markets:
            clock = read_clock(market.session, now)
            late = (now - clock.closes).total_seconds()
            if clock.is_trading_day and 0 <= late < CLOSE_WINDOW_SECONDS:
                if not self.journal.was_decided(
                    MODE, market.key, clock.day, clock.slot
                ):
                    self._decide(market, clock, now)

    @staticmethod
    def _weekend_since(trade: dict, now: datetime) -> bool:
        """Is it time to be flat, or was that time missed while switched off?"""
        opened = datetime.fromisoformat(trade["opened"])
        friday = opened + timedelta(days=(4 - opened.weekday()) % 7)
        limit = friday.replace(
            hour=trading_session.FRIDAY_FLATTEN_HOUR_UTC, minute=0, second=0
        )
        return now >= limit

    def _decide(self, market, clock, now: datetime) -> None:
        held = next(
            (t for t in self.journal.open_trades(MODE) if t["market"] == market.key),
            None,
        )
        ahead = weak_close.days_to_next_session(clock.day.date())
        view, action = None, "wait"
        try:
            view = weak_close.closing_view(
                self.candles.upto(market.instrument, now), market.session, clock.day
            )
        except ValueError as exc:
            reason = str(exc)
            if held and ahead >= weak_close.LONG_BREAK:
                action = "sell"  # a holiday is coming, with or without a view
        else:
            action = weak_close.decide(
                view.strength, held=held is not None, days_ahead=ahead
            )
            reason = f"closed at {view.strength:.0%} of its day"

        if action == "sell":
            long_break = ahead >= weak_close.LONG_BREAK
            self._sell(held, "long break" if long_break else "strong close", now)
        elif action == "buy" and not self._buy(market, clock, view, now):
            action, reason = "wait", "no usable price at the close"
        self.journal.decide(
            mode=MODE, moment=now, market=market.key, day=clock.day,
            slot=clock.slot, support=None, wanted=int(action in ("buy", "hold")),
            action={"buy": "bought", "sell": "sold", "hold": "holds"}.get(action, "waits"),
            reason=reason, price=view.price if view else None,
        )

    def _buy(self, market, clock, view, now: datetime) -> bool:
        prices, rates = self.market_data.prices([market.instrument])
        quote, rate = prices.get(market.instrument), rates.get(market.currencies[1])
        if quote is None or rate is None or not quote.tradeable:
            return False
        rules, nav = self.rules[market.instrument], self.account.snapshot().nav
        stop = quote.ask * (1 - weak_close.STOP_DISTANCE * view.normal_day)
        stop = round(stop, rules.price_precision)
        loss_per_unit = (quote.ask - stop) * rate
        units = round_size_down(nav * STAKE / loss_per_unit, rules.units_precision)
        if units < rules.minimum_units or units <= 0:
            return False
        self.journal.open_trade(
            mode=MODE, market=market.key, pair=market.pair, day=clock.day, side=1,
            units=units, opened=now, asked_price=quote.ask, open_price=quote.ask,
            stop_price=stop, risk_fraction=STAKE, risk_amount=units * loss_per_unit,
            request_id=f"apprentice-{market.instrument}-{clock.day:%Y%m%d}",
            broker_trade_id="",
            why={
                "strength": view.strength,
                "loss_per_unit": loss_per_unit,
                "yearly_cost": max(0.0, -rules.long_rate),
            },
        )
        self.say(f"{now:%H:%M} apprentice bought {market.name} on paper")
        return True

    def _check_stops(self, now: datetime) -> None:
        last = self._last_stop_check
        if last and (now - last).total_seconds() < STOP_CHECK_SECONDS:
            return
        self._last_stop_check = now
        for trade in self.journal.open_trades(MODE):
            instrument = trade["pair"].replace("/", "_")
            exit_ = self.book.find_exit(trade, self.candles.upto(instrument, now))
            if exit_.closed:
                self._write_exit(trade, exit_.price, exit_.moment, "stop")

    def _sell(self, trade: dict, reason: str, now: datetime) -> None:
        """At the live price. While the market is shut it is tried again."""
        instrument = trade["pair"].replace("/", "_")
        quote = self.market_data.prices([instrument])[0].get(instrument)
        if quote is not None and quote.tradeable:
            self._write_exit(trade, quote.bid, now, reason)

    def _write_exit(self, trade, price, moment, reason) -> None:
        why = json.loads(trade["why"])
        opened = datetime.fromisoformat(trade["opened"])
        nights = (_new_york_day(moment) - _new_york_day(opened)).days
        financing = trade["open_price"] * why["yearly_cost"] * nights / 365
        distance = trade["asked_price"] - trade["stop_price"]
        result = (price - trade["open_price"] - financing) / distance
        self.journal.close_trade(
            trade["id"], closed=moment, close_price=price,
            profit=result * trade["risk_amount"], result_r=result, close_reason=reason,
        )
        self.say(f"{moment:%H:%M} apprentice sold {trade['pair']}: {result:+.2f} R")


def _new_york_day(moment: datetime) -> pd.Timestamp:
    """Financing is charged at 17:00 New York time, which starts a new day."""
    local = pd.Timestamp(moment).tz_convert("America/New_York")
    return (local + pd.Timedelta(hours=7)).normalize().tz_localize(None)
