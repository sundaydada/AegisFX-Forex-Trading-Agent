"""The council's design, loaded once from config/council.json.

Design 1.0 was chosen on prices up to the end of 2023 and then tested once
on 2024 to 2026, years it had never seen. It failed. Design 2.0 dropped the
part that caused the failure, so it was chosen after seeing every year up
to 2026. No old price can prove it any more. Only new days can.

That is why the numbers in the file are frozen. Whoever changes one starts
a new design: it needs a new design version, a new approval and new days
of paper trading. A test fails when a number changes and the version does
not.
"""

import json
from dataclasses import dataclass
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "council.json"
GROUPS = ("index", "commodity", "currency")


@dataclass(frozen=True)
class Session:
    key: str
    timezone: str
    open_hour: float
    close_hour: float
    calendar: str
    block: str

    @property
    def slots(self) -> int:
        """Number of half hour bars in one full session."""
        return int(round((self.close_hour - self.open_hour) * 2))


@dataclass(frozen=True)
class Market:
    instrument: str
    session: Session
    group: str
    name: str

    @property
    def key(self) -> str:
        return f"{self.instrument}:{self.session.key}"

    @property
    def pair(self) -> str:
        """The name used by the rest of the project, such as SPX500/USD."""
        return self.instrument.replace("_", "/")

    @property
    def currencies(self) -> tuple:
        return tuple(self.instrument.split("_"))


@dataclass(frozen=True)
class Settings:
    design_version: str
    markets: tuple
    committee: dict
    inventor: dict
    desk: dict
    costs: dict

    def market(self, key: str) -> Market:
        for market in self.markets:
            if market.key == key:
                return market
        raise KeyError(f"unknown market {key!r}")


def _hour(text: str) -> float:
    hours, minutes = text.split(":")
    value = int(hours) + int(minutes) / 60
    if not 0 <= value <= 24 or int(minutes) not in (0, 30):
        raise ValueError(f"session times must fall on a half hour: {text!r}")
    return value


def load_settings(path=CONFIG_PATH) -> Settings:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))

    sessions = {}
    for key, item in raw["sessions"].items():
        session = Session(
            key=key,
            timezone=item["timezone"],
            open_hour=_hour(item["open"]),
            close_hour=_hour(item["close"]),
            calendar=item["calendar"],
            block=item["block"],
        )
        if session.slots < 4:
            raise ValueError(f"session {key!r} is too short")
        sessions[key] = session

    markets = tuple(
        Market(
            instrument=item["instrument"],
            session=sessions[item["session"]],
            group=item["group"],
            name=item["name"],
        )
        for item in raw["markets"]
    )
    keys = [market.key for market in markets]
    if len(set(keys)) != len(keys):
        raise ValueError("a market and session may appear only once")
    if any(market.group not in GROUPS for market in markets):
        raise ValueError(f"every market group must be one of {GROUPS}")

    return Settings(
        design_version=raw["design_version"],
        markets=markets,
        committee=raw["committee"],
        inventor=raw["inventor"],
        desk=raw["desk"],
        costs=raw["costs"],
    )
