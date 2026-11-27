# 0037: Defined-risk options on the Alpaca paper account
Date: 2026-11-13 · Status: Parked (2026-11-22, owner, `LEDGER.md` simplification 6 line: no options orders, step A3
#2613 dropped, review 2027-01-15); was Accepted (owner, 2026-11-13: "start a small labelled options sleeve now", answer A below) · Amends AGENTS.md "Execution safety" ("Alpaca trades stocks and ETFs only")

## Context
- The owner (2026-11-13): "I want to start making more quant trading models ... deltas, options, research greeks and
  trade based on them", and then "involve quant trading in our app ... and trade based on it" (#2454).
- Today no options order is allowed: AGENTS.md limits Alpaca to stocks and ETFs. Every options experiment so far
  (`lab/results/leaderboard.json`, audit in #2454) used index proxies, never our own fills.
- The Alpaca paper account the desk's MCP reads has options trading level 3 (long options, spreads, cash-secured
  puts, covered calls) as of 2026-11-13. Options on paper cost nothing; fills are Alpaca's simulation.
- The quant library (`lab/quant/`, #2459, #2463) prices options and computes Greeks, proved by tests
  (`docs/reference/quant-options.md`). The Vol desk plan (`.claude/plans/2026-11-13-quant-vol-desk.md`) records
  SPY/QQQ/IWM chains every session from now and scores pre-registered options rules on the recorded bid/ask in shadow.
- No free history of option quotes exists (#2454), so an options strategy cannot be backtested the way the gate
  expects; its evidence has to come forward, on the recording and on paper fills.

## Decision
1. **What may trade.** Defined-risk structures on US equity and ETF options only: long calls and puts, vertical
   spreads, iron condors and butterflies (every short leg covered by a long leg of the same expiry), cash-secured
   puts and covered calls. Never a naked short call, a short straddle or strangle without wings, or a ratio spread.
   The order path refuses any other structure before it reaches the venue.
2. **Where.** The Alpaca **paper** account only, in its own options sleeve with its own cap in `live.ALLOCATION_CAPS`
   and a latched kill in `live.SLEEVE_KILLS` that only the owner clears. `LAB_LIVE_EXECUTE` is unchanged and stays the
   owner's.
3. **Limits, checked before every order, in code** (`lab/trading/options.py`, a later risk-reviewed PR):
   - **Max loss per position** at most 1% of the sleeve's equity, computed at the structure's worst case (premium
     paid for a debit, width less credit for a credit spread, strike less premium for a cash-secured put).
   - **Sleeve Greeks** from `lab/quant/bsm.py` on the latest quote: net delta within ±20% of the sleeve's equity in
     underlying dollars; net vega at most 0.5% of sleeve equity per vol point; net gamma at most 1% of sleeve equity
     for a 1% move. An order that would breach a limit is refused, not trimmed.
   - **The order ceiling**: every options order passes `_ceiling_check` last, on the larger of notional
     (contracts × 100 × underlying price) and max loss; over `MAX_ORDER_NOTIONAL_USD` it is withheld.
   - **Quotes**: a two-sided quote no older than `STALE_QUOTE` and a bid/ask spread at most 10% of the mid; limit
     orders at the mid, improved toward the far side at most twice, never market orders. Multi-leg structures go as
     one multi-leg order or not at all.
   - **The daily loss rule** applies: a session starting down ≥ `DAILY_LOSS_LIMIT_PCT` sends closing orders only.
4. **Expiry and assignment.** Every short leg is closed or rolled by 2 sessions before its expiry, and a short call
   in the money is closed before an ex-dividend date; nothing is held into expiry. An assignment or exercise that
   happens anyway is booked from the account activity, reconciled (#372) and the stock flattened the next session.
5. **Which strategies.** A strategy reaches the sleeve only through a pre-registered experiment
   (`lab/experiments/`), with costs at the recorded bid/ask plus Alpaca's option fees. Its evidence is forward: the
   shadow book on the recorded chains first, then paper fills. Labelled unproven until its forward record meets the
   gate. **The owner chose A** (2026-11-13):
   - **A, chosen: start small now.** A strategy pre-registered and running in the shadow book may trade the
     sleeve at a 2% cap of the strategy account from day one, labelled "exploration, not evidence" as the explore
     tier is (ADR 0007), so the desk learns how real paper fills differ from the recording. Its cap rises only by a
     risk-reviewed PR after ≥126 sessions with a positive forward Sharpe, the kill never hit and fills within the
     recorded spread.
   - **B, not chosen: shadow first.** No options order until a strategy's shadow record on the recording passes its
     pre-registered bar over ≥126 sessions (about six months from the recorder's start).
6. **Review.** The order path (`lab/trading/options.py`, scheduler wiring, reconciliation of options positions) is
   a money path: one independent risk-officer verdict before it merges, and `ops/review_gates.py` MONEY_PATHS covers it.

## Expected outcome (how we will know)
- Options positions appear in the Alpaca paper account only inside the limits above; no order is ever refused by
  Alpaca for a reason the desk's own checks should have caught.
- The shadow book's recorded P&L and the paper fills of the same rules differ by less than the recorded half-spread
  per leg on average; a larger gap is written up as a finding.
- At the review: each options strategy's forward record (sessions, Sharpe, worst drawdown, kill hits) on one page.

## Review date
2027-01-15 while parked (restart or retire, `LEDGER.md` 2026-11-22). Was: 2027-05-13 (about
 126 sessions after the sleeve's first order, or six months from now if none was sent).

## Outcome (filled at review)
