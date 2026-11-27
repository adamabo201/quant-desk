# 0006: Kalshi scanners shadow-only until a scorecard is promising
Date: 2026-09-26 · Status: Superseded by 0026
## Context
The crypto fair-value scanner lost 4.1¢/contract on a production-data holdout (t −6.3) and the asset fair-value
scanner's forward scorecard reached −7.6¢/contract (t −2.57). Kalshi work was consuming research time without edge.
## Decision
Scanners keep scoring in shadow (`paper_book.EARN_FIRST`), AI forecasts keep their small demo trades, and there is
no new Kalshi model work until a scorecard is promising (≥50 settled, net > 0, t ≥ 2). Research effort moves to
trend, options and execution.
## Expected outcome
Zero Kalshi engineering hours until a scanner's own forward record earns them back.
## Review date
When any scanner reaches 50 settled signals; the weekly `improve` routine reports the counts.
## Outcome
Superseded by 0026 on 2026-10-24: the owner asked for more prediction-market presence. No scanner reached
50 settled with a promising scorecard; the `EARN_FIRST` shadow rule itself stays in `lab/paper_book.py`.
