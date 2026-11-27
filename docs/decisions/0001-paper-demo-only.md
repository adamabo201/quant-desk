# 0001: Paper and demo only; no live money by default
Date: 2026-09-25 · Status: Accepted
## Context
The desk was a few days old with no strategy past the gate. Live money would have added regulatory, credential and
loss risk with nothing to measure against.
## Decision
Every venue runs paper, demo or testnet. Production Kalshi credentials are market-data only. The terminal is
read-only; the one exception is the owner-only approve path for AI ideas (behind a flag, after risk review).
Real money needs a strategy that cleared the gate, a measured demo-to-production gap and an explicit owner decision.
## Expected outcome
Zero live orders; every P&L figure labelled paper, demo or simulated; no production-money key in the repo or on
the Mac.
## Review date
At the first gate-cleared strategy with 126 live days (see 0005).
## Outcome
Held strictly. Zero live orders have been placed. `LAB_LIVE_EXECUTE=0` is enforced across all environments and verified in CI and release smoke tests. Kalshi production credentials remain market-data only, and all UI views clearly label paper and demo money.
