import os
import sys
import time
from datetime import datetime, timezone

import streamlit as st
import pandas as pd

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from execution.persistent_trade_state_manager import PersistentTradeStateManager
from execution.risk_exposure import compute_risk_exposure
from execution.trading_control import is_trading_enabled, set_trading_enabled
from execution.autonomy_settings import AutonomySettingsManager
from execution.startup_logging import log_db_path_once
from execution.performance_metrics import compute_performance_metrics, compute_daily_performance
from brokers.oanda_broker import OandaBroker
from ai.market_analysis_service import MarketAnalysisService
from ai.ai_analysis_history import AIAnalysisHistoryManager
from ai.strategy_recommendation_service import StrategyRecommendationService
from ai.regime_transition_tracker import RegimeTransitionTracker
from ai.trade_proposal_service import TradeProposalService
from ai.proposal_approval_queue import ProposalApprovalQueue
from ai.proposal_analytics import ProposalAnalytics
from ai.strategy_attribution import StrategyAttributionAnalytics
from ai.recommendation_accuracy import RecommendationAccuracyAnalytics
from execution.autonomy_gate import DEFAULT_PROPOSAL_MAX_AGE_HOURS
from dashboard.reviewed_execution_controller import (
    execute_reviewed_proposal_from_dashboard,
    preview_reviewed_proposal_from_dashboard,
)
from market_data.alpha_vantage_price_feed import get_fx_price, get_fx_intraday
from market_data.market_context import build_market_context
from dashboard.approval_snapshot import load_approval_queue_snapshot
from dashboard.broker_notices import keep_notice, render_broker_notices
from dashboard.production_view import (
    render_approved_proposal_row,
    render_pending_proposal_row,
    render_production_hero,
    render_recent_decision_row,
    render_system_status_tiles,
)
from dashboard.theme import apply_dashboard_theme
from autonomy_usdcad_cycle import run_cycle
from autonomy_usdcad_wiring import build_dependencies, check_readiness

MAX_ALLOWED_EXPOSURE = 100.0
MAX_QUOTE_AGE_SECONDS = 60.0
# Display bound only — the full pending history stays in the database
# and in pending_proposals for totals and analytics.
PENDING_DISPLAY_LIMIT = 50
# Confirmation-time bounds. Market-derived evidence is re-resolved at
# confirmation, so the entry may drift within this band and the reviewed
# evidence must still be recent; anything beyond either bound sends the
# operator back to Review Trade.
MAX_ENTRY_DRIFT_PIPS = 2.0
REVIEW_MAX_AGE_SECONDS = 120.0


@st.cache_data(ttl=30)
def cached_ai_analysis(market_data_json: str) -> dict:
    """Cache AI analysis for 30 seconds keyed by market data JSON."""
    import json
    service = MarketAnalysisService()
    return service.analyze_market_context(json.loads(market_data_json))


@st.cache_data(ttl=30)
def cached_market_prices(pairs: tuple) -> dict:
    """Cache live price fetches for 30 seconds."""
    prices = {}
    for pair in pairs:
        price_data = get_fx_price(pair)
        if "error" not in price_data:
            prices[pair] = price_data.get("price", 0.0)
    return prices


@st.cache_data(ttl=300)
def cached_market_context(pairs: tuple) -> dict:
    """
    Cache intraday candles -> market context for 5 minutes.
    Long TTL because Alpha Vantage free tier is rate-limited (5 req/min).
    """
    context = {}
    for pair in pairs:
        intraday = get_fx_intraday(pair, interval="5min", outputsize="compact")
        candles = intraday.get("candles", [])
        if candles:
            context[pair] = build_market_context(pair, candles)
    return context

# Load .env
env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ[key.strip()] = value.strip()

# --- Page Config ---
st.set_page_config(
    page_title="AegisFX Dashboard",
    layout="wide",
)
apply_dashboard_theme(st)

st.title("AegisFX Trading Dashboard")
render_broker_notices(st)

# --- Connect to broker (used by multiple panels) ---
from brokers.broker_health import BrokerHealthMonitor
broker_health = BrokerHealthMonitor()
broker = None
balance = 0.0
positions = []
OANDA_API_KEY = os.getenv("OANDA_DEMO_API_KEY", "")
OANDA_ACCOUNT_ID = os.getenv("OANDA_ACCOUNT_ID", "")
OANDA_BASE_URL = "https://api-fxpractice.oanda.com"
try:
    broker = OandaBroker(
        api_key=OANDA_API_KEY,
        account_id=OANDA_ACCOUNT_ID,
        base_url=OANDA_BASE_URL,
        health=broker_health,
    )
    balance = broker.get_account_balance()
    positions = broker.get_open_positions()
except Exception:
    pass

broker_connected = broker_health.connected

# --- P&L Panel (Top, Full Width, Dominant) ---
# NOTE: Dollar P&L sourced from broker until get_metrics() tracks dollar values.
# Broker data is supplemental — metrics remain source of truth for trade counts.
unrealized_pnl = sum(p.get("unrealized_pl", 0.0) for p in positions)
equity = balance + unrealized_pnl
peak_equity = max(equity, balance)
drawdown_pct = ((peak_equity - equity) / peak_equity * 100) if peak_equity > 0 else 0.0

# Action signal — drawdown overrides P&L (systemic health > current moment)
if drawdown_pct >= 4.0:
    signal_text = "DRAWDOWN WARNING"
elif unrealized_pnl > 0:
    signal_text = "PROFIT"
else:
    signal_text = "LOSS"

pnl_sign = "+" if unrealized_pnl >= 0 else ""
signal_tone = {
    "DRAWDOWN WARNING": "danger",
    "PROFIT": "success",
    "LOSS": "warning",
}[signal_text]

render_production_hero(
    st,
    label="UNREALIZED P&L",
    value=f"{pnl_sign}${unrealized_pnl:,.2f}",
    status_label=signal_text,
    status_tone=signal_tone,
)

pnl_col1, pnl_col2, pnl_col3 = st.columns(3)
pnl_col1.metric("Account Balance", f"${balance:,.2f}")
pnl_col2.metric("Drawdown from Peak", f"{drawdown_pct:.2f}%")
pnl_col3.metric("Equity", f"${equity:,.2f}")

st.divider()

# --- Connect to state ---
DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "dry_run_sustained.db",
)

DRAWDOWN_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "drawdown_high_water.db",
)

START_OF_DAY_NAV_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "start_of_day_nav.db",
)

log_db_path_once("dashboard", DB_PATH)
state_manager = PersistentTradeStateManager(db_path=DB_PATH)
all_trades = state_manager.get_all_trades()

# --- Performance KPIs ---
perf = compute_performance_metrics(all_trades)

kpi_col1, kpi_col2, kpi_col3, kpi_col4 = st.columns(4)
kpi_col1.metric("Closed Trades", perf["total_trades"] if perf["total_trades"] > 0 else "-")
kpi_col2.metric("Win Rate", f"{perf['win_rate']:.1f}%" if perf["total_trades"] > 0 else "-")
kpi_col3.metric("Total Profit", f"${perf['total_profit']:,.4f}" if perf["total_trades"] > 0 else "-")
kpi_col4.metric("Total Pips", f"{perf['total_pips']:.1f}" if perf["total_trades"] > 0 else "-")

