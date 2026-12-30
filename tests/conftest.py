"""Pin the trading clock so results never depend on the day tests run.

Keep imports here minimal. Anything loaded in this file is loaded before
every test, which would blind the import safety tests.
"""

from datetime import datetime, timezone

import pytest

from execution import trading_session

MIDWEEK = datetime(2026, 8, 12, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _midweek_clock(monkeypatch):
    monkeypatch.setattr(trading_session, "utc_now", lambda: MIDWEEK)
