"""The council's diary: every decision, trade, birth, plan and review.

This is a record, not a memory. The council never needs it to decide what
to do next, with one exception: which seats were invented and when, so
that a past choice is never quietly made again in a different way.
"""

import json
import sqlite3
from datetime import date, datetime, timezone

import numpy as np

_TABLES = """
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY, mode TEXT NOT NULL, moment TEXT NOT NULL,
    market TEXT NOT NULL, day TEXT NOT NULL, slot INTEGER NOT NULL,
    support REAL, wanted INTEGER, action TEXT NOT NULL, reason TEXT NOT NULL,
    price REAL, detail TEXT, UNIQUE (mode, market, day, slot)
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, mode TEXT NOT NULL, market TEXT NOT NULL,
    pair TEXT NOT NULL, day TEXT NOT NULL, side INTEGER NOT NULL,
    units REAL NOT NULL, opened TEXT NOT NULL, asked_price REAL NOT NULL,
    open_price REAL NOT NULL, stop_price REAL NOT NULL,
    risk_fraction REAL NOT NULL, risk_amount REAL NOT NULL,
    request_id TEXT NOT NULL UNIQUE, broker_trade_id TEXT, why TEXT,
    closed TEXT, close_price REAL, profit REAL, result_r REAL,
    close_reason TEXT
);
CREATE TABLE IF NOT EXISTS births (
    market TEXT NOT NULL, eve TEXT NOT NULL, place INTEGER NOT NULL,
    seat TEXT NOT NULL, PRIMARY KEY (market, eve, place)
);
CREATE TABLE IF NOT EXISTS plans (
    day TEXT NOT NULL, market TEXT NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY (day, market)
);
CREATE TABLE IF NOT EXISTS reviews (
    day TEXT PRIMARY KEY, written TEXT NOT NULL, story TEXT NOT NULL,
    facts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY, moment TEXT NOT NULL, level TEXT NOT NULL,
    market TEXT, words TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    name TEXT PRIMARY KEY, value TEXT NOT NULL
);
"""


def _plain(value):
    """Turn numpy values into ones JSON understands."""
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"cannot write {type(value).__name__} to the journal")


def to_text(value) -> str:
    return json.dumps(value, default=_plain, sort_keys=True)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


