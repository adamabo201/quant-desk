# lab/quant
> Purpose: which option-pricing and volatility models the desk has, and how each is proved.
> Owner: quant-researcher · Last reviewed: 2026-11-25

## What's here
| Entry | What it is |
|---|---|
| [`bsm.py`](bsm.py) | Black-Scholes-Merton prices, analytic Greeks, implied vol, put-call parity, forward and dividend helpers |
| [`surface.py`](surface.py) | vol metrics from a recorded chain: our IVs, forward, ATM and 25-delta vols, term structure, VRP, dealer gamma |
| [`shadow.py`](shadow.py), [`shadow_rules.toml`](shadow_rules.toml) | the options shadow book: pre-registered rules replayed on the recorded chains (a simulation) |
| [`realized.py`](realized.py) | realized-vol estimators: close-to-close, Parkinson, Garman-Klass, Rogers-Satchell, Yang-Zhang |

Pure functions: `bsm.py` on floats (standard library), `realized.py` on OHLC frames (pandas); no data, no orders.

## Who reads vol_metrics and option_shadow
Decision (2026-11-25, quant-researcher, #3648): the `vol` job in `terminal/scheduler.py` records the chains only
(`option_quotes`, raw data that cannot be rebuilt). `vol_metrics` and `option_shadow` are built on demand by whoever
reads them, with `python -m lab.quant.shadow [db]` (it runs `surface.refresh`, then `shadow.refresh`, and prints each
rule's summary), on a copy of the desk database such as a restored backup.
- Readers today: `vol_metrics` is read only by `shadow.py` (the `rate` and `vrp_30d` it replays); `option_shadow` by
  no code, page, route, alert, study or routine. `options_book.py` (`/api/desk` `accounts.options`) reads
  `option_quotes` directly and uses `shadow.Session`, not the tables.
- The first reader to come is the ADR 0037 review (2027-01-15, options parked): its forward evidence is the shadow
  book on the recorded chains, which this command rebuilds in full.
- Why: nothing reads the output, and the trader runs on a 2 GB VM under memory pressure (#3449); the nightly
  steps loaded pandas and daily bars (`^IRX`, SPY, QQQ, IWM) into it every session.
- No history is lost. `shadow.refresh` deletes and replays `option_shadow` from `option_quotes` and `vol_metrics`
  alone. `surface.refresh` fills only the days still without metrics, so rows already written stay as they were.
  One difference: a day computed later reads the daily bars as of the run, so its 21-day realized vol and rate
  include that day's final close. The nightly run read whatever the bar cache held five minutes before the close.
  That moves `vrp_30d` (the `vrp-long-spy` signal, held from the next session) by at most that day's bar of the 21.

## How to run and test
`python -m unittest tests.quant.test_bsm tests.quant.test_realized tests.quant.test_surface tests.quant.test_shadow -q`; the full lab suite is in [`CLAUDE.md`](../../CLAUDE.md) "Run, test, deploy".

## See also
- [`docs/reference/quant-options.md`](../../docs/reference/quant-options.md): each model's assumptions and where they break.
- [`lab/experiments/README.md`](../experiments/README.md): the gate a strategy built on these models passes through.
