"""Streamlit page for the council. Opens from the menu of dashboard/app.py."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from dashboard.council_view import load, render
from dashboard.theme import apply_dashboard_theme

st.set_page_config(page_title="AegisFX Council", layout="wide")
apply_dashboard_theme(st)
render(st, load(ROOT / "council_journal.db"))