st.divider()

# --- Daily Performance ---
st.subheader("Daily Performance (Consistency View)")

daily_metrics = compute_daily_performance(all_trades)

if daily_metrics:
    daily_table = []
    for day in daily_metrics:
        daily_table.append({
            "Date": day["date"],
            "Trades": day["trades"],
            "Win %": f"{day['win_rate']:.1f}%",
            "Pips": f"{day['pips']:.4f}",
            "Profit ($)": f"{day['profit']:.2f}",
        })
    st.dataframe(daily_table, width="stretch")
else:
    st.info("No closed trades available yet.")

st.divider()

# --- Equity Curve ---
st.subheader("Equity Curve")

equity_trades = [t for t in all_trades if t.get("status") == "CLOSED" and t.get("closed_at")]
equity_trades.sort(key=lambda t: t.get("closed_at", ""))

if equity_trades:
    cumulative = 0.0
    curve_data = []
    for t in equity_trades:
        entry_price = float(t.get("fill_price", 0.0))
        close_price = float(t.get("close_price", 0.0))
        direction = t.get("direction", "")
        size = float(t.get("position_size", t.get("units", 0)))

        if direction == "Long":
            pip_diff = close_price - entry_price
        elif direction == "Short":
            pip_diff = entry_price - close_price
        else:
            pip_diff = 0.0

        cumulative += pip_diff * size
        curve_data.append({
            "Time": t["closed_at"][:19],
            "Cumulative Profit": round(cumulative, 4),
        })

    curve_df = pd.DataFrame(curve_data)
    curve_df["Time"] = pd.to_datetime(curve_df["Time"])
    curve_df = curve_df.set_index("Time")
    st.line_chart(curve_df, use_container_width=True)
else:
    st.info("No equity curve data available yet.")

st.divider()

# --- Section B: Current Positions + Risk Exposure (side-by-side) ---
filled_trades = [t for t in all_trades if t.get("status") == "FILLED"]

pos_col, risk_col = st.columns(2)

# --- Left: Current Positions ---
with pos_col:
    st.subheader("Current Positions")

    if filled_trades:
        # Build broker lookup for live enrichment (pair+direction -> list of matches)
        broker_lookup = {}
        for p in positions:
            key = (p.get("currency_pair", ""), p.get("direction", ""))
            broker_lookup.setdefault(key, []).append(p)

        pos_data = []
        for t in filled_trades:
            pair = t.get("currency_pair", "")
            direction = t.get("direction", "")
            matches = broker_lookup.get((pair, direction), [])

            if len(matches) == 1:
                current_price = matches[0].get("average_price", "-")
                unrealized_pl = matches[0].get("unrealized_pl", "-")
            else:
                if len(matches) > 1:
                    print(f"WARNING: Multiple broker positions for {pair} {direction}, skipping enrichment")
                current_price = "-"
                unrealized_pl = "-"

            pos_data.append({
                "Request ID": t.get("request_id", ""),
                "Pair": pair,
                "Direction": direction,
                "Units": t.get("position_size", t.get("units", "")),
                "Entry Price": t.get("fill_price", ""),
                "Current Price": current_price,
                "Unrealized P&L": unrealized_pl,
            })

        st.dataframe(pos_data, width="stretch")

        # Close All button
        if st.button("Close All Positions", type="primary"):
            close_errors = []
            for t in filled_trades:
                rid = t.get("request_id")
                pair = t.get("currency_pair", "")
                direction = t.get("direction", "")
                units = float(t.get("position_size", t.get("units", 0)))

                if not rid or not broker:
                    continue

                print(f"Closing position at broker: {rid} | {pair} {direction} {units}")
                result = broker.close_position(pair, units, direction)

                if result.get("status") == "SUCCESS":
                    print(f"Broker close SUCCESS: {rid}")
                    state_manager.close_trade(
                        rid,
                        close_price=result.get("close_price"),
                        exit_timestamp=result.get("timestamp"),
                    )
                    print(f"State updated to CLOSED: {rid}")
                else:
                    status = str(result.get("status"))  # FAILED or UNKNOWN
                    print(f"Broker close {status}: {rid} — {result.get('reason')}")
                    close_errors.append(
                        f"Close {status.lower()}: {pair}: {result.get('reason')}"
                    )

            for err in close_errors:
                keep_notice(st, err)
            st.rerun()

        # Per-pair close buttons
        open_pairs = sorted(set(
            t.get("currency_pair", "") for t in filled_trades
        ))

        if open_pairs:
            st.caption("Close by pair")
            btn_cols = st.columns(len(open_pairs))
            for i, pair_name in enumerate(open_pairs):
                with btn_cols[i]:
                    if st.button(f"Close {pair_name}", key=f"close_{pair_name}"):
                        close_errors = []
                        for t in filled_trades:
                            if t.get("currency_pair") != pair_name:
                                continue

                            rid = t.get("request_id")
                            direction = t.get("direction", "")
                            units = float(t.get("position_size", t.get("units", 0)))

                            if not rid or not broker:
                                continue

                            print(f"Closing position at broker: {rid} | {pair_name} {direction} {units}")
                            result = broker.close_position(pair_name, units, direction)

                            if result.get("status") == "SUCCESS":
                                print(f"Broker close SUCCESS: {rid}")
                                state_manager.close_trade(
                                    rid,
                                    close_price=result.get("close_price"),
                                    exit_timestamp=result.get("timestamp"),
                                )
                                print(f"State updated to CLOSED: {rid}")
                            else:
                                status = str(result.get("status"))  # FAILED or UNKNOWN
                                print(f"Broker close {status}: {rid} — {result.get('reason')}")
                                close_errors.append(
                                    f"Close {status.lower()}: {pair_name}: {result.get('reason')}"
                                )

                        for err in close_errors:
                            keep_notice(st, err)
                        st.rerun()
    else:
        st.info("No open positions.")

# --- Right: Risk Exposure ---
with risk_col:
    st.subheader("Risk Exposure")

    net_exposure, total_exposure, utilization_pct = compute_risk_exposure(
        filled_trades, max_allowed_exposure=MAX_ALLOWED_EXPOSURE
    )

    # Action signal
    if utilization_pct > 90:
        risk_signal = "CRITICAL"
        risk_color = "#FF4444"
    elif utilization_pct > 70:
        risk_signal = "HIGH"
        risk_color = "#FF8800"
    elif utilization_pct > 40:
        risk_signal = "MEDIUM"
        risk_color = "#FFAA00"
    else:
        risk_signal = "LOW"
        risk_color = "#00CC66"

    st.markdown(
        f"""
        <span style="background-color:{risk_color}; color:white; padding:4px 12px;
                     border-radius:4px; font-size:14px; font-weight:bold;">
            {risk_signal}
        </span>
        """,
        unsafe_allow_html=True,
    )

    st.metric("Total Exposure", f"{total_exposure:.1f}")
    st.metric("Max Allowed", f"{MAX_ALLOWED_EXPOSURE:.1f}")
    st.metric("Utilization", f"{utilization_pct:.1f}%")

    if net_exposure:
        st.caption("Net Exposure by Currency")
        exposure_data = [{"Currency": k, "Exposure": v} for k, v in net_exposure.items()]
        st.dataframe(exposure_data, width="stretch")
    else:
        st.info("No exposure data.")

