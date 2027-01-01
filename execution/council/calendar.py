"""Days on which a market is known to close early.

A position cannot be closed while its market is shut, so the council
stands aside on these days. A full holiday needs no rule in the council:
there are no prices, so there is nothing to trade. closed_all_day helps
the apprentices, which hold overnight, and people who want to know when
trading begins again.

The rules were checked against every short day in OANDA's price history
from 2013 to 2023. Unscheduled closures, such as a typhoon in Hong Kong,
cannot be known ahead of time. The stop held at the broker covers those.
"""

from datetime import date, timedelta

_MONDAY, _THURSDAY, _FRIDAY, _SATURDAY, _SUNDAY = 0, 3, 4, 5, 6

# Lunar New Year has no simple formula. Hong Kong closes early the day before.
_LUNAR_NEW_YEAR = {
    2010: (2, 14), 2011: (2, 3), 2012: (1, 23), 2013: (2, 10), 2014: (1, 31),
    2015: (2, 19), 2016: (2, 8), 2017: (1, 28), 2018: (2, 16), 2019: (2, 5),
    2020: (1, 25), 2021: (2, 12), 2022: (2, 1), 2023: (1, 22), 2024: (2, 10),
    2025: (1, 29), 2026: (2, 17), 2027: (2, 6), 2028: (1, 26), 2029: (2, 13),
    2030: (2, 3), 2031: (1, 23), 2032: (2, 11), 2033: (1, 31), 2034: (2, 19),
    2035: (2, 8),
}


def _nth_weekday(year, month, weekday, n) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year, month, weekday) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    last = following - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day) -> date:
    """US rule: a Saturday holiday moves to Friday, a Sunday one to Monday."""
    if day.weekday() == _SATURDAY:
        return day - timedelta(days=1)
    if day.weekday() == _SUNDAY:
        return day + timedelta(days=1)
    return day


def _us(year) -> dict:
    independence = _observed(date(year, 7, 4))
    thanksgiving = _nth_weekday(year, 11, _THURSDAY, 4)
    christmas = _observed(date(year, 12, 25))
    days = {
        _nth_weekday(year, 1, _MONDAY, 3): "Martin Luther King Day",
        _nth_weekday(year, 2, _MONDAY, 3): "Presidents Day",
        _last_weekday(year, 5, _MONDAY): "Memorial Day",
        independence: "Independence Day",
        _nth_weekday(year, 9, _MONDAY, 1): "Labor Day",
        thanksgiving: "Thanksgiving",
        thanksgiving + timedelta(days=1): "the day after Thanksgiving",
        christmas - timedelta(days=1): "Christmas Eve",
    }
    if date(year, 7, 4).weekday() in (1, 2, 3, 4):
        days[date(year, 7, 3)] = "the day before Independence Day"
    if year >= 2022:
        days[_observed(date(year, 6, 19))] = "Juneteenth"
    return days


def _on_the_day(year) -> dict:
    return {
        date(year, 12, 24): "Christmas Eve",
        date(year, 12, 31): "New Year's Eve",
    }


def _last_trading_day(year) -> dict:
    """The eve itself, or the Friday before when the eve is a weekend."""
    days = {}
    for day, name in _on_the_day(year).items():
        while day.weekday() >= _SATURDAY:
            day -= timedelta(days=1)
        days[day] = name
    return days


def _hong_kong(year) -> dict:
    days = _on_the_day(year)
    if year in _LUNAR_NEW_YEAR:
        eve = date(year, *_LUNAR_NEW_YEAR[year]) - timedelta(days=1)
        days[eve] = "Lunar New Year's Eve"
    return days


_RULES = {
    "us": _us,
    "uk": _last_trading_day,
    "australia": _last_trading_day,
    "europe": _on_the_day,
    "hong_kong": _hong_kong,
    "japan": lambda year: {},
}


def short_hours(calendar: str, day: date):
    """The reason this day has short hours, or None for a normal day."""
    return _RULES[calendar](day.year).get(day)


def _easter(year) -> date:
    """Easter Sunday, by the method of Butcher."""
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    f = d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114
    return date(year, f // 31, f % 31 + 1)


def closed_all_day(calendar: str, day: date):
    """The holiday that closes this market, or None.

    Complete for New York and for Germany as it is today. Of the other
    calendars it knows only the holidays that all of them share.
    """
    year, easter = day.year, _easter(day.year)
    new_year = date(year, 1, 1)
    if new_year.weekday() == _SUNDAY:
        new_year += timedelta(days=1)
    days = {
        new_year: "New Year's Day",
        easter - timedelta(days=2): "Good Friday",
        _observed(date(year, 12, 25)): "Christmas Day",
    }
    if calendar == "europe":
        days[easter + timedelta(days=1)] = "Easter Monday"
        days[date(year, 5, 1)] = "Labor Day"
        days[date(year, 12, 26)] = "the day after Christmas"
    return days.get(day)


def is_full_session(calendar: str, day: date) -> bool:
    """False on weekends, holidays and days with short hours."""
    if day.weekday() >= _SATURDAY:
        return False
    return not (short_hours(calendar, day) or closed_all_day(calendar, day))
