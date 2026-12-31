"""The council's page: what it believes, does, and thinks of its own work.

load() reads the journal and returns plain data. render() draws it. The
page opens the journal read only, so nothing here can change a decision.
"""

from datetime import datetime, timezone
from html import escape
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go

from execution.council.critic import judge_apprentice, judge_edge
from execution.council.journal import Journal
from execution.council.replay import by_year, figures, unpack
from execution.risk_budget import HALT_DRAWDOWN_FRACTION, MODERATE_DRAWDOWN_THRESHOLD

ACCENT = "#22D3EE"
QUIET = "#8A97AE"
INK = "#E6ECF5"
GRID = "rgba(138, 151, 174, 0.18)"
SURFACE = "#111A2E"
_ALIVE_SECONDS = 180


def load(path) -> dict:
    """Everything the page shows, or an empty dict when there is no journal."""
    if not Path(path).exists():
        return {}
    journal = Journal(path, read_only=True)
    try:
        mode = journal.fact("mode", "watch")
        beat = journal.fact("heartbeat")
        return {
            "mode": mode,
            "heartbeat": datetime.fromisoformat(beat) if beat else None,
            "nav": journal.fact("nav"),
            "currency": journal.fact("currency", ""),
            "drawdown": journal.fact("drawdown", 0.0),
            "brake": journal.fact("brake"),
            "day": journal.fact("mind_day"),
            "plan": journal.plan(),
            "open": journal.open_trades(mode),
            "finished": journal.finished(mode),
            "decisions": journal.decisions(limit=400),
            "apprentice": judge_apprentice(journal.finished("apprentice")),
            "reviews": journal.reviews(limit=30),
            "problems": [n for n in journal.notes(limit=200) if n["level"] == "problem"],
            "replay": journal.fact("replay"),
        }
    finally:
        journal.close()


def is_alive(data: dict, now: datetime) -> bool:
    beat = data.get("heartbeat")
    return bool(beat) and (now - beat).total_seconds() < _ALIVE_SECONDS


def trust_rows(plan: dict) -> pd.DataFrame:
    """One row per market, the most trusted first."""
    rows = pd.DataFrame(
        [
            {
                "Market": row["name"],
                "Trust": row["trust"],
                "Risk per trade": row["risk"],
                "Record, yearly return over risk": row["seen"],
                "After doubt": row["believed"],
                "Leading version": row["leaders"][0]["words"],
            }
            for row in plan.values()
        ]
    )
    return rows.sort_values(
        ["Trust", "After doubt"], ascending=False, ignore_index=True
    )


def _layout(figure, height, **axes) -> go.Figure:
    figure.update_layout(
        height=height,
        margin=dict(l=8, r=48, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=INK, size=13),
        hoverlabel=dict(bgcolor=SURFACE, font_color=INK),
        showlegend=False,
        bargap=0.45,
        **axes,
    )
    figure.update_xaxes(gridcolor=GRID, zerolinecolor=GRID, automargin=True)
    figure.update_yaxes(gridcolor=GRID, zerolinecolor=GRID, automargin=True)
    return figure


def trust_chart(rows: pd.DataFrame) -> go.Figure:
    """Trust of every market that has earned money to trade with."""
    funded = rows[rows["Trust"] > 0].iloc[::-1]
    figure = go.Figure(
        go.Bar(
            x=funded["Trust"],
            y=funded["Market"],
            orientation="h",
            width=0.4,
            marker=dict(color=ACCENT, cornerradius=4),
            text=[f"{value:.0%}" for value in funded["Trust"]],
            textposition="outside",
            textfont=dict(color=INK),
            cliponaxis=False,
            customdata=funded[["Risk per trade", "Leading version"]],
            hovertemplate=(
                "<b>%{y}</b><br>trust %{x:.0%}<br>risks %{customdata[0]:.2%}"
                " of the account per trade<br>%{customdata[1]}<extra></extra>"
            ),
        )
    )
    return _layout(
        figure,
        70 + 44 * max(1, len(funded)),
        xaxis=dict(range=[0, 1], tickformat=".0%", dtick=0.25),
        yaxis=dict(showgrid=False),
    )


