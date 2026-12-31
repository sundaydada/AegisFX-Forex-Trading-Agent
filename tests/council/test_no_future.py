"""The most important tests here: the council never uses tomorrow's news.

A replay that peeks at the future looks wonderful and loses money live.
"""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from execution.council.day_table import BAR_SECONDS, Candles, build_day_table
from execution.council.history import PriceHistory
from execution.council.live import form_opinion, read_clock
from execution.council.mind import run_desk, study_market
from services.worker import council_night
from tests.council.helpers import made_up_candles, small_settings

KEYS = ("SPX500_USD:US", "EUR_USD:LON", "JP225_USD:TOK")
SETTINGS = small_settings(*KEYS)
WHOLE = {key: made_up_candles(11 + i) for i, key in enumerate(KEYS)}


def _study(key, candles, **options):
    market = SETTINGS.market(key)
    table = build_day_table(candles, market.session)
    return study_market(market, table, SETTINGS, spread=1e-4, **options)


@pytest.fixture(scope="module")
def studies():
    return {key: _study(key, WHOLE[key]) for key in KEYS}


@pytest.mark.parametrize("key", KEYS)
def test_changing_the_future_does_not_change_the_past(studies, key):
    whole, candles = studies[key], WHOLE[key]
    cut = whole.days[110]
    opening = pd.Timestamp(cut, tz=SETTINGS.market(key).session.timezone)
    later = candles.time >= opening.timestamp()
    spoiled = Candles(
        time=candles.time, spread=candles.spread,
        **{
            name: np.where(later, getattr(candles, name) * 1.07, getattr(candles, name))
            for name in ("open", "high", "low", "close")
        },
    )
    other = _study(key, spoiled)
    np.testing.assert_array_equal(whole.results[:110], other.results[:110])
    assert not np.array_equal(whole.results[110:], other.results[110:])
    assert len(whole.births) > 6
    for ours, theirs in zip(whole.births, other.births):
        if ours.row <= 110:
            np.testing.assert_array_equal(ours.seat, theirs.seat)


@pytest.mark.parametrize("key", KEYS)
def test_live_decisions_equal_the_replay_at_every_mark(studies, key):
    """Feeds the live code only what it could have known at each mark."""
    whole, candles = studies[key], WHOLE[key]
    session = SETTINGS.market(key).session
    compared = held = 0
    for row in range(100, 118, 3):
        this_morning = _study(key, candles, learned_days=row)
        opening = read_clock(
            session,
            (whole.days[row] + pd.Timedelta(hours=session.open_hour))
            .tz_localize(session.timezone).tz_convert("UTC").to_pydatetime(),
        ).opens
        for slot in range(1, session.slots):
            now = opening + timedelta(seconds=BAR_SECONDS * slot + 5)
            clock = read_clock(session, now)
            assert (clock.slot, clock.day) == (slot, whole.days[row])
            begun = candles.time <= now.timestamp()
            last = np.flatnonzero(begun)[-1]
            known = candles.take(begun)
            for name in ("high", "low", "close"):
                getattr(known, name)[-1] = candles.open[last]
            opinion = form_opinion(this_morning, known, clock, SETTINGS)
            assert opinion.wanted == whole.path[row, slot], (row, slot)
            compared += 1
            held += opinion.wanted != 0
    assert compared > 60 and held > 5


