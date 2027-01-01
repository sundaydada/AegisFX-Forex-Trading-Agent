"""The yield of the ten year US Treasury note, day by day.

It comes from FRED, the public database of the Federal Reserve Bank of St.
Louis. That needs no account and no key. The request names the series and a
first day, and nothing about this project or its user.
"""

import csv
import io
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

import pandas as pd

ADDRESS = "https://fred.stlouisfed.org/graph/fredgraph.csv"
SERIES = "DGS10"
_HIGHEST, _LOWEST = 25.0, -5.0   # percent, anything beyond is not a yield


def read_yields(first_day: date, *, timeout: float = 20, fetch=None) -> pd.Series:
    """Yield in percent by date, from first_day to the last published day.

    Days on which the bond market was shut are there, but empty. Raises
    RuntimeError when the yields cannot be read or make no sense.
    """
    query = urllib.parse.urlencode({"id": SERIES, "cosd": first_day.isoformat()})
    try:
        text = (fetch or _fetch)(f"{ADDRESS}?{query}", timeout)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise RuntimeError(f"the bond yields could not be read: {exc}") from exc

    rows = list(csv.reader(io.StringIO(text)))
    if not rows or len(rows[0]) != 2 or rows[0][1] != SERIES:
        raise RuntimeError("the bond yields came in an unknown form")
    try:
        found = pd.Series(
            [float(value) if value not in ("", ".") else None for _, value in rows[1:]],
            pd.DatetimeIndex([date.fromisoformat(day) for day, _ in rows[1:]]),
            dtype=float,
        )
    except ValueError as exc:
        raise RuntimeError("the bond yields came in an unknown form") from exc
    known = found.dropna()
    if known.empty or not found.index.is_monotonic_increasing:
        raise RuntimeError("the bond yields are empty or out of order")
    if not known.between(_LOWEST, _HIGHEST).all():
        raise RuntimeError("the bond yields hold a number that cannot be a yield")
    return found


def _fetch(address: str, timeout: float) -> str:
    with urllib.request.urlopen(address, timeout=timeout) as reply:
        return reply.read().decode("utf-8")