def growth_chart(returns: pd.Series) -> go.Figure:
    """Value of 100 over time, after costs."""
    value = 100 * (1 + returns).cumprod()
    figure = go.Figure(
        go.Scatter(
            x=value.index,
            y=value,
            mode="lines",
            line=dict(color=ACCENT, width=2),
            fill="tozeroy",
            fillcolor="rgba(34, 211, 238, 0.10)",
            hovertemplate="%{x|%d %b %Y}<br>value %{y:.1f}<extra></extra>",
        )
    )
    low, high = float(value.min()), float(value.max())
    figure.add_annotation(
        x=value.index[-1], y=value.iloc[-1], text=f"{value.iloc[-1]:.0f}",
        showarrow=False, xanchor="left", xshift=6, font=dict(color=INK),
    )
    return _layout(
        figure,
        300,
        hovermode="x unified",
        yaxis=dict(range=[low - 0.08 * (high - low), high + 0.08 * (high - low)]),
        xaxis=dict(showgrid=False),
    )


def _head(st, data, now) -> None:
    alive = is_alive(data, now)
    where = (
        "on paper, without real orders"
        if data["mode"] == "watch"
        else "on the OANDA practice account"
    )
    st.title("The council")
    if alive:
        st.success(f"At work {where}. Last look {data['heartbeat']:%d %b %H:%M} UTC.")
    else:
        st.warning("Not running. Start it with: python council.py watch")
    if data["brake"] and data["brake"]["size"] < 1:
        st.warning(f"The critic is braking: {data['brake']['reason']}.")
    if data["problems"]:
        latest = data["problems"][0]
        st.error(f"Latest problem, {latest['moment'][:16]} UTC: {latest['words']}")


def _numbers(st, data) -> None:
    nav, currency = data["nav"] or 0.0, data["currency"]
    earned = sum(trade["profit"] for trade in data["finished"])
    value, result, fall, trades = st.columns(4)
    value.metric("Account value", f"{nav:,.0f} {currency}")
    result.metric(
        "Result so far", f"{earned:+,.0f} {currency}",
        help="Every finished trade since the council began in this mode.",
    )
    fall.metric(
        "Below its highest value", f"{data['drawdown']:.1%}",
        help=(
            f"Risk is halved from {MODERATE_DRAWDOWN_THRESHOLD:.0%} on, and new"
            f" trades stop at {HALT_DRAWDOWN_FRACTION:.0%}."
        ),
    )
    trades.metric(
        "Open trades", len(data["open"]),
        help=f"{len(data['finished'])} trades are finished.",
    )


def _open_trades(st, data) -> None:
    if not data["open"]:
        return
    st.subheader("Open now")
    st.dataframe(
        [
            {
                "Market": trade["pair"],
                "Side": "bought" if trade["side"] > 0 else "sold",
                "Size": trade["units"],
                "Price": trade["open_price"],
                "Stop": trade["stop_price"],
                "At risk": f"{trade['risk_amount']:,.0f} {data['currency']}",
                "Since (UTC)": trade["opened"][:16].replace("T", " "),
            }
            for trade in data["open"]
        ],
        width="stretch",
        hide_index=True,
    )


def _beliefs(st, data) -> None:
    st.subheader("What it trusts today")
    if not data["plan"]:
        st.info("The first plan appears after its first learning run.")
        return
    rows = trust_rows(data["plan"])
    funded = int((rows["Trust"] > 0).sum())
    st.write(
        f"{funded} of {len(rows)} markets have earned money to trade with."
        " The others are watched every half hour but get nothing."
    )
    if funded:
        st.plotly_chart(trust_chart(rows), width="stretch")
    with st.expander("All markets"):
        st.dataframe(
            rows, width="stretch", hide_index=True,
            column_config={
                "Trust": st.column_config.NumberColumn(format="percent"),
                "Risk per trade": st.column_config.NumberColumn(format="percent"),
                "Record, yearly return over risk": st.column_config.NumberColumn(format="%.2f"),
                "After doubt": st.column_config.NumberColumn(format="%.2f"),
            },
        )


