# Dev-window re-run on numpy 2.5.3 (PR #214, #126, #148)

An audit, not a research-gate change. The canonical results (`lab/results/<experiment>.json`, `leaderboard.json`)
are untouched here: their stored `dev_stats`, `dev_dsr`, `trials` and verdicts are as before. Machine-readable
receipt: `dev_rerun_numpy25.receipt.json` (versions, input-cache SHA-256s, per-experiment row hashes for both numpy
versions, the ibs-reversion decomposition).

## What ran
- `python -m lab develop <name>` for the five ETF PASS experiments, in a cloud container on Python 3.12.3,
  pandas 3.0.6 and numpy 2.5.3. The code was develop `b32aa04`, which includes #126's dev-end truncation. The data
  was a Yahoo download taken once, snapshotted and hashed in the receipt. The run wrote to a working copy, and
  only its trial rows are kept: 53 rows in `trials.jsonl` with no `run` tag.
- A control run: the same code, the same snapshot and the same 53 configurations under numpy 2.4.6 (same Python
  and pandas). Registry storage was redirected to scratch while it ran. Its 53 rows are appended with
  `"run": "numpy_control"`, because every evaluated configuration counts as a trial.
- A crypto code-path check: the four crypto experiments' grids (172 configs) under both numpy versions, on
  **Yahoo stand-in bars**, not their Binance history. This is synthetic evidence about numerics only. It is not
  strategy evidence, and it is not recorded as trials.

## Results, on the tested inputs
| experiment | recorded Sharpe | re-run Sharpe | recorded DSR (trials) | DSR at re-run (trials) | DSR, full record (trials) | 2.4.6 vs 2.5.3 |
|---|---|---|---|---|---|---|
| etf-sma-trend | 0.718537 | 0.718536 | 0.9679 (18) | 0.9616 (36) | 0.9577 (54) | identical rows |
| etf-sma-trend-volmanaged | 0.662096 | 0.662095 | 0.9810 (6) | 0.9792 (12) | 0.9783 (18) | identical rows |
| etf-tsmom-ls | 0.592017 | 0.592016 | 0.9656 (4) | 0.9615 (8) | 0.9593 (12) | identical rows |
| ibs-reversion | 0.682199 | 0.683343 | 0.9219 (24) | 0.8900 (48) | **0.8681 (72)** | identical rows |
| sma-trend-broad-replication | 0.741900 | 0.741900 | 0.9939 (1) | 0.9939 (2) | 0.9939 (3) | identical rows |

- **numpy.** On these inputs, 2.4.6 and 2.5.3 produce identical trial rows (identical row hashes). The four
  crypto code paths produce identical daily net series on the stand-in bars. Nothing here is explained by #148.
  The stand-in check does not validate the crypto experiments on their own history.
- **ibs-reversion's Sharpe, +0.0011.** On the full panel with fresh data it is 0.683163, so the data refresh
  accounts for +0.0010. Truncated at the dev end (#126) it is 0.683343, so #126 accounts for +0.0002.
- **The other experiments' Sharpes** move by ≤1e-6 after the data refresh.
- **DSR** depends on the trial count and on the spread of the trial Sharpes. It fell for four experiments and is
  unchanged at four decimals for sma-trend-broad-replication.
- **ibs-reversion's stored PASS is not reconfirmed.** On the full trial record its dev DSR is below the 0.90 bar.
  The verdict change is proposed separately for the user's decision (#122). Until then its stored verdict is stale,
  pending that decision. It is not live, and no allocation, selection or promotion changes here.

## Crypto: incomplete
crypto-trend, crypto-trend-basket and their ATR-stop variants were **not** re-run, and no trials were recorded for
them:
- **Cloud container.** Its egress proxy refused api.binance.com and data.alpaca.markets. That was observed.
- **Research runner.** It was not dispatched. That it is geo-blocked is inferred, not observed: it runs on US
  `ubuntu-latest`, Binance blocks US regions (docs/VENUES.md), and the Alpaca fallback starts in 2021.
- **Next step.** The route to a run with Binance history is the coordinator's call.

## Scripts (run from the repo root, `PYTHONPATH=. LAB_CACHE=<snapshot>`)
Control: `develop` with registry storage redirected to a scratch copy.
```python
"""Scratch develop run: registry storage redirected to a copy of lab/results; nothing in the repo is written."""
import json, shutil, sys, numpy
from pathlib import Path
from lab import registry
out = Path(sys.argv[1]); names = sys.argv[2:]
if out.exists(): shutil.rmtree(out)
shutil.copytree('lab/results', out)
registry.RESULTS = out; registry.TRIALS = out / 'trials.jsonl'
res = {'numpy': numpy.__version__}
for n in names:
    s = registry.develop(n)
    rows = [json.loads(l) for l in registry.TRIALS.read_text().splitlines() if l.strip()]
    mine = [r for r in rows if r['experiment'] == n][-len(registry.Experiment.load(n).configs()):]
    res[n] = {'selected': s['selected'], 'dev_stats': s['dev_stats'], 'dev_dsr': s['dev_dsr'], 'trials': s['trials'],
              'holdout_stale': s.get('holdout_stale'), 'rows': [{k: v for k, v in r.items() if k != 'at'} for r in mine]}
    print(n, s['dev_stats']['sharpe'], s['dev_dsr'], s['trials'], flush=True)
json.dump(res, open(out.with_suffix('.json'), 'w'), indent=1, default=str)
```

Crypto code-path check (stand-in bars; writes nothing to the registry):
```python
"""numpy A/B on the crypto code paths with Yahoo stand-in bars. Pure computation: no registry writes, not a trial."""
import json, os, sys, numpy
from pathlib import Path
from lab import registry, metrics
have = {p.stem.replace('-', '/') for p in Path(os.environ['LAB_CACHE']).glob('*.parquet')}
out = {'numpy': numpy.__version__}
for n in ['crypto-trend', 'crypto-trend-atr-stop', 'crypto-trend-basket', 'crypto-trend-basket-atr-stop']:
    e = registry.Experiment.load(n); e.universe = [s for s in e.universe if s in have]
    prices = {k: v.loc[:e.dev[1]].copy() for k, v in e.prices().items()}
    rows = []
    for c in e.configs():
        res = registry.simulate(e, prices, c, e.stress_cost_bps)
        r = registry._window(res.net, *e.dev)
        rows.append({'config': c, 'stats': metrics.summary(r, res.daily), 'net': [float(x) for x in r.values]})
    out[n] = rows
    print(n, len(rows), max(x['stats']['sharpe'] for x in rows), flush=True)
json.dump(out, open(sys.argv[1], 'w'))
```
