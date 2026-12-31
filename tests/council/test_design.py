"""The design file, the calendar, and the day table."""

import hashlib
import json
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from execution.council.calendar import short_hours
from execution.council.day_table import Candles, build_day_table, usual_move
from execution.council.settings import load_settings
from tests.council.helpers import made_up_candles, raw_config

# Every number that decides a trade. When one changes, every test result in
# docs/council_engine.md is out of date, so the version must change too.
FROZEN = {"2.0": "b6cf447cfae47cfe"}


def _fingerprint(raw):
    kept = {k: v for k, v in raw.items() if k != "design_version"}
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()[:16]


def test_numbers_cannot_change_without_a_new_design_version():
    raw = raw_config()
    assert FROZEN[raw["design_version"]] == _fingerprint(raw)


def test_every_market_is_complete_and_known_to_the_order_path():
    from execution.instrument_rules import pair_members

    settings = load_settings()
    assert len({m.key for m in settings.markets}) == len(settings.markets) == 31
    for market in settings.markets:
        assert market.name
        assert pair_members(market.pair) == market.currencies
        assert market.session.slots >= 4


@pytest.mark.parametrize(
    "spoil, message",
    [
        (lambda raw: raw["markets"].append(raw["markets"][0]), "only once"),
        (lambda raw: raw["markets"][0].update(group="crypto"), "group"),
        (lambda raw: raw["sessions"]["US"].update(open="09:15"), "half hour"),
        (lambda raw: raw["sessions"]["US"].update(close="10:30"), "too short"),
    ],
)
def test_a_broken_design_file_is_refused(tmp_path, spoil, message):
    raw = raw_config()
    spoil(raw)
    path = tmp_path / "council.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_settings(path)


@pytest.mark.parametrize(
    "calendar, day, short",
    [
        ("us", date(2026, 11, 26), True),    # Thanksgiving
        ("us", date(2026, 11, 27), True),
        ("us", date(2026, 12, 24), True),
        ("us", date(2026, 12, 31), False),   # a full day in New York
        ("us", date(2026, 7, 3), True),      # Independence Day observed
        ("us", date(2025, 7, 3), True),
        ("us", date(2021, 6, 18), False),    # not a holiday before 2022
        ("uk", date(2026, 12, 31), True),
        ("uk", date(2022, 12, 30), True),    # the eve is on a Saturday
        ("hong_kong", date(2026, 2, 16), True),
        ("japan", date(2026, 12, 31), False),
        ("europe", date(2026, 6, 15), False),
    ],
)
def test_known_short_days(calendar, day, short):
    assert bool(short_hours(calendar, day)) is short


def test_new_york_days_line_up_in_summer_and_winter():
    session = load_settings().market("SPX500_USD:US").session
    table = build_day_table(made_up_candles(), session)
    candles = made_up_candles()
    for day, opening_utc in (("2024-01-10", 14.5), ("2024-07-10", 13.5)):
        row = table.days.get_loc(pd.Timestamp(day))
        at = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=opening_utc)
        index = np.searchsorted(candles.time, int(at.timestamp()))
        assert table.open[row, 0] == candles.open[index]
        assert table.close[row, -1] == candles.close[index + 12]
    assert table.slots == 13


def test_a_missing_half_hour_carries_the_last_price_forward():
    session = load_settings().market("SPX500_USD:US").session
    candles = made_up_candles(end="2024-01-06")
    noon = datetime(2024, 1, 3, 17, 0, tzinfo=timezone.utc).timestamp()
    table = build_day_table(candles.take(candles.time != noon), session)
    row = table.days.get_loc(pd.Timestamp("2024-01-03"))
    assert table.mark[row, 5] == table.close[row, 4] == table.close[row, 5]
    assert np.isnan(table.high[row, 5])
    assert table.last_real_slot[row] == 12


def test_usual_move_never_looks_at_its_own_day_or_later():
    mark = np.random.default_rng(0).uniform(99, 101, (40, 6))
    before = usual_move(mark, 7)
    changed = mark.copy()
    changed[20:] *= 1.5
    np.testing.assert_array_equal(usual_move(changed, 7)[:21], before[:21])
    expected = np.abs(mark[13:20] / mark[13:20, :1] - 1).mean(axis=0)
    np.testing.assert_allclose(before[20, 1:], expected[1:])


def test_candles_before_a_moment():
    candles = made_up_candles(end="2024-01-04")
    cut = datetime(2024, 1, 3, tzinfo=timezone.utc)
    assert isinstance(candles.before(cut), Candles)
    assert len(candles.before(cut)) == 48