st.divider()

# --- Section C: AI Agreement (full width) ---

class _NullCtx:
    def __enter__(self): return self
    def __exit__(self, *a): return False

ai_col = _NullCtx()
alerts_col = _NullCtx()

# --- AI Agreement ---
with ai_col:
    st.subheader("AI Agreement")

    # Build market context from real intraday candles (5-min interval, last ~100 candles)
    import json as _json
    pairs_to_analyze = ("EUR/USD", "GBP/USD", "USD/JPY")
    market_data = cached_market_context(pairs_to_analyze)

    if market_data:
        ai_state = cached_ai_analysis(_json.dumps(market_data, sort_keys=True))
    else:
        ai_state = {"regime": "UNKNOWN", "summary": "No market data", "confidence": 0, "pair_analysis": {}}

    # Record analysis history (observational only — never read by execution)
    try:
        history_mgr = AIAnalysisHistoryManager(db_path="ai_analysis_history.db")
        history_mgr.record_analysis(ai_state)
        history_mgr.close()
    except Exception as e:
        print(f"WARNING: Failed to record AI analysis history: {e}")

    # Track regime transitions (observational only)
    try:
        transition_tracker = RegimeTransitionTracker(db_path="regime_transitions.db")
        _regime = ai_state.get("regime", "UNKNOWN")
        _confidence = int(ai_state.get("confidence", 0))
        transition_tracker.record_regime(_regime, _confidence)
        transition_tracker.close()
    except Exception as e:
        print(f"WARNING: Failed to record regime transition: {e}")

    regime = ai_state.get("regime", "UNKNOWN")
    summary = ai_state.get("summary", "")
    confidence = int(ai_state.get("confidence", 0))
    pair_analysis = ai_state.get("pair_analysis", {})

    # Action signal — agents_agree is True if regime is known
    agents_agree = regime != "UNKNOWN"
    if agents_agree and confidence > 70:
        ai_signal = "STRONG"
        ai_color = "#00CC66"
    elif agents_agree and confidence < 50:
        ai_signal = "WEAK"
        ai_color = "#FFAA00"
    else:
        ai_signal = "DIVERGING"
        ai_color = "#FF4444"

    st.markdown(
        f"""
        <span style="background-color:{ai_color}; color:white; padding:4px 12px;
                     border-radius:4px; font-size:14px; font-weight:bold;">
            {ai_signal}
        </span>
        """,
        unsafe_allow_html=True,
    )

    if regime == "UNKNOWN":
        st.warning("AI analysis unavailable")

    st.metric("Current Regime", regime)
    st.metric("Model Confidence", f"{confidence}%")

    # Deterministic strategy recommendation
    recommendation = StrategyRecommendationService.recommend_strategy(ai_state, market_data)

    risk_mode = recommendation["risk_mode"]
    if risk_mode == "NORMAL":
        risk_mode_color = "#00CC66"
    elif risk_mode == "REDUCED":
        risk_mode_color = "#FFAA00"
    else:
        risk_mode_color = "#FF4444"

    exec_color = "#00CC66" if recommendation["execution_allowed"] else "#FF4444"
    exec_text = "ALLOWED" if recommendation["execution_allowed"] else "BLOCKED"

    st.markdown(
        f"""
        <div style="margin-top:8px;">
            <span style="background-color:{risk_mode_color}; color:white; padding:3px 10px;
                         border-radius:4px; font-size:12px; font-weight:bold; margin-right:6px;">
                RISK: {risk_mode}
            </span>
            <span style="background-color:{exec_color}; color:white; padding:3px 10px;
                         border-radius:4px; font-size:12px; font-weight:bold;">
                EXEC: {exec_text}
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.metric("Recommended Strategy", recommendation["recommended_strategy"])
    st.metric("Trade Bias", recommendation["trade_bias"])
    st.caption(f"Reason: {recommendation['reason']}")

    if summary:
        st.caption("AI Summary")
        st.write(summary)

    if pair_analysis:
        st.caption("Per-Pair Analysis")
        per_pair_bias = recommendation.get("per_pair_bias") or {}
        for pair, note in pair_analysis.items():
            pair_bias = per_pair_bias.get(pair)
            bias_label = f" ({pair_bias})" if pair_bias else ""
            st.markdown(f"**{pair}**{bias_label} — {note}")

st.divider()

# --- AI Trade Proposals ---
st.subheader("AI Trade Proposals")

proposals = TradeProposalService.generate_trade_proposals(ai_state, recommendation)

# Enqueue proposals (duplicates auto-ignored by proposal_id hash)
if proposals:
    try:
        approval_queue = ProposalApprovalQueue(db_path="proposal_approvals.db")
        approval_queue.add_proposals(proposals)
        approval_queue.close()
    except Exception as e:
        print(f"WARNING: Failed to enqueue proposals: {e}")

if proposals:
    proposal_rows = []
    for p in proposals:
        proposal_rows.append({
            "Pair": p["pair"],
            "Direction": p["direction"],
            "Size": p["suggested_size"],
            "Confidence": f"{p['confidence']}%",
            "Strategy": p["strategy"],
            "Reason": p["reason"],
        })
    st.dataframe(proposal_rows, width="stretch")
    st.caption("Proposals are advisory only — require operator approval before execution.")
else:
    st.info("No AI trade proposals available.")

st.divider()

# --- AI Approval Queue ---
st.subheader("AI Approval Queue")

try:
    snapshot = load_approval_queue_snapshot(
        db_path="proposal_approvals.db",
        max_age_hours=DEFAULT_PROPOSAL_MAX_AGE_HOURS,
    )
    pending_proposals = snapshot["pending"]
    approved_proposals = snapshot["approved"]
    recent_decisions = snapshot["recent"]
except Exception as e:
    print(f"WARNING: Failed to load approval queue: {e}")
    pending_proposals = []
    approved_proposals = []
    recent_decisions = []

if pending_proposals:
    st.caption(
        f"{len(pending_proposals)} pending proposal(s) — awaiting decision"
        " · showing newest "
        f"{min(len(pending_proposals), PENDING_DISPLAY_LIMIT)}"
    )

    def _approve_pending_proposal(proposal_id: str) -> None:
        aq = ProposalApprovalQueue(db_path="proposal_approvals.db")
        aq.approve_proposal(proposal_id)
        aq.close()
        st.rerun()

    def _reject_pending_proposal(proposal_id: str) -> None:
        aq = ProposalApprovalQueue(db_path="proposal_approvals.db")
        aq.reject_proposal(proposal_id)
        aq.close()
        st.rerun()

    for p in pending_proposals[-PENDING_DISPLAY_LIMIT:]:
        with st.container():
            render_pending_proposal_row(
                st,
                p,
                on_approve=_approve_pending_proposal,
                on_reject=_reject_pending_proposal,
            )
else:
    st.info("No proposals pending approval.")

# Approved proposals awaiting execution
if approved_proposals:
    st.caption(f"{len(approved_proposals)} approved proposal(s) — awaiting execution")

    def _review_approved_proposal(proposal, raw_stop_loss_price) -> None:
        proposal_id = str(proposal["proposal_id"])
        preview_key = f"reviewed_preview_{proposal_id}"

        try:
            result = preview_reviewed_proposal_from_dashboard(
                proposal=proposal,
                raw_stop_loss_price=raw_stop_loss_price,
                api_key=OANDA_API_KEY,
                account_id=OANDA_ACCOUNT_ID,
                base_url=OANDA_BASE_URL,
                trade_state_db_path=DB_PATH,
                drawdown_db_path=DRAWDOWN_DB_PATH,
                start_of_day_nav_db_path=START_OF_DAY_NAV_DB_PATH,
                approval_db_path="proposal_approvals.db",
                max_currency_exposure=MAX_ALLOWED_EXPOSURE,
                max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
                now_utc=datetime.now(timezone.utc),
            )
        except Exception as e:
            st.session_state.pop(preview_key, None)
            st.error(f"Review error: {str(e)}")
            return

        if not isinstance(result, dict) or result.get("success") is False:
            failure_message = ""
            if isinstance(result, dict):
                failure_message = str(result.get("message", ""))
            st.session_state.pop(preview_key, None)
            st.error(f"Review failed: {failure_message}")
            return

        st.session_state[preview_key] = result
        st.rerun()

    def _confirm_approved_proposal(proposal, raw_stop_loss_price) -> None:
        proposal_id = str(proposal["proposal_id"])
        preview_key = f"reviewed_preview_{proposal_id}"
        stored_preview = st.session_state.get(preview_key)

        if not isinstance(stored_preview, dict):
            st.error(
                "No reviewed preview exists for this proposal —"
                " press Review Trade first."
            )
            return

        # Operator-controlled evidence only. entry_price, units,
        # risk_amount, and quote_timestamp are market-derived and are
        # re-resolved at execution time, so they are bounded below
        # rather than matched exactly.
        decision_evidence_fields = (
            "proposal_id",
            "pair",
            "direction",
            "risk_fraction",
            "stop_loss_price",
            "raw_stop_loss_price",
            "drawdown_fraction",
        )

        if raw_stop_loss_price != stored_preview.get("raw_stop_loss_price"):
            st.session_state.pop(preview_key, None)
            st.error(
                "The protective stop input changed after review —"
                " review again before confirming."
            )
            return

        confirmation_now = datetime.now(timezone.utc)

        reviewed_timestamp = stored_preview.get("quote_timestamp")
        parsed_review_time = None
        if isinstance(reviewed_timestamp, datetime):
            parsed_review_time = reviewed_timestamp
        elif isinstance(reviewed_timestamp, str):
            review_text = reviewed_timestamp.strip()
            if review_text.endswith("Z"):
                review_text = review_text[:-1] + "+00:00"
            try:
                parsed_review_time = datetime.fromisoformat(review_text)
            except ValueError:
                parsed_review_time = None

        review_age_seconds = None
        if parsed_review_time is not None:
            if parsed_review_time.tzinfo is None:
                parsed_review_time = parsed_review_time.replace(
                    tzinfo=timezone.utc
                )
            else:
                parsed_review_time = parsed_review_time.astimezone(
                    timezone.utc
                )
            # The quote resolver tolerates a small future-clock skew, so
            # a slightly negative age is legitimate and clamps to zero.
            review_age_seconds = max(
                0.0,
                (confirmation_now - parsed_review_time).total_seconds(),
            )

        if (
            review_age_seconds is None
            or review_age_seconds > REVIEW_MAX_AGE_SECONDS
        ):
            st.session_state.pop(preview_key, None)
            st.error(
                "The reviewed evidence is missing a usable quote time or"
                f" is older than {REVIEW_MAX_AGE_SECONDS} seconds —"
                " review again before confirming."
            )
            return

        try:
            fresh_preview = preview_reviewed_proposal_from_dashboard(
                proposal=proposal,
                raw_stop_loss_price=raw_stop_loss_price,
                api_key=OANDA_API_KEY,
                account_id=OANDA_ACCOUNT_ID,
                base_url=OANDA_BASE_URL,
                trade_state_db_path=DB_PATH,
                drawdown_db_path=DRAWDOWN_DB_PATH,
                start_of_day_nav_db_path=START_OF_DAY_NAV_DB_PATH,
                approval_db_path="proposal_approvals.db",
                max_currency_exposure=MAX_ALLOWED_EXPOSURE,
                max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
                now_utc=confirmation_now,
            )
        except Exception as e:
            st.session_state.pop(preview_key, None)
            st.error(
                f"Fresh review error: {str(e)} — review again"
                " before confirming."
            )
            return

        if (
            not isinstance(fresh_preview, dict)
            or fresh_preview.get("success") is False
        ):
            failure_message = ""
            if isinstance(fresh_preview, dict):
                failure_message = str(fresh_preview.get("message", ""))
            st.session_state.pop(preview_key, None)
            st.error(
                f"Fresh review failed: {failure_message} — review again"
                " before confirming."
            )
            return

        changed_decision_fields = [
            field
            for field in decision_evidence_fields
            if stored_preview.get(field) != fresh_preview.get(field)
        ]
        if changed_decision_fields:
            st.session_state.pop(preview_key, None)
            st.error(
                "Reviewed decision evidence changed ("
                + ", ".join(changed_decision_fields)
                + ") — review again before confirming."
            )
            return

        base_currency, separator, quote_currency = str(
            proposal.get("pair", "")
        ).upper().partition("/")
        pair_is_valid = (
            separator == "/"
            and len(base_currency) == 3
            and len(quote_currency) == 3
            and base_currency.isalpha()
            and quote_currency.isalpha()
        )
        pip_size = 0.01 if quote_currency == "JPY" else 0.0001

        try:
            reviewed_entry_price = float(
                stored_preview.get("entry_price")
            )
            fresh_entry_price = float(fresh_preview.get("entry_price"))
        except (TypeError, ValueError):
            reviewed_entry_price = 0.0
            fresh_entry_price = 0.0

        entry_prices_are_valid = (
            0.0 < reviewed_entry_price < float("inf")
            and 0.0 < fresh_entry_price < float("inf")
        )

        if not pair_is_valid or not entry_prices_are_valid:
            st.session_state.pop(preview_key, None)
            st.error(
                "The entry-price evidence could not be compared —"
                " review again before confirming."
            )
            return

        entry_drift_pips = (
            abs(fresh_entry_price - reviewed_entry_price) / pip_size
        )
        if entry_drift_pips > MAX_ENTRY_DRIFT_PIPS:
            st.session_state.pop(preview_key, None)
            st.error(
                f"The entry price moved {entry_drift_pips:.1f} pips since"
                f" review (maximum {MAX_ENTRY_DRIFT_PIPS} pips) —"
                " review again before confirming."
            )
            return

        try:
            result = execute_reviewed_proposal_from_dashboard(
                proposal=proposal,
                raw_stop_loss_price=raw_stop_loss_price,
                api_key=OANDA_API_KEY,
                account_id=OANDA_ACCOUNT_ID,
                base_url=OANDA_BASE_URL,
                trade_state_db_path=DB_PATH,
                drawdown_db_path=DRAWDOWN_DB_PATH,
                start_of_day_nav_db_path=START_OF_DAY_NAV_DB_PATH,
                approval_db_path="proposal_approvals.db",
                max_currency_exposure=MAX_ALLOWED_EXPOSURE,
                max_quote_age_seconds=MAX_QUOTE_AGE_SECONDS,
                now_utc=datetime.now(timezone.utc),
            )
        except Exception as e:
            # It may have come after the order, so nothing is claimed here.
            keep_notice(
                st,
                f"Execution error: {proposal.get('pair')}: {str(e)}. Look at"
                " the open trades at OANDA before doing anything else.",
            )
        else:
            if isinstance(result, dict) and result.get("success") is True:
                st.session_state.pop(preview_key, None)
                st.success(f"Executed: {result.get('message', '')}")
            else:
                failure_message, answer = "", {}
                if isinstance(result, dict):
                    failure_message = str(result.get("message", ""))
                    answer = result.get("execution_result") or {}
                unknown = answer.get("execution_status") == "Unknown"
                keep_notice(
                    st,
                    f"Execution {'unknown' if unknown else 'failed'}:"
                    f" {proposal.get('pair')}: {failure_message}",
                )

        st.rerun()

    for p in approved_proposals:
        with st.container():
            raw_stop_loss_price = st.text_input(
                "Protective stop-loss price",
                value="",
                key=f"stop_loss_price_{p['proposal_id']}",
                help="Enter the absolute price. Example: 1.07250",
            )
            proposal_id = str(p["proposal_id"])
            preview_key = f"reviewed_preview_{proposal_id}"
            reviewed_preview = st.session_state.get(preview_key)
            render_approved_proposal_row(
                st,
                p,
                on_review=(
                    lambda selected_proposal, raw_stop=raw_stop_loss_price: (
                        _review_approved_proposal(selected_proposal, raw_stop)
                    )
                ),
                on_confirm=(
                    lambda selected_proposal, raw_stop=raw_stop_loss_price: (
                        _confirm_approved_proposal(selected_proposal, raw_stop)
                    )
                ),
                preview=reviewed_preview,
            )

if recent_decisions:
    st.caption("Recent Decisions")
    for d in recent_decisions:
        recent_tone = {
            "APPROVED": "success",
            "EXECUTED": "primary",
            "REJECTED": "danger",
            "EXPIRED": "expired",
        }.get(str(d["status"]), "muted")

        render_recent_decision_row(
            st,
            d,
            tone=recent_tone,
        )

st.divider()

# --- AI Proposal Analytics ---
st.subheader("AI Proposal Analytics")

try:
    analytics_queue = ProposalApprovalQueue(db_path="proposal_approvals.db")
    proposal_metrics = ProposalAnalytics.compute_proposal_metrics(
        proposal_queue=analytics_queue,
        trade_state_manager=state_manager,
    )
    analytics_queue.close()
except Exception as e:
    print(f"WARNING: Failed to compute proposal analytics: {e}")
    proposal_metrics = {
        "total_proposals": 0,
        "approved_proposals": 0,
        "rejected_proposals": 0,
        "executed_proposals": 0,
        "approval_rate": 0.0,
        "execution_rate": 0.0,
        "executed_win_rate": 0.0,
        "average_profit": 0.0,
        "total_realized_profit": 0.0,
    }

# Metric cards
m_col1, m_col2, m_col3, m_col4, m_col5, m_col6 = st.columns(6)
m_col1.metric("Total", proposal_metrics["total_proposals"])
m_col2.metric("Approved", proposal_metrics["approved_proposals"])
m_col3.metric("Executed", proposal_metrics["executed_proposals"])
m_col4.metric("Win Rate", f"{proposal_metrics['executed_win_rate']:.1f}%")
m_col5.metric("Avg Profit", f"${proposal_metrics['average_profit']:.4f}")
m_col6.metric("Total Profit", f"${proposal_metrics['total_realized_profit']:.4f}")

# Approval Funnel visualization
st.caption("Approval Funnel")
f_col1, f_col2, f_col3 = st.columns(3)
f_col1.metric("Proposed", proposal_metrics["total_proposals"])
f_col2.metric(
    "Approved",
    proposal_metrics["approved_proposals"] + proposal_metrics["executed_proposals"],
    delta=f"{proposal_metrics['approval_rate']:.1f}% of decided",
)
f_col3.metric(
    "Executed",
    proposal_metrics["executed_proposals"],
    delta=f"{proposal_metrics['execution_rate']:.1f}% of approved",
)

st.divider()

# --- Strategy Attribution by Regime ---
st.subheader("Strategy Attribution by Regime")

try:
    attr_queue = ProposalApprovalQueue(db_path="proposal_approvals.db")
    attr_history = AIAnalysisHistoryManager(db_path="ai_analysis_history.db")
    attribution = StrategyAttributionAnalytics.compute_strategy_attribution(
        proposal_queue=attr_queue,
        trade_state_manager=state_manager,
        ai_analysis_history=attr_history,
    )
    attr_queue.close()
    attr_history.close()
except Exception as e:
    print(f"WARNING: Failed to compute strategy attribution: {e}")
    attribution = {}

if attribution:
    for regime in sorted(attribution.keys()):
        strategies = attribution[regime]
        total_regime_trades = sum(s["trade_count"] for s in strategies.values())

        with st.expander(f"{regime}  ({total_regime_trades} trade(s))", expanded=True):
            for strategy_name in sorted(strategies.keys()):
                kpis = strategies[strategy_name]
                win_rate = kpis["win_rate"]

                if win_rate > 60:
                    wr_color = "#00CC66"
                elif win_rate >= 40:
                    wr_color = "#FFAA00"
                else:
                    wr_color = "#FF4444"

                st.markdown(
                    f"**{strategy_name}**  "
                    f"<span style='background-color:{wr_color}; color:white; "
                    f"padding:2px 8px; border-radius:3px; font-size:11px; "
                    f"font-weight:bold;'>WIN {win_rate:.1f}%</span>",
                    unsafe_allow_html=True,
                )
                sub_cols = st.columns(4)
                sub_cols[0].metric("Trades", kpis["trade_count"])
                sub_cols[1].metric("Win Rate", f"{kpis['win_rate']:.1f}%")
                sub_cols[2].metric("Avg Profit", f"{kpis['average_profit']:.4f}")
                sub_cols[3].metric("Total Profit", f"{kpis['total_profit']:.4f}")
else:
    st.info("No attribution data yet — needs executed AI trades that have closed.")

st.divider()

# --- AI Recommendation Accuracy ---
st.subheader("AI Recommendation Accuracy")

try:
    acc_queue = ProposalApprovalQueue(db_path="proposal_approvals.db")
    accuracy_metrics = RecommendationAccuracyAnalytics.compute_accuracy_metrics(
        proposal_queue=acc_queue,
        trade_state_manager=state_manager,
    )
    acc_queue.close()
except Exception as e:
    print(f"WARNING: Failed to compute accuracy metrics: {e}")
    accuracy_metrics = {
        "executed_recommendations": 0,
        "profitable_recommendations": 0,
        "accuracy_rate": 0.0,
        "total_profit": 0.0,
        "average_profit": 0.0,
        "best_trade": 0.0,
        "worst_trade": 0.0,
    }

if accuracy_metrics["executed_recommendations"] > 0:
    acc_rate = accuracy_metrics["accuracy_rate"]
    if acc_rate > 60:
        acc_color = "#00CC66"
    elif acc_rate >= 40:
        acc_color = "#FFAA00"
    else:
        acc_color = "#FF4444"

    st.markdown(
        f"<span style='background-color:{acc_color}; color:white; padding:4px 12px; "
        f"border-radius:4px; font-size:14px; font-weight:bold;'>"
        f"ACCURACY {acc_rate:.1f}%</span>",
        unsafe_allow_html=True,
    )

    a_col1, a_col2, a_col3 = st.columns(3)
    a_col1.metric("Executed Recommendations", accuracy_metrics["executed_recommendations"])
    a_col2.metric("Profitable", accuracy_metrics["profitable_recommendations"])
    a_col3.metric("Accuracy", f"{accuracy_metrics['accuracy_rate']:.1f}%")

    b_col1, b_col2, b_col3, b_col4 = st.columns(4)
    b_col1.metric("Total Profit", f"{accuracy_metrics['total_profit']:.4f}")
    b_col2.metric("Avg Profit", f"{accuracy_metrics['average_profit']:.4f}")
    b_col3.metric("Best Trade", f"{accuracy_metrics['best_trade']:.4f}")
    b_col4.metric("Worst Trade", f"{accuracy_metrics['worst_trade']:.4f}")
else:
    st.info("No executed AI recommendations have closed yet.")

st.divider()

# --- Investor Report Export ---
st.subheader("Investor Report Export")

import io as _io
import csv as _csv

# Determine if any report data exists
has_report_data = (
    bool(daily_metrics)
    or proposal_metrics.get("total_proposals", 0) > 0
    or bool(attribution)
    or accuracy_metrics.get("executed_recommendations", 0) > 0
)

if not has_report_data:
    st.info("No investor report data available yet.")
else:
    csv_buf = _io.StringIO()
    writer = _csv.writer(csv_buf)

    # Section 1: Daily Performance
    writer.writerow(["=== Daily Performance ==="])
    writer.writerow(["Date", "Trades", "Win Rate (%)", "Pips", "Profit ($)"])
    if daily_metrics:
        for day in daily_metrics:
            writer.writerow([
                day["date"],
                day["trades"],
                day["win_rate"],
                day["pips"],
                day["profit"],
            ])
    else:
        writer.writerow(["(no data)"])
    writer.writerow([])

    # Section 2: AI Proposal Analytics
    writer.writerow(["=== AI Proposal Analytics ==="])
    writer.writerow(["Metric", "Value"])
    for k, v in proposal_metrics.items():
        writer.writerow([k, v])
    writer.writerow([])

    # Section 3: Strategy Attribution by Regime
    writer.writerow(["=== Strategy Attribution by Regime ==="])
    writer.writerow(["Regime", "Strategy", "Trades", "Win Rate (%)", "Avg Profit", "Total Profit"])
    if attribution:
        for regime in sorted(attribution.keys()):
            for strategy in sorted(attribution[regime].keys()):
                k = attribution[regime][strategy]
                writer.writerow([
                    regime,
                    strategy,
                    k["trade_count"],
                    k["win_rate"],
                    k["average_profit"],
                    k["total_profit"],
                ])
    else:
        writer.writerow(["(no data)"])
    writer.writerow([])

    # Section 4: AI Recommendation Accuracy
    writer.writerow(["=== AI Recommendation Accuracy ==="])
    writer.writerow(["Metric", "Value"])
    for k, v in accuracy_metrics.items():
        writer.writerow([k, v])

    csv_bytes = csv_buf.getvalue().encode("utf-8")

    st.caption("Export consolidated investor performance data as CSV.")
    st.download_button(
        label="Download Investor Report (CSV)",
        data=csv_bytes,
        file_name="aegisfx_investor_report.csv",
        mime="text/csv",
    )

st.divider()

# --- Investor PDF Report ---
st.subheader("Investor PDF Report")

if not has_report_data:
    st.info("No investor report data available yet.")
else:
    from datetime import datetime as _dt, timezone as _tz

    generated_at = _dt.now(_tz.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    # Summary KPIs from existing perf dict
    summary_kpis = {
        "Total Closed Trades": perf["total_trades"],
        "Win Rate": f"{perf['win_rate']:.1f}%",
        "Total Profit": f"${perf['total_profit']:,.4f}",
        "Total Pips": f"{perf['total_pips']:.4f}",
    }

    # Build HTML report (browser-printable to PDF, self-contained)
    html_parts = [
        "<!DOCTYPE html>",
        "<html><head><meta charset='utf-8'>",
        "<title>AegisFX Investor Performance Report</title>",
        "<style>",
        "body { font-family: Arial, sans-serif; margin: 40px; color: #222; }",
        "h1 { color: #0a3d62; border-bottom: 3px solid #0a3d62; padding-bottom: 8px; }",
        "h2 { color: #0a3d62; margin-top: 30px; }",
        ".meta { color: #666; font-size: 12px; margin-bottom: 24px; }",
        "table { border-collapse: collapse; width: 100%; margin-bottom: 16px; }",
        "th, td { border: 1px solid #ccc; padding: 8px 12px; text-align: left; }",
        "th { background: #f0f4f8; }",
        ".kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 20px; }",
        ".kpi-card { border: 1px solid #ccc; padding: 12px; text-align: center; }",
        ".kpi-label { font-size: 12px; color: #666; }",
        ".kpi-value { font-size: 22px; font-weight: bold; color: #0a3d62; margin-top: 4px; }",
        "@media print { body { margin: 20px; } }",
        "</style></head><body>",
        "<h1>AegisFX Investor Performance Report</h1>",
        f"<div class='meta'>Generated: {generated_at}</div>",
    ]

    # Summary KPIs
    html_parts.append("<h2>Summary</h2><div class='kpi-grid'>")
    for label, value in summary_kpis.items():
        html_parts.append(
            f"<div class='kpi-card'><div class='kpi-label'>{label}</div>"
            f"<div class='kpi-value'>{value}</div></div>"
        )
    html_parts.append("</div>")

    # Daily Performance
    html_parts.append("<h2>Daily Performance</h2>")
    if daily_metrics:
        html_parts.append("<table><tr><th>Date</th><th>Trades</th><th>Win Rate</th><th>Pips</th><th>Profit ($)</th></tr>")
        for day in daily_metrics:
            html_parts.append(
                f"<tr><td>{day['date']}</td><td>{day['trades']}</td>"
                f"<td>{day['win_rate']:.1f}%</td><td>{day['pips']:.4f}</td>"
                f"<td>{day['profit']:.2f}</td></tr>"
            )
        html_parts.append("</table>")
    else:
        html_parts.append("<p><em>No daily performance data.</em></p>")

    # AI Proposal Analytics
    html_parts.append("<h2>AI Proposal Analytics</h2>")
    html_parts.append("<table><tr><th>Metric</th><th>Value</th></tr>")
    for k, v in proposal_metrics.items():
        html_parts.append(f"<tr><td>{k}</td><td>{v}</td></tr>")
    html_parts.append("</table>")

    # Strategy Attribution by Regime
    html_parts.append("<h2>Strategy Attribution by Regime</h2>")
    if attribution:
        html_parts.append(
            "<table><tr><th>Regime</th><th>Strategy</th><th>Trades</th>"
            "<th>Win Rate</th><th>Avg Profit</th><th>Total Profit</th></tr>"
        )
        for regime in sorted(attribution.keys()):
            for strategy in sorted(attribution[regime].keys()):
                k = attribution[regime][strategy]
                html_parts.append(
                    f"<tr><td>{regime}</td><td>{strategy}</td>"
                    f"<td>{k['trade_count']}</td><td>{k['win_rate']:.1f}%</td>"
                    f"<td>{k['average_profit']:.4f}</td>"
                    f"<td>{k['total_profit']:.4f}</td></tr>"
                )
        html_parts.append("</table>")
    else:
        html_parts.append("<p><em>No attribution data.</em></p>")

    # AI Recommendation Accuracy
    html_parts.append("<h2>AI Recommendation Accuracy</h2>")
    html_parts.append("<table><tr><th>Metric</th><th>Value</th></tr>")
    for k, v in accuracy_metrics.items():
        html_parts.append(f"<tr><td>{k}</td><td>{v}</td></tr>")
    html_parts.append("</table>")

    html_parts.append("<p style='margin-top:30px; font-size:11px; color:#888;'>"
                      "To convert to PDF: open this file in a browser and use Print → Save as PDF.</p>")
    html_parts.append("</body></html>")

    html_bytes = "\n".join(html_parts).encode("utf-8")

    st.caption("PDF libraries not installed — generating HTML report (browser-printable to PDF).")
    st.download_button(
        label="Download Investor Report (HTML)",
        data=html_bytes,
        file_name="aegisfx_investor_report.html",
        mime="text/html",
    )

st.divider()

# --- AI Confidence Trend ---
st.subheader("AI Confidence Trend")

try:
    history_mgr = AIAnalysisHistoryManager(db_path="ai_analysis_history.db")
    confidence_trend = history_mgr.get_confidence_trend(limit=100)
    recent_analyses = history_mgr.get_recent_analysis(limit=5)
    history_mgr.close()
except Exception as e:
    print(f"WARNING: Failed to load AI analysis history: {e}")
    confidence_trend = []
    recent_analyses = []

if confidence_trend:
    trend_df = pd.DataFrame(confidence_trend)
    trend_df["timestamp"] = pd.to_datetime(trend_df["timestamp"])
    trend_df = trend_df.set_index("timestamp")
    st.line_chart(trend_df, use_container_width=True)

    if recent_analyses:
        st.caption("Recent Regime Changes & Summaries")
        recent_rows = []
        for r in recent_analyses:
            recent_rows.append({
                "Time": r["timestamp"][:19],
                "Regime": r["regime"],
                "Confidence": f"{r['confidence']}%",
                "Summary": r["summary"],
            })
        st.dataframe(recent_rows, width="stretch")
else:
    st.info("No AI analysis history available yet.")

st.divider()

# --- Alerts / System Status ---
with alerts_col:
    st.subheader("Alerts / System Status")

    # Operator trading control
    trading_on = is_trading_enabled()
    new_state = st.toggle("Trading Enabled", value=trading_on, key="trading_toggle")
    if new_state != trading_on:
        set_trading_enabled(new_state)
        st.rerun()

    # Compute system health indicators
    total_trades = len(all_trades)
    failed_trades = sum(1 for t in all_trades if t.get("status") == "FAILED")
    pending_count = sum(1 for t in all_trades if t.get("status") == "PENDING")

    failure_threshold = 0.5
    min_trades_for_check = 3
    circuit_breaker_active = (
        total_trades >= min_trades_for_check
        and (failed_trades / total_trades) > failure_threshold
    ) if total_trades > 0 else False

    # Last successful trade timestamp
    filled_timestamps = [
        t.get("created_at", "") for t in all_trades if t.get("status") == "FILLED"
    ]
    last_success = max(filled_timestamps)[:19] if filled_timestamps else "None"

    # Rate limit — static max (dashboard doesn't share orchestrator state)
    max_trades_per_minute = 5
    rate_remaining = max(0, max_trades_per_minute - total_trades) if total_trades < max_trades_per_minute else 0

    # Panel background color — worst active condition wins
    if circuit_breaker_active or not broker_connected or not new_state:
        panel_bg = "#FF4444"
    elif pending_count > 0:
        panel_bg = "#FFAA00"
    else:
        panel_bg = "#00CC66"

    st.markdown(
        f"""
        <div style="background-color:{panel_bg}; color:white; padding:8px 12px;
                     border-radius:4px; font-size:14px; font-weight:bold; text-align:center;">
            {"SYSTEM ALERT" if panel_bg != "#00CC66" else "ALL CLEAR"}
        </div>
        """,
        unsafe_allow_html=True,
    )

    system_statuses = [
        {
            "label": "Circuit Breaker",
            "value": "ACTIVE" if circuit_breaker_active else "INACTIVE",
            "tone": "danger" if circuit_breaker_active else "success",
        },
        {
            "label": "Broker Connection",
            "value": "CONNECTED" if broker_connected else "DISCONNECTED",
            "tone": "success" if broker_connected else "danger",
        },
        {
            "label": "Pending Trades",
            "value": str(pending_count),
            "tone": "warning" if pending_count > 0 else "success",
        },
        {
            "label": "Last Successful Trade",
            "value": str(last_success),
            "tone": (
                "expired"
                if str(last_success) == "None"
                else "muted"
            ),
        },
    ]

    render_system_status_tiles(
        st,
        system_statuses,
    )

    # Recent alerts — derived from current state
    alerts = []
    if not new_state:
        alerts.append("Trading DISABLED by operator")
    if circuit_breaker_active:
        alerts.append("Circuit breaker is ACTIVE — trading halted")
    if not broker_connected:
        alerts.append("Broker DISCONNECTED — no live data")
    if pending_count > 0:
        alerts.append(f"{pending_count} trade(s) stuck in PENDING")

    if alerts:
        st.caption("Active Alerts")
        for alert in alerts[-3:]:
            st.warning(alert)
    else:
        st.caption("No active alerts")

    # --- Recent Regime Changes ---
    st.caption("Recent Regime Changes")
    try:
        transition_tracker = RegimeTransitionTracker(db_path="regime_transitions.db")
        recent_transitions = transition_tracker.get_recent_transitions(limit=5)
        transition_tracker.close()
    except Exception as e:
        print(f"WARNING: Failed to load regime transitions: {e}")
        recent_transitions = []

    if recent_transitions:
        for t in recent_transitions:
            arrow_text = f"{t['from_regime']} → {t['to_regime']}"
            ts_short = t["timestamp"][:19]
            to_regime = t["to_regime"]

            if to_regime == "Risk-Off":
                st.error(f"{arrow_text}  |  {ts_short}")
            elif to_regime == "Volatile":
                st.warning(f"{arrow_text}  |  {ts_short}")
            else:
                st.info(f"{arrow_text}  |  {ts_short}")
    else:
        st.write("_No regime changes recorded yet._")

st.divider()

# --- Autonomy Settings (Phase 1: UI-only configuration) ---
st.subheader("Autonomy Settings")
st.caption(
    "Configure parameters for future autonomous execution. "
    "These settings are stored but NOT yet wired to the orchestrator — "
    "no trades will execute automatically regardless of this configuration."
)

try:
    autonomy_mgr = AutonomySettingsManager(settings_path="autonomy_settings.json")
    autonomy_current = autonomy_mgr.load_settings()
except Exception as e:
    st.error(f"Failed to load autonomy settings: {e}")
    autonomy_current = {
        "auto_trade_enabled": False,
        "min_confidence": 85,
        "max_trades_per_night": 10,
        "max_position_size": 1.0,
        "allowed_pairs": ["EUR/USD", "GBP/USD", "USD/JPY"],
        "allowed_risk_modes": ["NORMAL", "REDUCED"],
    }

PAIR_OPTIONS = ["EUR/USD", "GBP/USD", "USD/JPY"]
RISK_OPTIONS = ["NORMAL", "REDUCED"]

with st.form("autonomy_settings_form"):
    auto_col1, auto_col2 = st.columns(2)

    with auto_col1:
        new_auto_enabled = st.checkbox(
            "Auto trade enabled",
            value=bool(autonomy_current.get("auto_trade_enabled", False)),
            help="When ON (in a future phase), the system will execute high-confidence proposals without manual approval.",
        )

        new_min_confidence = st.slider(
            "Minimum confidence (%)",
            min_value=0,
            max_value=100,
            value=int(autonomy_current.get("min_confidence", 85)),
            step=1,
        )

        new_max_trades = st.number_input(
            "Max trades per night",
            min_value=0,
            max_value=10000,
            value=int(autonomy_current.get("max_trades_per_night", 10)),
            step=1,
        )

    with auto_col2:
        new_max_position = st.number_input(
            "Max position size (units)",
            min_value=0.0001,
            value=float(autonomy_current.get("max_position_size", 1.0)),
            step=0.1,
            format="%.4f",
        )

        existing_pairs = [p for p in autonomy_current.get("allowed_pairs", []) if p in PAIR_OPTIONS]
        new_allowed_pairs = st.multiselect(
            "Allowed pairs",
            options=PAIR_OPTIONS,
            default=existing_pairs,
        )

        existing_risk = [r for r in autonomy_current.get("allowed_risk_modes", []) if r in RISK_OPTIONS]
        new_allowed_risk = st.multiselect(
            "Allowed risk modes",
            options=RISK_OPTIONS,
            default=existing_risk,
        )

    btn_col1, btn_col2, _ = st.columns([1, 1, 3])
    save_clicked = btn_col1.form_submit_button("Save Settings", type="primary")
    reset_clicked = btn_col2.form_submit_button("Reset Defaults")

if save_clicked:
    candidate = {
        "auto_trade_enabled": bool(new_auto_enabled),
        "min_confidence": int(new_min_confidence),
        "max_trades_per_night": int(new_max_trades),
        "max_position_size": float(new_max_position),
        "allowed_pairs": list(new_allowed_pairs),
        "allowed_risk_modes": list(new_allowed_risk),
    }
    try:
        autonomy_mgr.save_settings(candidate)
        st.success("Settings saved.")
    except ValueError as e:
        st.error(f"Validation failed: {e}")
    except Exception as e:
        st.error(f"Failed to save settings: {e}")

if reset_clicked:
    try:
        autonomy_mgr.reset_defaults()
        st.success("Settings reset to defaults.")
        st.rerun()
    except Exception as e:
        st.error(f"Failed to reset settings: {e}")

st.divider()

# --- Autonomous USD/CAD MVP ---
st.subheader("Autonomous USD/CAD MVP")
st.caption(
    "OANDA Practice · USD/CAD only · one cycle per click. "
    "Nothing runs on page refresh."
)

autonomous_local_filled = [
    trade for trade in all_trades
    if trade.get("status") == "FILLED"
]

auto_col1, auto_col2 = st.columns(2)
auto_col1.metric("Broker open positions", len(positions))
auto_col2.metric("Local FILLED trades", len(autonomous_local_filled))

# run_cycle is reached only from inside this branch. The page reruns
# every 2 seconds; st.button is True only on the rerun that follows a
# click, so a refresh can never start a cycle.
if st.button("Run One Autonomous Cycle"):
    dependencies = build_dependencies(
        api_key=OANDA_API_KEY,
        account_id=OANDA_ACCOUNT_ID,
    )
    readiness = check_readiness(dependencies)

    if readiness.get("ready") is not True:
        st.error("DEMO_BLOCKED_READINESS")
        st.write(readiness.get("failures"))
    else:
        st.session_state.pop("autonomous_usdcad_last_result", None)
        try:
            st.session_state["autonomous_usdcad_last_result"] = run_cycle(
                broker=dependencies["broker"],
                state_manager=dependencies["state_manager"],
                signal_provider=dependencies["signal_provider"],
                proposal_queue=dependencies["proposal_queue"],
                executor=dependencies["executor"],
            )
        except Exception as e:
            keep_notice(
                st,
                f"The cycle broke off: {str(e)}. Look at the open trades at"
                " OANDA before doing anything else.",
            )
            st.rerun()

autonomous_result = st.session_state.get("autonomous_usdcad_last_result")
if autonomous_result:
    st.write("**Last cycle result**")

    autonomous_signal = autonomous_result.get("signal") or {}
    autonomous_answer = autonomous_result.get("execution_result") or {}
    autonomous_execution = autonomous_answer.get("execution_result") or {}

    st.write(f"Outcome: {autonomous_result.get('outcome')}")
    if autonomous_answer.get("success") is False:
        st.error(f"Order: {autonomous_answer.get('message')}")
    st.write(f"Signal bias: {autonomous_signal.get('trade_bias')}")
    st.write(f"Confidence: {autonomous_signal.get('confidence')}")
    st.write(f"Proposal ID: {autonomous_result.get('proposal_id')}")
    st.write(f"Stop loss price: {autonomous_result.get('stop_loss_price')}")
    st.write(f"Fill price: {autonomous_execution.get('fill_price')}")
    st.write(
        f"Broker trade ID: {autonomous_execution.get('broker_trade_id')}"
    )

# --- Cleanup and auto-refresh ---
state_manager.close()
time.sleep(2)
st.rerun()
