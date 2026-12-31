"""How instruments may be named, sized and priced.

Currency pairs trade in whole units, and that stays the default
everywhere. Stock index, metal and oil contracts carry longer names, and
some of them trade in tenths or hundredths of a unit. OANDA states the
rule for each instrument, and InstrumentRules holds that statement.
"""

import math
from dataclasses import dataclass

# Contracts whose first part is not a three letter code. Listed one by one,
# so a mistyped currency pair is still refused.
CONTRACT_NAMES = frozenset(
    {
        "SPX500", "NAS100", "US30", "US2000", "DE30", "EU50", "FR40",
        "UK100", "JP225", "AU200", "HK33", "WTICO", "NATGAS",
    }
)
_MOST_DECIMALS = 2


@dataclass(frozen=True)
class InstrumentRules:
    pair: str
    units_precision: int
    price_precision: int
    minimum_units: float
    maximum_units: float
    margin_rate: float
    long_rate: float = 0.0  # yearly financing of a bought contract, a cost when negative


def pair_members(pair) -> tuple:
    """Split BASE/QUOTE, or raise ValueError when the name is not known."""
    if not isinstance(pair, str):
        raise ValueError("currency pair must be a BASE/QUOTE string")
    base, separator, quote = pair.strip().upper().partition("/")
    base_ok = (len(base) == 3 and base.isalpha()) or base in CONTRACT_NAMES
    quote_ok = len(quote) == 3 and quote.isalpha()
    if separator != "/" or not base_ok or not quote_ok:
        raise ValueError(f"currency pair {pair!r} must be exactly BASE/QUOTE")
    return base, quote


def is_exact_size(size, units_precision=0) -> bool:
    """True when size is a positive number of steps the broker accepts."""
    if type(units_precision) is not int:
        return False
    if units_precision == 0:
        return type(size) is int and size > 0
    if not 0 < units_precision <= _MOST_DECIMALS:
        return False
    if type(size) not in (int, float) or not math.isfinite(size) or size <= 0:
        return False
    steps = size * 10**units_precision
    return round(steps) >= 1 and abs(steps - round(steps)) < 1e-6


def round_size_down(size: float, units_precision=0):
    """The largest acceptable size that is not above size."""
    steps = math.floor(size * 10**units_precision + 1e-9)
    if units_precision == 0:
        return int(steps)
    return round(steps / 10**units_precision, units_precision)


def size_text(size, units_precision=0) -> str:
    """The size as OANDA expects it, for example 5000 or 0.27."""
    if units_precision == 0:
        return str(size)
    return f"{size:.{units_precision}f}"
