---
name: recon-break
description: Trace a reconciliation break or NAV divergence to its source (Alpaca or venue cash, positions, fills, fees and flows against the desk's ledger and sleeve NAVs) and state its cause in one sentence with an owner and a clear date; diagnose only, never adjust. Use for an unexplained residual in lab/accounting/reconcile.py output (#372), a nav-divergence alert, or a restore-fence reconcile that names unknown orders. Not for fixing the ledger (backend-engineer with risk-officer approval) or a service outage (incident-triage).
---
Reads: the broker's account, positions, fills and fees; the ledger and sleeve NAVs through `lab/accounting/reconcile.py`; `docs/operations/reconciliation.md`.
Writes: one sentence per break, with its owner and clear date; an issue with a failing test for a code fix; never a ledger edit, an adjustment or an order.

Adapted from the `gl-recon`, `break-trace` and `nav-tieout` skills in Anthropic's financial-services plugins
(github.com/anthropics/financial-services, Apache-2.0). The broker is the source of truth; the desk's books are the
thing under test (`docs/operations/reconciliation.md`). A residual is shown, never smoothed.

1. **Recompute, do not trust.** From the broker's own reads (account, positions, activities/fills, fees) rebuild
   the period: opening equity + flows + realized + unrealized - fees = closing equity. Compare line by line with the
   ledger and the sleeve NAVs. Tolerance: one cent per line, 1 bp of equity in total.
2. **Classify each break.** timing (trade vs settle date, a fill after the snapshot), fee (reported vs estimated vs
   omitted), price (mark source or time), quantity (partial fill, split, sign), mapping (symbol, venue, sleeve
   attribution), missing or duplicate record, model-vs-fill (a sleeve's model NAV against its fill NAV).
3. **Trace to source.** For each break pull both sides' originating rows (order id, client order id, fill id, time,
   price, fee) and diff the attributes; the one that differs is the cause.
4. **State it.** One sentence per break: "<side> <did what> because <reason>", plus owner (broker, ledger code,
   attribution, data feed), expected clear date or none, and action: monitor, fix code (open an issue with a failing
   test) or raise to the owner. Unexplained stays "unexplained" with the amount.
5. **Never post.** No ledger edit, no adjustment, no order. Code fixes go through a PR; anything on a money path
   (`ops/review_gates.py` MONEY_PATHS) needs the risk officer.

Guardrails: `docs/reference/agent-guardrails.md`. Differs: the recompute is code (`lab/accounting/reconcile.py`): run it and
read its output before any reasoning; synthetic fixtures before live reads; budget ~30k context tokens.
