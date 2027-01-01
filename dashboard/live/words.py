"""Every sentence the app can say.

Values go in, words come out. So each sentence can be tested, and the page
itself never has to put words together.
"""

import math
import re
from dataclasses import dataclass
from datetime import date, datetime

_NUMBERS = (
    "no", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve",
)
_EVEN = 0.5  # less than half a dollar is neither a gain nor a loss
_SMALL_FIRST = ("Euro", "Gold", "Silver", "Copper", "Natural")
_SIDES = {1: ("buying", "bought", "buy", "buys"), -1: ("selling", "sold", "sell", "sells")}


# Names, numbers, times


def count(number: int) -> str:
    return _NUMBERS[number] if 0 <= number < len(_NUMBERS) else f"{number:,}"


def join(names) -> str:
    """a, b and c"""
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def spoken(name: str) -> str:
    """A market's name as it sounds in the middle of a sentence."""

    def small(part):
        first = part.split()[0]
        return part[0].lower() + part[1:] if first in _SMALL_FIRST else part

    name = name.split(" (")[0]
    if " against " in name:
        return "the " + " against the ".join(map(small, name.split(" against ")))
    if name.startswith(("S&P", "Nasdaq", "Dow", "Russell")):
        return f"the {name}"
    return small(name)


def money(amount: float, currency: str) -> str:
    """Without a sign. The words around it say whether it was won or lost."""
    return f"{abs(amount):,.0f} {currency}"


def percent(share: float) -> str:
    """Whole percent, always rounded down: 49.9% must not look like the 50%
    that a trade needs."""
    whole = math.floor(100 * abs(share) + 1e-6)
    return "less than 1%" if share and not whole else f"{whole}%"


def price_text(price: float, digits: int) -> str:
    return f"{price:,.{digits}f}"


def about(price: float, digits: int) -> str:
    """A price rounded to five figures, which is enough for an outlook."""
    figures = 4 - math.floor(math.log10(abs(price)))
    return price_text(price, max(0, min(digits, figures)))


def typeset(text: str) -> str:
    """The council's own texts, with a real minus sign before numbers."""
    return re.sub(r"(?<![\w.])-(?=\d)", "\N{MINUS SIGN}", text)


def clock_time(moment: datetime, zone) -> str:
    local = moment.astimezone(zone)
    half = "am" if local.hour < 12 else "pm"
    return f"{local.hour % 12 or 12}:{local:%M} {half}"


def day_words(day: date, today: date) -> str:
    """today, yesterday, on Monday, or on Monday, January 4"""
    distance = (day - today).days
    if abs(distance) <= 1:
        return ("yesterday", "today", "tomorrow")[distance + 1]
    if abs(distance) < 7:
        return f"on {day:%A}"
    return f"on {day:%A}, {day:%B} {day.day}"


def short_day(day: date, today: date) -> str:
    """today, tomorrow, Monday or January 4"""
    distance = (day - today).days
    if 0 <= distance <= 1:
        return ("today", "tomorrow")[distance]
    return f"{day:%A}" if 0 < distance < 7 else f"{day:%B} {day.day}"


def full_date(day: date) -> str:
    return f"{day:%A}, {day:%B} {day.day}, {day.year}"


# The headline


def status(state: str, mode: str) -> str:
    """Two or three words for the top of the page."""
    if state == "at work":
        return "At work on paper" if mode == "watch" else "At work on the practice account"
    return {
        "new": "Starting",
        "away": "Not at work",
        "learning": "Learning",
        "trouble": "Cannot see the markets",
    }[state]


@dataclass(frozen=True)
class View:
    """What the headline needs to know."""

    state: str                  # "new", "away", "learning", "trouble" or "at work"
    help: str = ""              # what is being done while it is away
    learned: tuple = ()         # (markets done, all markets)
    open: tuple = ()            # (market name, side) of each open trade
    open_result: float = None   # None while there are no prices
    open_today: bool = True     # do the open trades end today, local time?
    finished: int = 0           # trades finished on the last working day
    finished_result: float = 0.0
    last_day: str = "today"     # words for the last working day
    running: tuple = ()         # funded markets that are open now
    first_vote: str = ""        # time of the first vote, while there was none today
    strongest: tuple = ()       # (market name, support) of the strongest vote
    enter_at: float = 0.5
    next_open: tuple = ()       # (day words, time, market names)
    blocked: str = ""           # why there may be no new trades
    currency: str = ""


