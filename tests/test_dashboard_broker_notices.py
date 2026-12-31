"""Words about an order must stay on the page until somebody has read them.

The dashboard draws itself again after every click and every few seconds, and
an ordinary st.error can vanish with that. "This order may have been filled"
must not vanish.
"""

from streamlit.testing.v1 import AppTest

WORDS = "the order may have been filled"


def _page():
    import streamlit as st

    from dashboard.broker_notices import keep_notice, render_broker_notices

    render_broker_notices(st)
    if st.button("order", key="order"):
        keep_notice(st, "the order may have been filled")
        st.rerun()


def _shown(page):
    assert not page.exception
    return [error.value for error in page.error]


def test_a_notice_stays_until_it_is_checked():
    page = AppTest.from_function(_page).run()
    assert _shown(page) == []
    page.button(key="order").click().run()
    for _ in range(3):
        assert _shown(page) == [WORDS]
        page.run()  # the page draws itself again
    page.button(key="broker_notices_checked").click().run()
    assert _shown(page) == []
    assert _shown(page.run()) == []


def test_the_same_words_are_shown_once():
    page = AppTest.from_function(_page).run()
    for _ in range(2):
        page.button(key="order").click().run()
    assert _shown(page) == [WORDS]
