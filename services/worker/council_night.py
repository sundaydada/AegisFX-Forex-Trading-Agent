"""The night shift: learn from the day, judge it, plan the next one."""

import os
from concurrent.futures import (
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
)
from dataclasses import dataclass

import numpy as np
import pandas as pd

from execution.council.allocation import Room, morning_plan
from execution.council.chamber import write_seating
from execution.council.critic import (
    Verdict,
    judge_apprentice,
    judge_edge,
    judge_execution,
    style,
    write_review,
)
from execution.council.day_table import build_day_table
from execution.council.evidence import Beliefs
from execution.council.history import PriceHistory, usual_spread
from execution.council.mind import market_arrays, run_desk, study_market
from execution.council.replay import pack, pack_trust, unpack
from execution.council.seats import describe
from execution.council.settings import Settings, load_settings
from execution.trading_session import utc_now
from services.worker import council_month_end

APPRENTICE_MODE = "apprentice"
_DOWNLOADS = 4  # price downloads at the same time
REPLAY_FROM = pd.Timestamp("2012-01-01")  # two years of learning come first


@dataclass
class Mind:
    """What the council knows and plans on the morning of one trading day."""

    day: pd.Timestamp
    settings: Settings
    studies: dict       # market key to MarketStudy
    spreads: dict       # market key to usual spread, as a share of price
    beliefs: Beliefs
    recent: np.ndarray
    room: Room
    verdict: Verdict

    def plan(self, drawdown: float) -> np.ndarray:
        """Share of the account to risk per market, in settings order."""
        plan = morning_plan(
            self.beliefs,
            room=self.room,
            drawdown=drawdown,
            desk=self.settings.desk,
        )
        return plan * self.verdict.brake

    def plan_rows(self, drawdown: float) -> dict:
        plan, rows = self.plan(drawdown), {}
        for i, (key, study) in enumerate(self.studies.items()):
            seats, votes = study.seats_and_votes(self.settings)
            leaders = np.argsort(-votes, kind="stable")[:3]
            rows[key] = {
                "design": self.settings.design_version,
                "name": study.market.name,
                "group": study.market.group,
                "risk": plan[i],
                "trust": self.beliefs.trust[i],
                "believed": self.beliefs.believed[i],
                "seen": self.beliefs.seen[i],
                "chance_real": self.beliefs.chance_real[i],
                "years": self.beliefs.years[i],
                "recent": self.recent[i],
                "spread": self.spreads[key],
                "cost": study.cost,
                "seats": len(seats),
                "inventions": len(study.inventions),
                "births": len(study.births),
                "invented_votes": float(votes[len(study.founders):].sum()),
                "style": style(seats, votes),
                "leaders": [
                    {
                        "words": describe(seats[j]),
                        "votes": votes[j],
                        "invented": bool(j >= len(study.founders)),
                    }
                    for j in leaders
                ],
                "seating": write_seating(study, self.settings),
            }
        return rows


def _study(job) -> tuple:
    """Learn one market. Runs in its own process, so it loads its own data."""
    key, folder, day, births = job
    settings = load_settings()
    market = settings.market(key)
    candles = PriceHistory(folder).load(market.instrument)
    spread = usual_spread(candles, market.session, before=day)
    table = build_day_table(candles, market.session)
    study = study_market(
        market,
        table,
        settings,
        spread=spread,
        learned_days=int((table.days < day).sum()),
        known_births=births,
    )
    return key, study, spread


def _weather(study, day) -> dict:
    """Facts about one day that help to explain it, see critic.explain_loss."""
    row = int(study.days.searchsorted(day))
    past = study.normal[max(0, row - 250) : row]
    usual = np.nanmedian(past) if np.isfinite(past).any() else np.nan
    gap, calm = study.gap[row], study.normal[row] / usual
    return {
        "gap": float(gap) if np.isfinite(gap) else 0.0,
        "calm": float(calm) if np.isfinite(calm) else 1.0,
    }