def headline(view: View) -> tuple:
    """Two sentences: what it is doing, and how that is going."""
    if view.state == "new":
        return "The council is starting for the first time.", (
            "It reads the prices of all its markets since 2010 and learns from"
            f" them. That takes several minutes.{_progress(view)}"
        )
    if view.state == "away":
        held = ""
        if view.open:
            trades = "open trade" if len(view.open) == 1 else f"{count(len(view.open))} open trades"
            held = f" Nobody is looking after its {trades}."
        return "The council is not at work.", f"{view.help}{held}".strip()
    if view.state == "learning":
        return "The council is learning.", (
            "It works through the latest prices of every market. That takes"
            f" a few minutes.{_progress(view)}"
        )
    if view.state == "trouble":
        return "The council cannot look at the markets right now.", (
            "It keeps trying by itself. The reason is in the log below."
        )
    if view.open:
        first = _expects(view.open, view.open_today)
        return first, " ".join(filter(None, (_so_far(view), _also_finished(view))))
    if view.blocked:
        return "The council opens no new trades.", f"{sentence(view.blocked)}"
    if view.running:
        return _watching(view), _strongest(view)
    return _last_day(view), _next_open(view)


def sentence(words: str) -> str:
    return words[:1].upper() + words[1:].rstrip(".") + "."


def _progress(view: View) -> str:
    if not view.learned or not view.learned[0]:
        return ""
    return f" {view.learned[0]} of {view.learned[1]} markets are done."


def _expects(trades, today: bool) -> str:
    parts = []
    for side, way in ((1, "to rise"), (-1, "to fall")):
        names = [spoken(name) for name, its_side in trades if its_side == side]
        if names:
            parts.append(f"{join(names)} {way}")
    return f"The council expects {' and '.join(parts)}{' today' if today else ''}."


def _so_far(view: View) -> str:
    many = len(view.open)
    who = "the trade is" if many == 1 else f"the {count(many)} trades are"
    if view.open_result is None:
        return f"Without live prices nobody can say how {who} doing."
    if abs(view.open_result) < _EVEN:
        return f"So far {who} neither ahead nor behind."
    right = view.open_result > 0
    return (
        f"So far it is {'right' if right else 'wrong'}: {who}"
        f" {money(view.open_result, view.currency)} {'ahead' if right else 'behind'}."
    )


def gained(result: float, currency: str) -> str:
    """'gained 96 CAD', 'lost 40 CAD' or 'ended even'"""
    if abs(result) < _EVEN:
        return "ended even"
    return f"{'gained' if result > 0 else 'lost'} {money(result, currency)}"


def _also_finished(view: View) -> str:
    if not view.finished or view.last_day != "today":
        return ""
    who = "Another trade" if view.finished == 1 else f"{count(view.finished).capitalize()} other trades"
    return f"{who} today {gained(view.finished_result, view.currency)}."


def _watching(view: View) -> str:
    names = join(spoken(name) for name in view.running)
    if view.finished and view.last_day == "today":
        trades = "trade" if view.finished == 1 else "trades"
        return (
            f"The council has no trade open. Today it finished {count(view.finished)}"
            f" {trades} and {gained(view.finished_result, view.currency)}."
        )
    return f"The council is watching {names} and has no trade yet."


def _strongest(view: View) -> str:
    if view.first_vote:
        return f"The first vote of the day is at {view.first_vote}."
    if not view.strongest or not view.strongest[1]:
        return "At the last vote prices were inside their usual range, so nobody wanted a trade."
    name, support = view.strongest
    side = _SIDES[1 if support > 0 else -1][0]
    return (
        f"At the last vote {percent(support)} were for {side} {spoken(name)}."
        f" It acts from {view.enter_at:.0%}."
    )


def _last_day(view: View) -> str:
    day = view.last_day[:1].upper() + view.last_day[1:]
    if not view.finished:
        return f"{day} the council made no trade."
    trades = "one trade" if view.finished == 1 else f"{count(view.finished)} trades"
    return (
        f"{day} the council made {trades} and"
        f" {gained(view.finished_result, view.currency)}."
    )


