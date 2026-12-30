# Autonomous USD/CAD Practice Campaign

## Goal

Measure whether the AI assisted USD/CAD strategy has an edge, by letting it trade unattended on an OANDA practice account until a fixed number of trades has closed.

## Scope

- This is the only directive that permits unattended trading. It covers `autonomy_usdcad_forward_test.py`, the one cycle script `autonomy_usdcad_demo.py`, and the dashboard's "Run One Autonomous Cycle" button.
- Practice account only. Live money trading is prohibited. The endpoint is hardcoded in `autonomy_usdcad_wiring.py` and any other endpoint is refused.
- Trades reviewed by an operator follow `oanda_practice_trade.md` instead.
- `autonomy_nightly_runner.py` is not covered. It cannot place trades today, because it passes no sizing inputs and the execution bridge refuses every proposal. Its path also lacks the weekend and maximum drawdown rules below, so add both before repairing it.

## Inputs

- Practice credentials in `.env`: `OANDA_DEMO_API_KEY`, `OANDA_ACCOUNT_ID`, `OPENAI_API_KEY`, `ALPHA_VANTAGE_API_KEY`.
- Trading enabled through the operator toggle.
- A campaign state file, set by `CAMPAIGN_STATE_PATH`.

## Trading rules

| Rule | Value | Where |
|------|-------|-------|
| Open positions | One at a time | `autonomy_usdcad_cycle.py` |
| Minimum confidence | 70 | `autonomy_usdcad_cycle.py` |
| Stop and target | 20 pips each, from the best tradeable quote | `autonomy_usdcad_cycle.py`, `brokers/oanda_broker.py` |
| Trending market | Buy if the trend is up, sell if down, no trade if flat | `ai/strategy_recommendation_service.py` |
| Ranging market | Sell near the top of the range, buy near the bottom | `ai/strategy_recommendation_service.py` |

## Safety rules

| Rule | Value | Where |
|------|-------|-------|
| Risk per trade | 0.50% of NAV, 0.25% from 4% drawdown | `execution/risk_budget.py` |
| Daily loss stop | 2.00% of NAV at the start of the UTC day | `execution/trade_orchestrator.py` |
| Maximum drawdown halt | 10% below the highest recorded NAV (approved December 30, 2026) | `execution/risk_budget.py` |
| No new entries | Friday 16:00 UTC to Sunday 23:00 UTC | `execution/trading_session.py` |
| Close before the weekend | Friday from 20:00 UTC | `execution/trading_session.py` |

The drawdown halt blocks new trades, including those an operator reviews, and ends the runner with `CAMPAIGN_HALTED`. It does not close an open position, which keeps the stop held at the broker. Restarting does not clear the halt. Find the cause before changing the limit, and never delete `drawdown_high_water.db` to get past it.

The weekend close only touches a position this campaign opened. It depends on the runner being up on Friday evening. If the runner is down, close the position in the OANDA practice portal.

## Procedure

1. Get approval for the campaign and its rules.
2. For a new campaign, give `CAMPAIGN_ID` in `autonomy_usdcad_campaign.py` and `CAMPAIGN_STATE_PATH` in `autonomy_usdcad_forward_test.py` new values. Never delete or overwrite a finished state file, because it is the only record of that campaign.
3. Confirm OANDA and the local ledger both show no open trades.
4. Run the tests: `python -m pytest tests -q`.
5. Start the runner: `python autonomy_usdcad_forward_test.py`.
6. Check it at least daily, and on Friday after 20:00 UTC confirm that no position is open.
7. Do not change trading rules partway through a campaign.

## Outputs

- One row per closed trade in the state file, with prices, profit or loss, and the decision context: market regime, trend, volatility, range position, strategy, reason, quote, spread, and exit reason.
- A status line every minute.

## Edge cases

- A failed poll is logged and skipped. The next poll is the only retry.
- `WEEKEND_FLATTEN_FAILED` means the position is still open. The runner tries again each minute until the end of Friday UTC. Close it by hand if it persists.
- If broker and local state disagree, no trade is placed.
- Market holidays are not detected. The weekend rules follow the calendar week only, so a position can be held through a holiday closure.

## Verification

- `tests/test_autonomy_safety_rules.py`: weekend rules, drawdown halt, saved context.
- `tests/test_dashboard_execution_runtime_inputs.py`: drawdown halt boundary.
- `tests/test_strategy_recommendation_trend.py`: trend direction.
- `tests/test_oanda_quote_provider.py`: tradeable quote.

## Learnings from campaign USDCAD_MVP_50_01

August 9 to September 3, 2026. 50 trades, 15 wins, 35 losses, net loss 5,164.48 CAD.

- The context for each trade was not saved, so the losses cannot be traced to a rule.
- A trending market always produced a buy, whatever the direction of the trend.
- Stops and targets came from OANDA's closeout quote, so they sat about 17 and 23 pips from the fill instead of 20 and 20.
- Trade 25 was held over a weekend and closed 35 pips past its stop, about three times the planned loss.
- The account ended about 6% below its high, and no rule existed to halt it.
- The campaign ran while the only runbook prohibited unattended trading. This directive closes that gap.
