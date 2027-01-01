# The Council Engine on the Practice Account

**Status: DRAFT, not in force.** This file permits nothing while it is in `docs/`. After approval it moves to `directives/council_engine.md`, and this paragraph is removed.

Design version: 2.0

## Goal

Find out with live practice trades whether the council engine has an edge, inside the risk limits this project has already approved.

## Scope

- Permits unattended trading by `council.py practice` and by nothing else.
- Practice account only. Live money trading is prohibited. The server address is a constant in `brokers/oanda_market_data.py`, not a setting.
- Permits stock index, commodity and currency contracts, but only the 31 markets listed in `config/council.json`.
- Valid for design version 2.0 only. A new design version needs a new approval.
- `council.py watch` trades on paper, places no orders and needs no approval.
- The two apprentices stay on paper, also while the council trades the practice account. They have no way to an order. Giving one of them money needs an approval of its own.
- Do not run it together with the USD/CAD runner of `autonomous_usdcad_campaign.md`. Both would trade the same account.

`docs/council_engine.md` explains how the engine works and what is known about its results.

## Inputs

- Practice credentials in `.env`: `OANDA_DEMO_API_KEY`, `OANDA_ACCOUNT_ID`.
- Trading enabled through the operator toggle.
- The council's journal, `council_journal.db`, with at least five full days in watch mode.
- The operator's own approval, recorded by `python council.py approve`.
- The yield of the ten year US bond from FRED, a public database. Only the second apprentice uses it, and nothing else waits for it.

## How it fits the system architecture

| Agent in `system_architecture.md` | Where the council does this |
|-----------------------------------|------------------------------|
| 1. Market Assessment | `execution/council/history.py`, `day_table.py` |
| 2. Regime Detection | The normal range in `day_table.py`, short days in `calendar.py` |
| 3. Strategy Evaluation | `seats.py`, `voting.py`, `inventor.py` |
| 4. Model Evaluation | `evidence.py`, and the verdicts on the apprentices in `critic.py` |
| 5. Risk & Capital Control | `allocation.py`, then `execution/trade_orchestrator.py`, which has the last word |
| 6. Execution Monitoring | The checks before every entry in `services/worker/council_worker.py`, the brake in `critic.py` |
| 7. Explainability | `journal.py` and the evening review |
| 8. Self Adjustment | Votes, inventions and trust, all inside the limits below |

No order reaches the broker except through the trade orchestrator.

## Trading rules

| Rule | Value | Where |
|------|-------|-------|
| When it decides | Every half hour while a market is open | `services/worker/council_worker.py` |
| Entry | Half of all votes, after subtracting the other side | `config/council.json` |
| Exit | Less than a quarter of the votes left, the stop, or the end of the session | `config/council.json` |
| Trades per market and day | At most three | `config/council.json` |
| Stop | 0.75 of a normal day's move, held at the broker from the entry on | `config/council.json` |
| Overnight | Nothing is held after its session | `services/worker/council_worker.py` |
| Short days | No trades | `execution/council/calendar.py` |

## Safety rules

The limits are the ones already approved for this project. The council cannot change them.

| Rule | Value | Where |
|------|-------|-------|
| Risk per trade | At most 0.35% of NAV at full trust. The approved ceiling stays 0.50%, and 0.25% from 4% drawdown. | `config/council.json`, `execution/risk_budget.py` |
| All open trades together | 1.50% of NAV at the stops | `execution/portfolio_risk_evaluator.py` |
| Same currency | 1.00% of NAV at the stops | `execution/portfolio_risk_evaluator.py` |
| Daily loss stop | 2.00% of NAV at the start of the UTC day | `execution/trade_orchestrator.py` |
| Maximum drawdown halt | 10% below the highest recorded NAV | `execution/risk_budget.py` |
| No new entries | Friday 16:00 UTC to Sunday 23:00 UTC | `execution/trading_session.py` |
| Close before the weekend | Friday from 20:00 UTC | `execution/trading_session.py` |
| Brake | Half size or no new trades when real trades fall behind the replay | `execution/council/critic.py` |
| Strangers | No new trades while the broker shows a trade the council did not open | `services/worker/council_books.py` |

