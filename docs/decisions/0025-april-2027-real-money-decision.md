# 0025: April 2027 decides whether the desk keeps a money goal; crypto sleeves paused
Date: 2026-10-24 · Status: Accepted; amended 2026-11-24 by ADR 0041 choice 2 (a failed behaviour check turns a go
into a wait) and read by ADR 0042 E
## Context
After a month of paper trading the strategy account was down 1.2% (2026-10-24: $98,832; realized −$1,142 on 559
trades, $137 fees). The two crypto sleeves on Alpaca made almost all of the loss (about −$1,560 realized at ~25 bp a
side); the ETF sleeves were flat; no strategy has a forward record that beats cash yet. The only real-money candidates
in `docs/LIVE_ROADMAP.md` are ETF trend (PASS, live since 2026-09-25) and funding carry (PASS, not traded, thin since
2024). A goal with no date keeps spending effort whether or not an edge shows up. The owner approved the readiness plan on
2026-10-24 ("along all 3 options you made"): research focus, cut what is losing, and a dated decision with a rule set
in advance.
## Decision
1. **Review in April 2027** (after etf-sma-trend's 126th live session, about 2027-03-29). The desk keeps the goal of
   trading real money only if both hold:
   - etf-sma-trend's fill NAV (`lab/fill_nav.py`, net of fees) is positive over those 126 sessions, and
   - the books reconcile clean four weeks in a row (`/api/system` `reconciliation_record.clean_weeks_in_a_row` ≥ 4,
     `docs/RECONCILIATION.md`).
   If either fails, the money goal is dropped: the desk stays a paper research system and no real-money work is
   scheduled. A strategy that passes the gate later reopens the question with a new ADR; it does not reopen it by itself.
   If both hold, real money still needs every precondition in `docs/LIVE_ROADMAP.md` section 4.
2. **Open-sourcing the repository is deferred to the same review.** If the money goal is dropped, publishing is the
   first option considered.
3. **The crypto sleeves are paused now** (`lab/live.py` `SLEEVE_PAUSES`: crypto-trend, crypto-trend-basket). A paused
   sleeve plans no target, so its coins are sold at the next crypto session, and it stays out until a PR removes the
   pause. Pausing stops the loss at the next session; finishing the move to a demo venue (#1404, `CRYPTO_VENUE`) needs
   venue keys and a switch-over first. They may resume on a demo venue with its own fees, by a risk-reviewed PR.
## Expected outcome
The effort goes to research rather than features, the measured source of the loss stops at once, and in April 2027
the money question gets a yes or no from numbers fixed today. Most likely: ETF trend's sign over 126 sessions is close
to a coin flip (holdout Sharpe 0.97), so the honest prior is about even.
## Review date
2027-04-15.
## Outcome
Point 3, 2026-11-14 (owner, `LEDGER.md`; #2726): the crypto sleeves resume on Bybit demo spot. Their pauses hold only
on Alpaca (`live.SLEEVE_PAUSES` `venue: 'alpaca'`, read through `live.sleeve_pause`), so a move back to Alpaca
(`CRYPTO_VENUE=alpaca`) pauses them again. Points 1 and 2: at the review.
