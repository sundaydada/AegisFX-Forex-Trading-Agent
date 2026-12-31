"""Words about orders and closes that stay in view until they are read.

The page draws itself again after every click and every few seconds. An
ordinary st.error can vanish with that: the words about a failed close were
gone after a few seconds. "This order may have been filled" must stay, so such
words are kept in the session. They are shown in a box that does not scroll
away, because the buttons for orders are far down the page.
"""

from dashboard.theme import DEFAULT_PALETTE

NOTICES_KEY = "broker_notices"

# Streamlit names the class of a container after its key.
_BOX_KEY = "broker_notices_box"
_BOX_STYLE = f"""
<style>
.st-key-{_BOX_KEY} {{
    position: fixed;
    top: 4rem;
    left: 50%;
    transform: translateX(-50%);
    width: min(60rem, 92vw);
    max-height: 80vh;
    overflow-y: auto;
    z-index: 1000;
    padding: 1rem;
    background: {DEFAULT_PALETTE["page_background"]};
    border: 2px solid {DEFAULT_PALETTE["danger"]};
    border-radius: 12px;
}}
</style>
"""


def keep_notice(st_module, text: str) -> None:
    """Show these words from the next redraw on."""
    notices = st_module.session_state.setdefault(NOTICES_KEY, [])
    if text not in notices:
        notices.append(text)


def render_broker_notices(st_module) -> None:
    """Show what was kept, until the operator says it has been checked."""
    notices = st_module.session_state.get(NOTICES_KEY)
    if not notices:
        return
    with st_module.container(key=_BOX_KEY):
        st_module.markdown(_BOX_STYLE, unsafe_allow_html=True)
        for text in notices:
            st_module.error(text)
        if st_module.button("I have checked this", key="broker_notices_checked"):
            st_module.session_state[NOTICES_KEY] = []
            st_module.rerun()
