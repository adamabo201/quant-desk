# 0010: Alpaca trades stocks/ETFs only; crypto sleeves move to demo venues
Date: 2026-09-28 · Status: Accepted
## Context
Alpaca crypto costs about 25 bp/side plus spread; Bybit demo spot lists every coin the crypto sleeves trade and OKX
demo is already the perps venue. Production runs in the EEA, where tokenized stocks on Bybit and OKX are excluded.
## Decision
crypto-trend and crypto-trend-basket move to demo venues as soon as their kill, ATR stop, post-restore fence and
perps mirror are re-pointed, each a money-path change with a risk review; at the switch their Alpaca positions are
flattened and that forward record ends. Stock ideas cross-apply to tokens only as separate pre-registered
experiments. Tokenized stocks stay read-only until the owner confirms eligibility.
## Expected outcome
Lower measured implementation shortfall on the crypto sleeves (compare with #321's 40 bp/side stress).
## Review date
At the switch, then 60 sessions later: realized cost per side on the new venue against Alpaca's.
## Outcome
— (not switched yet). 2026-10-24: the venue is measured daily by the `bybit_spot` probe (#1398), the crypto session runs
on either venue through `CRYPTO_VENUE` (#1404), and the switch runbook is docs/OPS.md "Switch the crypto sleeves' venue".
The switch itself waits on a week of probe readings and the owner's call on the demo account's size.
2026-11-14: the owner resumed the crypto sleeves on Bybit demo spot (`LEDGER.md`, #2726); they stay paused on Alpaca.
The cost per side against Alpaca's is due 60 sessions after the first Bybit session.
