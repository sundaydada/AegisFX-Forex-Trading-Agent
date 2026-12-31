"""What the desk believes about every market, with doubt built in.

A good looking record can be luck. So before believing one, the desk adds
several imaginary years in which the market earned only what its group
usually earns, scaled down. A short or lucky record is pulled back toward
nothing, and only a long and steady one survives.

Everything is kept as running totals in which old days slowly fade. The
totals can always be rebuilt from the full record, and a test does so.
"""

import math
from dataclasses import dataclass

import numpy as np

YEAR = 252.0
_LEAST_DAYS = 60
_LEAST_DAYS_TO_SHARE = 120


def _chance_above_zero(z: np.ndarray) -> np.ndarray:
    return np.array([0.5 * math.erfc(-value / math.sqrt(2.0)) for value in z])


def _daily_fade(half_life: float) -> float:
    """What is left of a day's weight one day later."""
    return 0.5 ** (1.0 / half_life)


@dataclass(frozen=True)
class Beliefs:
    years: np.ndarray        # years of evidence, older days counting less
    seen: np.ndarray         # yearly return divided by risk, as measured
    believed: np.ndarray     # the same after doubt
    chance_real: np.ndarray  # chance that the edge is above zero
    trust: np.ndarray        # 0 no money, 1 full size
    together: np.ndarray     # how strongly each pair of markets moves together


class Evidence:
    def __init__(self, groups, desk: dict):
        count = len(groups)
        self.groups = np.asarray(groups)
        self.desk = desk
        self._days = np.zeros(count)
        self._sum = np.zeros(count)
        self._squares = np.zeros(count)
        self._recent = np.zeros(count)
        self._pairs = np.zeros((count, count))
        self._fade = _daily_fade(desk["evidence_half_life_days"])
        self._pair_fade = _daily_fade(desk["correlation_half_life_days"])
        self._recent_fade = _daily_fade(desk["recent_half_life_days"])

    @property
    def recent(self) -> np.ndarray:
        """Average result per day over recent weeks, in R. Shown, not used."""
        return self._recent * (1 - self._recent_fade)

    def learn(self, results: np.ndarray) -> None:
        """Add one finished day. A market that was closed has a nan result."""
        limit = self.desk["clip_r"]
        known = np.isfinite(results)
        value = np.where(known, np.clip(np.nan_to_num(results), -limit, limit), 0.0)

        self._days = self._fade * self._days + known
        self._sum = self._fade * self._sum + value
        self._squares = self._fade * self._squares + value**2
        self._pairs = self._pair_fade * self._pairs + np.outer(value, value)
        self._recent = self._recent_fade * self._recent + value

    def beliefs(self) -> Beliefs:
        desk, count = self.desk, len(self.groups)
        days = np.maximum(self._days, 1e-9)
        mean = self._sum / days
        spread = np.sqrt(np.maximum(self._squares / days - mean**2, 1e-6))
        years = self._days / YEAR
        seen = np.where(
            self._days > _LEAST_DAYS, mean / spread * math.sqrt(YEAR), 0.0
        )

        # Each market starts from what its group earns, scaled down.
        starting = np.zeros(count)
        for group in np.unique(self.groups):
            members = self.groups == group
            proven = members & (self._days > _LEAST_DAYS_TO_SHARE)
            if proven.any():
                starting[members] = desk["shared_belief"] * np.average(
                    seen[proven], weights=years[proven]
                )
        doubt = desk["doubt_years"]
        believed = (years * seen + doubt * starting) / (years + doubt)
        trust = np.clip(believed / desk["full_size_at_sharpe"], 0.0, 1.0)

        size = np.sqrt(np.maximum(np.diag(self._pairs), 1e-9))
        together = np.clip(self._pairs / np.outer(size, size), 0.0, 1.0)
        np.fill_diagonal(together, 1.0)

        return Beliefs(
            years=years,
            seen=seen,
            believed=believed,
            chance_real=_chance_above_zero(believed * np.sqrt(years + doubt)),
            trust=trust,
            together=together,
        )
