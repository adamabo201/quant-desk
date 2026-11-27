"""Shared rules for the cross-venue studies: stressed venue costs, trials, the one-look guard, the gate.

Costs: published base-tier taker fees (``lab.venues.ccxt_venue.EXCHANGES`` for Binance, OKX and Bybit,
read 2026-09-25; Hyperliquid 4.5 bp perps; Coinbase Advanced 40 bp taker at the $10k-50k tier) plus an
assumed half-spread, stressed 2x (docs/architecture/venues.md: "fee schedule plus half-spread, stressed 2x").

The gate for daily-return studies is the registry's backtest bar, unchanged (``registry.DEFAULT_PROMOTION``):
dev DSR over every trial of the experiment, then the holdout of the one selected configuration.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.core.clock import now_iso as now

RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
COST_STRESS = 2.0
HALF_SPREAD_BP = {'BTC': 0.5, 'ETH': 0.5, 'SOL': 1.0}
TAKER_BP = {('binance', 'spot'): 10.0, ('binance', 'perp'): 5.0, ('okx', 'spot'): 10.0, ('okx', 'perp'): 5.0,
            ('bybit', 'spot'): 10.0, ('bybit', 'perp'): 5.5, ('hyperliquid', 'perp'): 4.5, ('coinbase', 'spot'): 40.0}
FEES_AS_OF = '2026-09-25'


def fill_cost(venue: str, market: str, coin: str, stress: float = COST_STRESS) -> float:
    """Stressed cost of one taker fill as a fraction of notional."""
    return stress * (TAKER_BP[(venue, market)] + HALF_SPREAD_BP[coin]) / 1e4


def check_taker_table() -> None:
    """The table must agree with the venue adapters' published fee models (base tier)."""
    from lab.venues import ccxt_venue as cv
    for (venue, market), bp in TAKER_BP.items():
        key = {'binance': 'binance' if market == 'spot' else 'binanceusdm'}.get(venue, venue)
        spec = cv.EXCHANGES.get(key)
        if spec and market in spec['fees']:
            assert abs(spec['fees'][market][1] - bp) < 1e-9, (venue, market, spec['fees'][market], bp)


def guard_one_look(path: Path, experiment: str, force: bool) -> dict | None:
    previous = json.loads(path.read_text()) if path.exists() else None
    if previous and previous.get('holdout') and not force:
        raise SystemExit(f'{experiment}: the holdout was already evaluated on {previous.get("run_at")}; '
                         're-running needs --force and is recorded as contaminated')
    return previous


def previous_holdouts(previous: dict | None) -> list:
    if not (previous and previous.get('holdout')):
        return []
    return [*(previous.get('previous_holdouts') or []), {'run_at': previous.get('run_at'),
                                                         'selected': previous['holdout'].get('selected')}]


def append_trials(experiment: str, rows: list[dict], start: str, end: str, kind: str = 'crypto_study', *,
                  inputs: dict | None, provenance: tuple[str | None, str] | None = None) -> None:
    """Every dev configuration is a trial (append-only, as registry.develop does), stamped by
    ``registry.append_trials`` with the fingerprint of ``inputs`` (what the run loaded, its date-indexed frames cut at
    ``end``; None counts every row) and the checkout ``provenance`` taken before the load (#2099)."""
    at = now()
    data_fp = None if inputs is None else registry.input_fingerprint(inputs, through=end)
    registry.append_trials([{'experiment': experiment, 'at': at, 'kind': kind, 'start': start, 'end': end, **r}
                            for r in rows], data_fp, provenance, path=TRIALS, default=float)


def trial_srs(experiment: str) -> list[float | None]:
    """Every trial's per-period Sharpe, None and nonfinite ones too: each counts in the DSR's N (#2113)."""
    return registry.trial_srs(experiment)


def stats(r: pd.Series, bench: pd.Series | None = None) -> dict:
    r = r.dropna()
    if len(r) < 20:
        return {'days': int(len(r))}
    out = metrics.summary(r, bench=bench.reindex(r.index) if bench is not None else None)
    out['ann_return'] = round(float(r.mean() * 365), 6)
    return out


def gate(dev_dsr: float, n_trials: int, hold: dict, looks: int = 1) -> tuple[str, list[str]]:
    """registry.verdict's checks with the default bar, for a study's daily return series."""
    bar = registry.DEFAULT_PROMOTION
    alpha_t = hold.get('alpha_t') or 0
    checks = [
        (dev_dsr >= bar['min_dsr'], f"dev DSR {dev_dsr:.2f} vs {bar['min_dsr']} ({n_trials} trials)"),
        (hold.get('sharpe', 0) >= bar['min_holdout_sharpe'], f"holdout Sharpe {hold.get('sharpe', 0):.2f} vs {bar['min_holdout_sharpe']}"),
        (hold.get('t_stat', 0) >= bar['min_holdout_t'], f"holdout t {hold.get('t_stat', 0):.2f} vs {bar['min_holdout_t']}"),
        (hold.get('max_dd', -1) >= bar['max_holdout_dd'], f"holdout max DD {hold.get('max_dd', -1):.1%} vs {bar['max_holdout_dd']:.0%}"),
        (hold.get('days', 0) >= bar['min_holdout_days'], f"holdout days {hold.get('days', 0)} vs {bar['min_holdout_days']}"),
        (alpha_t >= bar['min_holdout_alpha_t'], f"holdout alpha t {alpha_t:.2f} vs {bar['min_holdout_alpha_t']} (beta {hold.get('beta') or 0:.2f})"),
    ]
    failed = [m for ok, m in checks if not ok]
    if looks != 1:
        failed.append(f'holdout viewed {looks} times')
    return ('edge', [m for _, m in checks]) if not failed else ('no edge', failed)


def cash_rate(start: str, end: str) -> float | None:
    """Mean 13-week T-bill yield (Yahoo ^IRX) over a window, as a decimal: the capital's alternative."""
    try:
        from lab.data import loaders as data
        irx = data.bars('^IRX')['close'].loc[start:end]
        return round(float(irx.mean()) / 100, 4) if len(irx) else None
    except Exception:  # noqa: BLE001 - reporting only
        return None


def drawdown_episodes(r: pd.Series, n: int = 3) -> list[dict]:
    """The n deepest peak-to-trough drawdowns: start, trough, recovery (or None), depth."""
    eq = (1 + r.fillna(0)).cumprod()
    peak = eq.cummax()
    dd = eq / peak - 1
    out, used = [], pd.Series(False, index=dd.index)
    for _ in range(n):
        cand = dd[~used]
        if cand.empty or cand.min() >= 0:
            break
        trough = cand.idxmin()
        start = eq.loc[:trough].idxmax()
        after = eq.loc[trough:]
        rec = after[after >= eq.loc[start]]
        end = rec.index[0] if len(rec) else None
        out.append({'start': str(start.date()), 'trough': str(trough.date()), 'recovered': str(end.date()) if end is not None else None,
                    'depth': round(float(dd.loc[trough]), 4)})
        used.loc[start:(end if end is not None else dd.index[-1])] = True
    return out


def r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        return None if not math.isfinite(float(obj)) else float(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (pd.Timestamp, datetime)):
        return obj.isoformat()
    return obj