def _next_open(view: View) -> str:
    if not view.next_open:
        return "No market has earned any money to trade with, so it only watches."
    day, time, names = view.next_open
    verb = "opens" if len(names) == 1 else "open"
    return f"It can trade again {day} at {time}, when {join(map(spoken, names))} {verb}."


def doubt(edge) -> str:
    """For the first page, while the council's own check says that its rules
    got worse. edge comes from critic.judge_edge."""
    if edge is None or not edge.fading:
        return ""
    way = (
        "lost money in the last two years" if edge.recent < 0
        else "earned much less in the last two years than before"
    )
    return f"On past prices these rules {way}. They may have stopped working."


def account(currency: str, today: float, total: float, *, paper: bool, unknown: bool) -> str:
    """The line below the value of the account. unknown: there are open
    trades, but no prices that would tell how they do."""
    kind = "Paper money" if paper else "Practice account"
    if unknown:
        return f"{kind}, without the trades that are open."
    return f"{kind}. {_moved(today)} today, {_moved(total)} since the start."


def _moved(amount: float) -> str:
    whole = f"{abs(amount):,.0f}"
    return whole if whole == "0" else typeset(f"{'+' if amount > 0 else '-'}{whole}")


# Votes


def vote_share(buying: float, selling: float) -> str:
    """Where the votes are, in one sentence."""
    if not buying and not selling:
        return "Nobody votes for a trade."
    if buying and selling:
        return f"{percent(buying)} of the votes are for buying, {percent(selling)} for selling."
    side, votes = ("buying", buying) if buying else ("selling", selling)
    return f"{percent(votes)} of the votes are for {side}, the others stay out."


def rules(enter_at: float, leave_below: float) -> str:
    return (
        f"It trades from {enter_at:.0%} of the votes on one side and gets out"
        f" below {leave_below:.0%}."
    )


def seat(rule: str, votes: float, invented: bool) -> str:
    """One member of the council. rule comes from seats.describe."""
    who = "Invented by the council" if invented else "A founding member"
    return f"{who} with {votes:.1%} of the votes. It {rule}."


def at_mark(action: str, reason: str, price: str) -> str:
    """What the council did after one vote, for the map."""
    if action is None:
        return "The council was not at work then. This is how it would have voted."
    if action in ("sold", "bought"):
        return f"{_capital(action)} at {price}."
    if action == "holds":
        return "It keeps its trade."
    if action == "waits":
        return "It waits."
    if action == "watches":
        return "It would trade, but this market has no money."
    if action == "left":
        return f"It gets out. {why_closed(reason)}"
    if action.startswith("left, then"):
        return f"It gets out and turns around. {sentence(reason)}"
    if action == "no view":
        return f"No vote: {reason}."
    return f"No trade: {reason}."


NO_VOTE_WHILE_AWAY = "It votes again when it is back at work."


def next_step(*, slot: int, slots: int, close: str, aside: str) -> str:
    """For the times when there is no further vote."""
    if aside:
        return f"It stands aside today, because trading ends early on {aside}."
    if slot >= slots:
        return "This day is over."
    return f"There is no further vote today. Every trade is closed by {close}."


_ACTIONS = {  # (what it does, what it would do)
    "stay sold": ("stays sold", "stay sold"),
    "stay bought": ("stays bought", "stay bought"),
    "out": ("gets out", "get out"),
    "wait": ("waits", "wait"),
    "buy": ("buys", "buy"),
    "sell": ("sells", "sell"),
    "turn and buy": ("turns around and buys", "turn around and buy"),
    "turn and sell": ("turns around and sells", "turn around and sell"),
}


def action_at_vote(wants: int, held: int) -> str:
    """What the vote leads to, as a key of _ACTIONS."""
    if wants == held:
        return {1: "stay bought", -1: "stay sold", 0: "wait"}[held]
    if not wants:
        return "out"
    trade = "buy" if wants > 0 else "sell"
    return f"turn and {trade}" if held else trade


def action_label(wants: int, held: int) -> str:
    """The same in two or three words, for the map."""
    return _ACTIONS[action_at_vote(wants, held)][0]


