# Controlled OANDA Practice Trade Runbook

## Scope

This runbook permits one operator-reviewed trade in an OANDA practice/demo account only. The operator must remain present throughout the procedure. Unattended trading is prohibited under this runbook; the only exception is the practice campaign defined in `autonomous_usdcad_campaign.md`. Live-money trading is prohibited. Stop immediately if any required evidence is missing, invalid, or uncertain.

## Preconditions

- Work from a clean, synchronized main branch.
- Configure practice-account credentials through the repository's existing approved mechanism.
- Never paste credentials into chat, source, logs, screenshots, or this runbook.
- Confirm the persistent trade-state, drawdown, approval, and start-of-day NAV database paths are writable.
- Confirm no unresolved pending trade exists.

## How the dashboard chooses proposals

- In a Trending market each pair follows its own trend: up gives LONG, down gives SHORT, flat gives no proposal.
- In a Ranging market each pair uses its own place in the range: near the bottom gives LONG, near the top gives SHORT, the middle gives no proposal.
- One pair never lends its direction to another. When pairs disagree, the overall Trade Bias shows NEUTRAL, and each pair can still have its own proposal. Read the direction beside the pair, not the overall bias.
- Risk On and Risk Off carry no evidence for each pair, so they apply one direction to every pair.

This is verified by `tests/test_trade_proposal_per_pair.py`.

## Pre-submit baseline

Confirm all of the following before any review or submission, without recording secrets, account IDs, tokens, or balances:

- The configured broker URL is the OANDA practice URL.
- The OANDA portal visibly shows a DEMO/practice account.
- OANDA shows zero open trades and zero open orders.
- The AegisFX dashboard shows zero current positions and zero exposure.
- Exactly one approved proposal is selected for the supervised attempt.
- No other proposal is approved, reviewed, confirmed, or submitted during the attempt.

## First-trade constraints

- Use exactly one approved proposal and one operator-entered absolute protective stop.
- Submit no more than one order.
- Use positive integer units calculated by the system, never the proposal's suggested size.
- Apply the normal risk budget of 0.50% of NAV, reduced to 0.25% when drawdown is at least 4%.
- Enforce maximum portfolio risk of 1.50% and maximum same-currency risk of 1.00%.
- Enforce the daily-loss stop at 2.00%; exactly 2.00% blocks new exposure.
- Block new trades when NAV is 10% or more below its highest recorded value.
- Reject rather than bypass any failed gate.

## Procedure

1. Confirm the pre-submit baseline above.
2. From the repository root, launch the reviewed dashboard with:

       python -m streamlit run dashboard/app.py

3. Enter an explicit absolute protective-stop price for the selected approved proposal. The stop:
   - must be finite and greater than zero;
   - must not be blank;
   - is never invented, inferred, defaulted, or substituted by the system;
   - should be directionally valid: below the entry for a LONG proposal and above the entry for a SHORT proposal.
4. Click `Review Trade`. This action must not submit an order. Inspect every displayed evidence value:
   - proposal identity, pair, and direction;
   - risk fraction;
   - protective stop and the raw protective-stop input;
   - drawdown state;
   - entry price;
   - integer units;
   - monetary risk amount;
   - quote timestamp.

   The advisory proposal size and the final calculated integer units are different concepts; only the calculated integer units are submitted.
5. Understand what must stay fixed and what may move before confirming. Confirmation obtains fresh evidence, so the two groups behave differently.

   These operator-controlled decision fields must remain exact:
   - proposal identity;
   - pair;
   - direction;
   - risk fraction;
   - protective stop and raw stop input;
   - drawdown state.

   These market-derived fields may change, because confirmation re-resolves them:
   - entry price;
   - units;
   - risk amount;
   - quote timestamp.