The drawdown halt blocks new trades. Restarting does not clear it. Find the cause before changing anything, and never delete `drawdown_high_water.db` to get past it.

## Procedure

1. Get approval for this directive, for design version 2.0 and for the markets it trades.
2. Confirm that OANDA and the journal both show no open trades, and that the USD/CAD runner is stopped.
3. Run the tests: `python -m pytest tests -q`.
4. Run `python council.py approve` and type the sentence it asks for.
5. Start it: `python council.py practice`. It names everything that is still missing and refuses to start until nothing is.
6. Keep the computer on and awake while a market is open.
7. Read the evening review every day. On Friday after 20:00 UTC confirm that no trade is open.
8. Do not change the design while it trades.

## Outputs

- `council_journal.db`: every decision with its reason, every trade, every plan and every review. Never delete it, because it is the only record.
- The app, `python council.py app`. It shows a council in practice mode too, but it never starts one.
- One line on the screen for every trade and every problem.

## Edge cases

- **The program stops while a trade is open.** The stop stays at the broker, but nothing else closes the trade. Start the council again soon, or close the trade in the OANDA practice portal.
- **An order gets no answer, or the program stops in the second it is sent.** Every order is written down before it is sent. If it does not end up in the journal as a trade, the council looks for it at the broker as soon as it can, and closes it.
- **The evening work fails.** Learning, review and plan are done again until all of them are complete. Until then nothing new is opened.
- **A close is refused or gets no answer.** It tries again at every look and writes one note. If the trade turns out to be closed already, it is written down with the broker's numbers. Close the trade by hand if this lasts.
- **Broker and journal disagree.** No new trade is opened until they agree.
- **Prices are missing or old.** It does not trade on them.
- **A market closes without notice.** The calendar knows regular holidays only. A trade is then closed when prices return.

## Verification

- `tests/council/test_no_future.py`: nothing uses a later day, and live decisions equal the replay.
- `tests/council/test_worker.py`: a restart, refused orders, lost answers, strangers, the operator switch and the orchestrator's last word.
- `tests/council/test_beliefs_and_risk.py`: every plan stays inside the approved limits.
- `tests/council/test_design.py`: a changed number needs a new design version.
- `tests/council/test_front_door.py`: practice mode refuses to start while anything is missing.
- `tests/test_contract_orders.py`: contract sizes, and unchanged orders for currency pairs.
- `tests/council/test_rehearsal.py`: on request, the real worker relives past days on real prices.

## When to stop

- The brake stops new trades, or the drawdown halt is reached.
- The evening review says that two weak years are hardly bad luck. Then a person decides whether the design goes on. **The review said this on December 31, 2026, so this decision is due before this directive can be approved.**
- After one year of practice trades the result is not better than zero. Then the design has not shown an edge and is retired.

## Learnings

- Design 1.0 failed its test on unseen years, because it sized trades by the kind of day. Design 2.0 does not.
- The years 2024 to 2026 have been looked at and cannot test a new design again.
- In the replay the last two years lost 2.2% a year. If nothing had changed, two years no better than these would come up about 2 times in 100. Small differences in the measured costs move this answer between 1 and 4 times. The edge is probably fading.
- The council lets go of a dying edge slowly, over about three to five years. The review asks every evening whether the edge is still alive, so that a person can decide earlier.

## Changes in other files when this is approved

| File | Change |
|------|--------|
| `directives/autonomous_usdcad_campaign.md` | It says that it is the only directive that permits unattended trading. Name this directive as the second one. |
| `directives/oanda_practice_trade.md` | It names the campaign as the only exception to supervised trading. Add this directive. Its rule of whole units stays true for currency pairs, while contracts use the broker's own size steps. |
| `docs/aegisfx_architecture_summary.md` | Add the council to "What The System Does". |