def next_vote(ranges: list, *, held: int, price: float, time: str, digits: int, paid: bool) -> str:
    """What the next vote brings at which price.

    ranges comes from chamber.next_vote. held is the position now. paid is
    False for a market without money, where the council only watches.
    """
    here = next(
        i for i, r in enumerate(ranges) if r["to"] is None or price < r["to"]
    )
    near = ranges[max(0, here - 1) : here + 2]
    parts = []
    for i, found in enumerate(near):
        does, would = _ACTIONS[action_at_vote(found["wants"], held)]
        if len(near) == 1:
            where = " whatever the price does"
        elif i == len(near) - 1:
            where = " above that"
        else:
            edge = about(found["to"], digits)
            where = f" up to {edge}" if i else f" below about {edge}"
        parts.append((does if paid else would) + where)
    start = f"At {time} it " if paid else f"With money for this market, at {time} it would "
    return start + join(parts) + "."


def no_map(name: str, reason: str, opens: str) -> str:
    """Why there is no map of a market. opens is a day and a time, or empty."""
    again = f" It opens {opens}." if opens else ""
    return f"No map of {spoken(name)}: {reason}.{again}"


# Trades


def _capital(word: str) -> str:
    return word[0].upper() + word[1:]


def size_text(units: float) -> str:
    return f"{units:,.0f}" if units == int(units) else f"{units:,g}"


def trade_opened(side: int, units: float, price: str, time: str) -> str:
    return f"{_capital(_SIDES[side][1])} {size_text(units)} units at {price}, {time}."


def trade_now(price: str) -> str:
    return f"Now {price}." if price else "No live price right now."


def trade_stop(price: str, risk: float, currency: str) -> str:
    return f"Its stop at {price} puts about {money(risk, currency)} at risk."


_CLOSE_REASONS = {
    "stop": "The stop ended it.",
    "the session ended": "It was closed at the end of the session.",
    "before the weekend": "It was closed before the weekend.",
    "the votes no longer support it": "The votes no longer supported it.",
    "strong close": "The index closed strongly, as hoped.",
    "long break": "A break of several days was coming.",
    "weekend": "It was closed before the weekend.",
}


def why_closed(reason: str) -> str:
    return _CLOSE_REASONS.get(reason) or sentence(reason)


def event_opened(name: str, side: int, price: str, apprentice: bool) -> str:
    word = _SIDES[side][1]
    if apprentice:
        return f"The first apprentice {word} {spoken(name)} at {price}, on paper only."
    return f"{_capital(word)} {spoken(name)} at {price}."


def event_closed(
    name: str, price: str, result: float, currency: str, reason: str, apprentice: bool
) -> str:
    who = "The first apprentice got" if apprentice else "Got"
    end = _capital(gained(result, currency))
    return f"{who} out of {spoken(name)} at {price}. {end}. {why_closed(reason)}"


def vote_round(held: list, waiting: list) -> str:
    """One half hour mark in the markets with money.

    held are the names where it keeps a trade, waiting is (name, support).
    """
    parts = []
    if held:
        trades = "trade" if len(held) == 1 else "trades"
        parts.append(f"Keeps its {trades} in {join(map(spoken, held))}.")
    votes = [
        f"{percent(support)} for {_SIDES[1 if support > 0 else -1][0]} {spoken(name)}"
        for name, support in waiting if support
    ]
    if votes:
        parts.append(f"Waits with {join(votes)}.")
    quiet = [spoken(name) for name, support in waiting if not support]
    if quiet:
        parts.append(f"Nobody votes in {join(quiet)}.")
    return " ".join(parts)


def as_before(text: str, votes: int) -> str:
    """The same words as at some votes before, said only once."""
    if not votes:
        return text
    before = "the vote before" if votes == 1 else f"the {count(votes)} votes before"
    return f"{text.rstrip('.')}, as at {before}."


def event_missed(name: str, action: str, reason: str) -> str:
    """For the decisions that did not lead to a trade."""
    start = {
        "refused": f"The order for {spoken(name)} was refused",
        "leaving": f"Still trying to get out of {spoken(name)}",
    }.get(action, f"Did not trade {spoken(name)}")
    return f"{start}: {reason}."


# The past