class Journal:
    def __init__(self, path: str, *, read_only: bool = False):
        self.path = str(path)
        if read_only:
            self._db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        else:
            self._db = sqlite3.connect(self.path)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_TABLES)
        self._db.row_factory = sqlite3.Row

    def close(self) -> None:
        self._db.close()

    def _write(self, sql: str, values) -> int:
        with self._db:
            return self._db.execute(sql, values).lastrowid

    def _read(self, sql: str, values=()) -> list:
        return [dict(row) for row in self._db.execute(sql, values)]

    # Decisions

    def decide(
        self, *, mode, moment, market, day, slot, support, wanted, action,
        reason, price, detail=None,
    ) -> None:
        """One decision per market and mark. A repeat after a restart is kept out."""
        self._write(
            "INSERT OR IGNORE INTO decisions (mode, moment, market, day, slot,"
            " support, wanted, action, reason, price, detail)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                mode, _stamp(moment), market, str(day)[:10], slot, support, wanted,
                action, reason, price, to_text(detail or {}),
            ),
        )

    def was_decided(self, mode: str, market: str, day, slot: int) -> bool:
        return bool(
            self._read(
                "SELECT 1 FROM decisions"
                " WHERE mode=? AND market=? AND day=? AND slot=?",
                (mode, market, str(day)[:10], slot),
            )
        )

    def days_at_work(self, mode: str) -> list:
        """Days on which this mode decided something and wrote its review."""
        return [
            row["day"]
            for row in self._read(
                "SELECT DISTINCT day FROM decisions WHERE mode=?"
                " AND day IN (SELECT day FROM reviews) ORDER BY day",
                (mode,),
            )
        ]

    def looks(self, mode: str, day) -> dict:
        """How many marks of each market were seen with a price on this day."""
        rows = self._read(
            "SELECT market, COUNT(*) AS seen FROM decisions"
            " WHERE mode=? AND day=? AND price IS NOT NULL GROUP BY market",
            (mode, str(day)[:10]),
        )
        return {row["market"]: row["seen"] for row in rows}

    def decisions(
        self, *, limit: int = 200, market: str = None, mode: str = None, day=None
    ) -> list:
        """The latest decisions first."""
        return self._latest(
            "decisions", limit, market=market, mode=mode, day=day and str(day)[:10]
        )

    def _latest(self, table: str, limit: int, **wanted) -> list:
        """The newest rows of a table in which every wanted field fits."""
        wanted = {name: value for name, value in wanted.items() if value}
        where = " AND ".join(f"{name}=?" for name in wanted) or "1"
        return self._read(
            f"SELECT * FROM {table} WHERE {where} ORDER BY id DESC LIMIT ?",
            (*wanted.values(), limit),
        )

    # Trades

    def open_trade(self, *, why: dict, opened: datetime, day, **fields) -> int:
        fields.update(
            why=to_text(why), opened=_stamp(opened), day=str(day)[:10]
        )
        names = ", ".join(fields)
        marks = ", ".join("?" * len(fields))
        return self._write(
            f"INSERT INTO trades ({names}) VALUES ({marks})",
            tuple(fields.values()),
        )

    def close_trade(
        self, trade_id: int, *, closed: datetime, close_price: float,
        profit: float, result_r: float, close_reason: str,
    ) -> None:
        self._write(
            "UPDATE trades SET closed=?, close_price=?, profit=?, result_r=?,"
            " close_reason=? WHERE id=? AND closed IS NULL",
            (
                _stamp(closed), close_price, profit, result_r, close_reason,
                trade_id,
            ),
        )

    def open_trades(self, mode: str) -> list:
        return self._read(
            "SELECT * FROM trades WHERE closed IS NULL AND mode=? ORDER BY id",
            (mode,),
        )

    def finished(self, mode: str) -> list:
        """Every closed trade of this mode, in the order they were closed."""
        return self._read(
            "SELECT * FROM trades WHERE closed IS NOT NULL AND mode=?"
            " ORDER BY closed, id",
            (mode,),
        )

    def trades(
        self, *, mode: str = None, day=None, market: str = None, limit: int = 1000
    ) -> list:
        """Open and closed trades, the latest first."""
        return self._latest(
            "trades", limit, market=market, mode=mode, day=day and str(day)[:10]
        )

    # Inventions

    def save_births(self, market: str, births: list) -> int:
        """Keep every invention. Returns how many were not known before."""
        known = self.known_births(market)
        added, places = 0, {}
        for invention in births:
            eve = invention.born.date()
            place = places.get(eve, 0)
            places[eve] = place + 1
            if eve in known:
                continue
            self._write(
                "INSERT INTO births (market, eve, place, seat) VALUES (?,?,?,?)",
                (market, eve.isoformat(), place, to_text(invention.seat)),
            )
            added += 1
        return added

    def known_births(self, market: str) -> dict:
        births = {}
        for row in self._read(
            "SELECT eve, seat FROM births WHERE market=? ORDER BY eve, place",
            (market,),
        ):
            births.setdefault(date.fromisoformat(row["eve"]), []).append(
                np.array(json.loads(row["seat"]), dtype=float)
            )
        return births

    # Plans, reviews, notes and single facts

    def save_plan(self, day, rows: dict) -> None:
        for market, detail in rows.items():
            self._write(
                "INSERT OR REPLACE INTO plans (day, market, detail)"
                " VALUES (?,?,?)",
                (str(day)[:10], market, to_text(detail)),
            )

    def plan_days(self) -> list:
        """Every day with a plan, the latest first."""
        rows = self._read("SELECT DISTINCT day FROM plans ORDER BY day DESC")
        return [row["day"] for row in rows]

    def plan(self, day=None) -> dict:
        """The plan for one day, or the latest one."""
        if day is None:
            latest = self._read("SELECT MAX(day) AS day FROM plans")
            day = latest[0]["day"]
        rows = self._read(
            "SELECT market, detail FROM plans WHERE day=?", (str(day)[:10],)
        )
        return {row["market"]: json.loads(row["detail"]) for row in rows}

    def was_planned_by(self, design: str, day) -> bool:
        """Did this design version make the plan for this day?"""
        return any(row.get("design") == design for row in self.plan(day).values())

    def save_review(self, day, *, written: datetime, story: str, facts: dict):
        self._write(
            "INSERT OR REPLACE INTO reviews (day, written, story, facts)"
            " VALUES (?,?,?,?)",
            (str(day)[:10], _stamp(written), story, to_text(facts)),
        )

    def reviews(self, *, limit: int = 30) -> list:
        rows = self._read(
            "SELECT * FROM reviews ORDER BY day DESC LIMIT ?", (limit,)
        )
        return [{**row, "facts": json.loads(row["facts"])} for row in rows]

    def note(self, moment, words: str, *, level: str = "info", market=None):
        self._write(
            "INSERT INTO notes (moment, level, market, words) VALUES (?,?,?,?)",
            (_stamp(moment), level, market, words),
        )

    def notes(self, *, limit: int = 100) -> list:
        return self._read(
            "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)
        )

    def set_fact(self, name: str, value) -> None:
        self._write(
            "INSERT OR REPLACE INTO facts (name, value) VALUES (?,?)",
            (name, to_text(value)),
        )

    def fact(self, name: str, default=None):
        rows = self._read("SELECT value FROM facts WHERE name=?", (name,))
        return json.loads(rows[0]["value"]) if rows else default
