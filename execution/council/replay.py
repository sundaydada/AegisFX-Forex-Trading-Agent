"""Plain figures about a record of daily returns.

Used for the replay on past prices and for the live record, so both are
judged by the same yardstick.
"""

import numpy as np
import pandas as pd


def pack(returns: pd.Series) -> dict:
    """A record in a form the journal can hold."""
    return {
        "days": [day.date().isoformat() for day in returns.index],
        "returns": [round(float(value), 8) for value in returns],
    }


def unpack(record: dict) -> pd.Series:
    return pd.Series(record["returns"], pd.to_datetime(record["days"]), dtype=float)


def pack_trust(trust: pd.DataFrame) -> dict:
    """Average trust per market and month, for markets that ever had some.

    trust has one row per day and one column per market.
    """
    monthly = trust.groupby(trust.index.strftime("%Y-%m")).mean()
    monthly = monthly.loc[:, monthly.max() >= 0.05]
    return {
        "months": list(monthly.index),
        "trust": {
            key: [round(float(value), 3) for value in monthly[key]]
            for key in monthly
        },
    }


def worst_fall(returns: pd.Series) -> float:
    """Largest drop from a high to a later low, as a share of the high."""
    value = np.r_[1.0, (1 + returns.values).cumprod()]
    return float((1 - value / np.maximum.accumulate(value)).max())


def yearly(returns: pd.Series) -> float:
    """The result of an average year."""
    return float((1 + returns).prod() ** (252 / max(1, len(returns))) - 1)


def sharpe(returns: pd.Series) -> float:
    """Yearly return divided by its ups and downs."""
    spread = returns.std()
    return float(returns.mean() / spread * 252**0.5) if spread > 0 else 0.0


def figures(record: dict) -> dict:
    returns = unpack(record)
    return {
        "yearly": yearly(returns),
        "worst_fall": worst_fall(returns),
        "sharpe": sharpe(returns),
    }


def by_year(record: dict) -> list:
    returns = unpack(record)
    return [
        {
            "year": int(year),
            "result": float((1 + mine).prod() - 1),
            "worst_fall": worst_fall(mine),
        }
        for year, mine in returns.groupby(returns.index.year)
    ]