def trades_so_far(results: list, still_open: int, currency: str) -> str:
    """The headline above the list of trades. results are of finished ones."""
    if not results and not still_open:
        return "There is no trade yet."
    parts = []
    if results:
        many, won = len(results), sum(1 for result in results if result >= _EVEN)
        trades = "One finished trade" if many == 1 else (
            f"{count(many).capitalize()} finished trades, {count(won) if won else 'none'} of them with a gain"
        )
        parts.append(f"{trades}. {'It' if many == 1 else 'Together they'} {gained(sum(results), currency)}.")
    if still_open:
        what = "more" if results else "trade" if still_open == 1 else "trades"
        parts.append(
            f"{count(still_open).capitalize()} {what} {'is' if still_open == 1 else 'are'} open."
        )
    return " ".join(parts)


def expected(days: int) -> str:
    return (
        "The blue band shows where the replay on past prices ended nine times out of"
        f" ten, for every stretch of up to {days} trading days. Below the band something"
        " is wrong. Above it there was a lot of luck."
    )


def replay(figures: dict, first_year: int) -> str:
    return (
        f"On the prices since {first_year} this design would have made"
        f" {figures['yearly']:.1%} a year after costs. At its worst it was"
        f" {figures['worst_fall']:.1%} below its highest value. It was built by somebody"
        " who knew these prices, so expect less from the future."
    )


# The apprentices


TRIAL = (
    "New ideas work on paper first. An apprentice gets no money before it has proven"
    " itself, and then a person decides."
)
FIRST_APPRENTICE = (
    "The first apprentice buys a US stock index after a weak close and sells it after"
    " a strong one."
)
SECOND_APPRENTICE = (
    "The second apprentice bets against the month in its last days. Big funds keep"
    " fixed shares of stocks and bonds. After a month in which stocks did better they"
    " have to sell some, and after a weak month they have to buy. The apprentice goes"
    " ahead of them in eight stock indices."
)


def apprentices(first: dict, second: dict, turn: tuple, today: date) -> list:
    """What each of them does and how it is doing, one paragraph each.

    first and second are verdicts of the judge, turn holds the first and the
    last day of the next month end.
    """
    begins, ends = (f"{day:%B} {day.day}" for day in turn)
    when = (
        f"It is at work until {ends}." if turn[0] <= today
        else f"Its next turn runs from {begins} to {ends}."
    )
    return [
        TRIAL,
        f"{FIRST_APPRENTICE} The verdict: {first['verdict']}.",
        f"{SECOND_APPRENTICE} {when} The verdict: {second['verdict']}.",
    ]


def month_bets(bought: int, sold: int) -> str:
    """sold seven stock indices and bought one"""
    sides = sorted(((sold, "sold"), (bought, "bought")), key=lambda side: -side[0])
    parts = [f"{word} {count(many)}" for many, word in sides if many]
    parts[0] += " stock index" if sides[0][0] == 1 else " stock indices"
    return " and ".join(parts)


def month_lead(lead: float) -> str:
    """Why it sold or bought. lead is the average of its markets."""
    way = "ahead of" if lead > 0 else "behind"
    return f"On average they were {abs(lead):.1%} {way} a ten year bond."


def month_name(month: str) -> str:
    """2027-01 as January 2027"""
    return f"{date.fromisoformat(month + '-01'):%B %Y}"


def event_month_began(bought: int, sold: int) -> str:
    return (
        "The second apprentice bets against the month. It"
        f" {month_bets(bought, sold)}, on paper only."
    )


def event_month_over(month: str, result: float, currency: str) -> str:
    name = month_name(month).split()[0]
    return f"The second apprentice is done with {name}. On paper it {gained(result, currency)}."


# Markets


def market_now(
    *, running: bool, support: float, held: bool, action: str, reason: str,
    opens: str, prices_missing: bool, stands_aside: str,
) -> str:
    """One line about a market for the list of all markets."""
    if stands_aside:
        return f"Stands aside, short hours on {stands_aside}"
    if not running:
        return f"Opens {opens}"
    if prices_missing:
        return "No prices today, it may be a holiday"
    if support is None:
        return "Waits for its first vote"
    if not support:
        return "Nobody votes for a trade"
    side = _SIDES[1 if support > 0 else -1][0]
    words = f"{percent(support)} for {side}"
    if held:
        return f"{words}, trade open"
    if action == "watches":
        return f"{words}, but it has no money"
    if action == "skips":
        return f"{words}, but {reason}"
    return words