class NightShift:
    def __init__(
        self, *, settings, history, market_data, journal, account, mode,
        processes=None, clock=utc_now, say=print,
    ):
        self.settings = settings
        self.history = history
        self.market_data = market_data
        self.journal = journal
        self.account = account
        self.mode = mode
        # Leave most of the computer free for the person using it.
        self.processes = processes or max(1, min(4, (os.cpu_count() or 2) // 2))
        self.clock = clock
        self.say = say

    def learn(self, day: pd.Timestamp) -> Mind:
        """Rebuild everything the council knows from prices before day."""
        self._tell_progress(0)
        instruments = sorted({m.instrument for m in self.settings.markets})
        with ThreadPoolExecutor(_DOWNLOADS) as pool:
            waiting = {
                pool.submit(self.history.update, name, self.market_data): name
                for name in instruments
            }
            for number, done in enumerate(as_completed(waiting), 1):
                done.result()
                self.say(
                    f"  prices {number} of {len(instruments)}: {waiting[done]}"
                )

        jobs = [
            (
                market.key,
                str(self.history.folder),
                day,
                self.journal.known_births(market.key),
            )
            for market in self.settings.markets
        ]
        found = {}
        if self.processes == 1:
            results = map(_study, jobs)
            self._collect(results, found)
        else:
            with ProcessPoolExecutor(self.processes) as pool:
                self._collect(pool.map(_study, jobs), found)

        studies = {m.key: found[m.key][0] for m in self.settings.markets}
        spreads = {m.key: found[m.key][1] for m in self.settings.markets}
        in_order = list(studies.values())
        record = run_desk(
            in_order,
            self.settings,
            start=REPLAY_FROM,
            before=day,
            halt=False,
        )
        self.journal.set_fact("replay", pack(record.returns))
        self.journal.set_fact("trust_by_month", pack_trust(record.trust))
        return Mind(
            day=day,
            settings=self.settings,
            studies=studies,
            spreads=spreads,
            beliefs=record.beliefs,
            recent=record.recent,
            room=market_arrays(in_order)[1],
            verdict=judge_execution(self._gaps(studies)),
        )

    def _collect(self, results, found: dict) -> None:
        for key, study, spread in results:
            found[key] = (study, spread)
            self.journal.save_births(key, study.births)
            self._tell_progress(len(found))
            self.say(f"  learned {len(found)} of {len(self.settings.markets)}: {key}")

    def _tell_progress(self, done: int) -> None:
        """For people who are waiting in front of a screen."""
        self.journal.set_fact(
            "learning",
            {"done": done, "of": len(self.settings.markets), "moment": self.clock()},
        )

    # Judging

    def _replayed(self, study, day) -> tuple:
        """(result in R, trades) of the replay on one day, if it was open."""
        rows = np.flatnonzero(study.days == day)
        if not len(rows) or not np.isfinite(study.results[rows[0]]):
            return None, 0
        return float(study.results[rows[0]]), int(study.trades[rows[0]])

    def _gaps(self, studies: dict) -> list:
        """Real minus replayed result for each day and market traded.

        Trades made by another design are left out, because the replay
        shows what this design would have done.
        """
        real, ours = {}, {}
        for trade in self.journal.trades(mode=self.mode, limit=400):
            day = trade["day"]
            if day not in ours:
                ours[day] = self.journal.was_planned_by(
                    self.settings.design_version, day
                )
            if trade["closed"] and ours[day]:
                spot = (trade["market"], day)
                real[spot] = real.get(spot, 0.0) + trade["result_r"]
        gaps = []
        for (key, day), result in real.items():
            if key in studies:
                expected, _ = self._replayed(studies[key], pd.Timestamp(day))
                if expected is not None:
                    gaps.append(result - expected)
        return gaps

    def review(self, mind: Mind) -> None:
        """Write the evening review for the last trading day before mind.day."""
        day = mind.day - pd.offsets.BDay(1)
        before = self.journal.plan(day)
        if not before:
            return  # the council was not at work that day
        snapshot = self.account.snapshot()
        drawdown = self.account.drawdown(snapshot)
        replayed, weather, newcomers = {}, {}, {}
        for key, study in mind.studies.items():
            result, trades = self._replayed(study, day)
            if trades:
                replayed[key] = result
            if (study.days == day).any():
                weather[key] = _weather(study, day)
            born = [i.seat for i in study.inventions if i.row == len(study.days)]
            if born and (before.get(key) or {}).get("trust", 0.0) > 0:
                newcomers[key] = born
        story, facts = write_review(
            day=day,
            names={key: s.market.name for key, s in mind.studies.items()},
            trades=[
                t
                for t in self.journal.trades(mode=self.mode, day=day.date())
                if t["closed"]
            ],
            replayed=replayed,
            weather=weather,
            before=before,
            after=mind.plan_rows(drawdown),
            newcomers=newcomers,
            verdict=mind.verdict,
            edge=judge_edge(unpack(self.journal.fact("replay"))),
            apprentices={
                "One buys US indices after a weak close, on paper": judge_apprentice(
                    self.journal.finished(APPRENTICE_MODE)
                ),
                "One bets against the month in its last days, on paper":
                    council_month_end.verdict(self.journal),
            },
            currency=snapshot.currency,
            drawdown=drawdown,
            mode=self.mode,
        )
        self.journal.save_review(
            day.date(), written=self.clock(), story=story, facts=facts
        )