@pytest.mark.parametrize("key", KEYS)
def test_learning_at_noon_equals_learning_the_evening_before(tmp_path, monkeypatch, key):
    """A restart in the middle of a wild day must not learn from that day."""
    monkeypatch.setattr(council_night, "load_settings", lambda: SETTINGS)
    day, instrument = pd.Timestamp("2024-07-10"), SETTINGS.market(key).instrument
    evening = datetime(2024, 7, 9, 21, 40, tzinfo=timezone.utc)
    minds = []
    for name, now in (("evening", evening), ("noon", evening + timedelta(hours=20))):
        known = WHOLE[key].before(now)
        wild = np.where(known.time >= evening.timestamp(), 1.1, 1.0)
        history = PriceHistory(tmp_path / name)
        history.save(instrument, Candles(
            time=known.time, open=known.open * wild, high=known.high * wild,
            low=known.low * wild, close=known.close * wild, spread=known.spread * wild**20,
        ))
        minds.append(council_night._study((key, str(history.folder), day, {})))
    (_, first, spread), (_, second, spread_again) = minds
    assert spread == spread_again and first.days.equals(second.days)
    assert first.days[-1] == pd.Timestamp("2024-07-09")
    for name in ("results", "trades", "path", "distance", "gap", "founder_votes"):
        np.testing.assert_array_equal(getattr(first, name), getattr(second, name))
    ours, theirs = (m.seats_and_votes(SETTINGS) for m in (first, second))
    np.testing.assert_array_equal(ours[0], theirs[0])
    np.testing.assert_array_equal(ours[1], theirs[1])


def test_missing_prices_are_never_traded_on(studies):
    key, candles = KEYS[0], WHOLE[KEYS[0]]
    session = SETTINGS.market(key).session
    day = studies[key].days[100]
    now = (day + pd.Timedelta(hours=12)).tz_localize(session.timezone).tz_convert("UTC").to_pydatetime()
    clock = read_clock(session, now)
    with pytest.raises(ValueError, match="no prices for today"):
        form_opinion(studies[key], candles.before(now - timedelta(days=1)), clock, SETTINGS)
    with pytest.raises(ValueError, match="latest half hour"):
        form_opinion(studies[key], candles.before(now - timedelta(minutes=90)), clock, SETTINGS)


def test_past_inventions_are_never_made_again_differently(studies):
    """Seats born earlier come from the journal, even if they look odd now."""
    key = KEYS[0]
    first = studies[key].births[0]
    odd = [np.array([33, 2.2, 1, 0.5, 2, 2, 1, 0, 1, 0.0])]
    again = _study(key, WHOLE[key], known_births={first.born.date(): odd})
    np.testing.assert_array_equal(again.births[0].seat, odd[0])
    assert sum(b.row == first.row for b in again.births) == 1


def test_inventions_are_judged_only_after_birth_and_stay_few(studies):
    for study in studies.values():
        rules = SETTINGS.inventor
        assert len(study.inventions) <= rules["seats"]
        for invention in study.births:
            assert len(invention.earned) <= len(study.days) - invention.row
            assert invention.positions is None  # the large records were let go
        seats, votes = study.seats_and_votes(SETTINGS)
        assert votes.sum() == pytest.approx(1)
        assert votes[len(study.founders):].sum() <= rules["vote_share"] + 1e-12


def test_the_desk_decides_with_yesterdays_knowledge(studies):
    start = pd.Timestamp("2024-04-01")
    before = run_desk(list(studies.values()), SETTINGS, start=start)
    for study in studies.values():
        assert len(study.days) == len(study.results)
    day = before.days[40]
    changed = {k: _copy_with(s, day, 3.0) for k, s in studies.items()}
    after = run_desk(list(changed.values()), SETTINGS, start=start)
    pd.testing.assert_frame_equal(before.risk[:day], after.risk[:day])


def _copy_with(study, day, value):
    from copy import copy

    other = copy(study)
    other.results = study.results.copy()
    other.results[study.days >= day] = value
    return other


def test_a_halted_desk_stays_out(studies):
    losing = {k: _copy_with(s, s.days[0], np.nan) for k, s in studies.items()}
    random = np.random.default_rng(0)
    for study in losing.values():
        study.results = random.normal(1.0, 0.5, len(study.days))
        study.results[90:] = -3.0
    record = run_desk(list(losing.values()), SETTINGS, start=pd.Timestamp("2024-03-01"))
    assert record.halted_on is not None
    later = record.returns[record.returns.index > record.halted_on]
    assert len(later) and (later == 0).all()