6. Click `Confirm Practice Order` exactly once. It is a separate, explicit human action and is never combined with `Review Trade`. Stop immediately after clicking and wait for one clear success or failure result. Do not:
   - double-click;
   - confirm another proposal;
   - retry after an ambiguous result;
   - place a parallel manual order;
   - use any obsolete Execute Trade procedure.

   Confirmation fails closed and requires `Review Trade` again when:
   - any operator-controlled decision field changed;
   - the stored review is older than 120 seconds;
   - entry-price drift exceeds 2 pips;
   - the fresh quote, approval, drawdown, risk, or execution checks fail.

   The freshly recalculated units and risk amount are the confirmation-time values. The earlier reviewed values are indicative only and are not guaranteed broker-fill values.

   A result other than a filled order stays in view until you press `I have checked this`. Its first words say what is certain:
   - `Execution failed` means that the order was not carried out. A check of this project refused it, OANDA refused it, or it never reached OANDA. Read the reason, correct the cause, and perform a new review. Never bypass, weaken, or repeatedly click through this check.
   - `Execution unknown` means that the order may have been filled. So does any text with `Execution error` or `Orchestrator error`. Follow the next section.

## When OANDA does not answer

OANDA can fill an order while its answer gets lost on the way. The system never sends an order twice. If the same proposal is confirmed again, it only shows the stored result. It cannot find out what became of the order, so a person has to look:

1. Do not approve, confirm, or close anything else.
2. Open the OANDA DEMO portal. Look in the open trades and in the activity list for this pair, direction, and number of units at that minute.
3. If the trade is there, it carries the protective stop that was sent with the order. AegisFX does not list this trade under Current Positions, does not count its risk, and will not close it. Close it in the portal and confirm zero broker exposure as described under Closure.
4. If it is still not there after one minute, the order was not filled.
5. Press `I have checked this`. Another attempt needs a new proposal with its own approval.

`Close unknown` after a close button means that the trade may already be closed. Look in the portal in the same way. If the trade is still open, close it there. If it is closed, the position that remains on the dashboard is a reconciliation issue, as described under Closure.

This is verified by `tests/test_oanda_silent_connection.py` and `tests/test_dashboard_broker_notices.py`.

## Verification evidence

On success, record without secrets:

- proposal ID;
- dashboard execution result;
- broker order ID and broker trade ID;
- pair, direction, and units;
- protective stop;
- number of open OANDA positions;
- UTC timestamp.

### Broker identifiers

A filled OANDA order returns two distinct identifiers. Both are recorded
on the local trade row and neither substitutes for the other.

- `broker_order_id` = `orderFillTransaction.id` — the opening fill
  transaction ID. Use it to look up that transaction.
- `broker_trade_id` = `orderFillTransaction.tradeOpened.tradeID` — the
  actual opened OANDA Trade ID. Use it to identify the trade itself.

The identifiers must never be assumed equal. They are independent values,
and treating one as the other can retrieve the wrong broker record.

`broker_order_id` must not be renamed or repurposed. Existing consumers
depend on it meaning the fill transaction ID.

Newly filled trades persist `broker_trade_id` automatically: the broker
result is forwarded unchanged through the reviewed execution path and
merged into the JSON trade row, so no additional persistence step is
required.

Historical trade rows recorded before this field existed may not contain
`broker_trade_id`. Consumers must therefore read it with `.get()` and
tolerate its absence.

A missing or empty `broker_trade_id` must cause reconciliation to fail
closed. It must never be guessed, derived, or substituted from
`broker_order_id`.

This behavior is verified by
`tests/test_oanda_order_submission.py::test_place_order_returns_opened_trade_id_distinct_from_fill_transaction`,
which supplies deliberately different values (`id` `"900"` and
`tradeOpened.tradeID` `"777"`) and requires both to be returned distinctly.

Verify in the OANDA DEMO portal that exactly one expected practice position exists. On any mismatch, duplicate, unclear result, or missing broker ID, stop without another submission.

## Closure

After verification, close the single practice position through the OANDA DEMO portal. Then confirm:

- OANDA shows zero open trades;
- OANDA shows zero open orders;
- the dashboard has been refreshed;
- any remaining local position is treated as a reconciliation issue and is not closed by submitting another broker action;
- final evidence of zero broker exposure is recorded.

## Stop conditions

No order may proceed or be retried when:

- Account mode or account identity is uncertain.
- The protective stop is missing, invalid, or on the wrong side of the entry.
- Quote, account snapshot, persistence, risk, or daily-loss evidence fails.
- Units are non-positive or non-integer.
- An unresolved pending trade exists.
- The broker response is missing, ambiguous, rejected, or timed out.
- The operator cannot explain the proposed risk.

## Failure rule

One attempt, one order maximum, and stop on any unexpected result.
