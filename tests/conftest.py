"""Pin the trading clock so results never depend on the day tests run.

Keep imports here minimal. Anything loaded in this file is loaded before
every test, which would blind the import safety tests.

The same is true for Streamlit. A test that needs it asks for app_test, and
then it runs after all the others.
"""

from datetime import datetime, timezone

import pytest

from execution import trading_session

MIDWEEK = datetime(2026, 8, 12, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _midweek_clock(monkeypatch):
    monkeypatch.setattr(trading_session, "utc_now", lambda: MIDWEEK)


@pytest.fixture
def app_test():
    """Streamlit's own way to run a page in a test."""
    from streamlit.testing.v1 import AppTest

    return AppTest


def pytest_collection_modifyitems(items):
    """Put the tests that load Streamlit last.

    Some tests prove that the way to an order works without Streamlit. They
    could not see that any more once another test has loaded it.
    """
    items.sort(key=lambda item: "app_test" in getattr(item, "fixturenames", ()))