def _decisions(st, data) -> None:
    st.subheader("Its latest decisions")
    names = {key: row["name"] for key, row in data["plan"].items()}
    quiet = ("waits", "no view", "watches")
    telling = [d for d in data["decisions"] if d["action"] not in quiet]
    everything = st.toggle("Show every look, also the quiet ones")
    chosen = (data["decisions"] if everything else telling)[:40]
    if not chosen:
        st.info("Nothing to act on yet. It looks at every market each half hour.")
        return
    st.dataframe(
        [
            {
                "Time (UTC)": d["moment"][:16].replace("T", " "),
                "Who": "apprentice" if d["mode"] == "apprentice" else "council",
                "Market": names.get(d["market"], d["market"]),
                "Decision": d["action"],
                "Why": d["reason"],
                "Votes": f"{d['support']:+.1%}" if d["support"] is not None else "",
            }
            for d in chosen
        ],
        width="stretch",
        hide_index=True,
    )


def _reviews(st, data) -> None:
    st.subheader("What it thinks of its own work")
    if not data["reviews"]:
        st.info("The first review is written on the evening of its first full day.")
        return
    day = st.selectbox("Day", [review["day"] for review in data["reviews"]])
    story = next(r["story"] for r in data["reviews"] if r["day"] == day)
    for part in story.split("\n\n"):
        title, *lines = part.split("\n")
        st.markdown(f"**{escape(title)}**")
        st.markdown("  \n".join(escape(line) for line in lines))


def _apprentice(st, data) -> None:
    st.subheader("The apprentice")
    st.write(
        "A new idea on trial: buy US stock indices after a weak close. It"
        " trades on paper only and gets money when its live record is"
        " convincing and you agree."
    )
    record = data["apprentice"]
    trades, average, verdict = st.columns(3)
    trades.metric("Finished trades", record["trades"])
    average.metric(
        "Average result a day", f"{record['average']:+.2f} R",
        help="1 R is the amount lost when the protective stop is hit.",
    )
    verdict.metric("Chance that it is real", f"{record['chance']:.0%}")
    st.write(f"Verdict: {record['verdict']}.")


def _replay(st, data) -> None:
    st.subheader("How this design did on past prices")
    if not data["replay"]:
        st.info("The replay appears after the first learning run.")
        return
    total = figures(data["replay"])
    st.write(
        "100 at the start of 2012, after costs and inside every risk limit."
        " The design was chosen after seeing these years, so this is not proof."
        " Only the live record can show whether it works."
    )
    yearly, fall, sharpe = st.columns(3)
    yearly.metric("A year on average", f"{total['yearly']:+.1%}")
    fall.metric("Worst fall", f"{total['worst_fall']:.1%}")
    sharpe.metric(
        "Return over risk (Sharpe)", f"{total['sharpe']:.2f}",
        help="Above 1 is very good. Zero means nothing was earned for the risk.",
    )
    st.plotly_chart(growth_chart(unpack(data["replay"])), width="stretch")
    edge = judge_edge(unpack(data["replay"]))
    if edge:
        (st.warning if edge.fading else st.write)(edge.words)
    with st.expander("Year by year"):
        st.dataframe(
            [
                {
                    "Year": str(row["year"]),
                    "Result": f"{row['result']:+.1%}",
                    "Worst fall": f"{row['worst_fall']:.1%}",
                }
                for row in reversed(by_year(data["replay"]))
            ],
            width="stretch",
            hide_index=True,
        )


def render(st, data: dict, *, now: datetime = None) -> None:
    now = now or datetime.now(timezone.utc)
    if not data:
        st.title("The council")
        st.info("It has not started yet. Start it with: python council.py watch")
        return
    _head(st, data, now)
    _numbers(st, data)
    _open_trades(st, data)
    _beliefs(st, data)
    _decisions(st, data)
    _reviews(st, data)
    _apprentice(st, data)
    _replay(st, data)
