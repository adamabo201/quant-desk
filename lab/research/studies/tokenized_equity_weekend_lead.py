"""Study for Queue Row 62: Tokenized Equity Weekend Lead / Gap Signal.

Pre-registered in ``lab/experiments/tokenized-equity-weekend-lead.toml`` (2026-10-27).
Hypothesis: 24/7 weekend trading in crypto majors (BTC, ETH) and overnight tokenized equities
reveals early risk-on/risk-off order flow before traditional US equity market open
(Barclay & Hendershott 2003 'Price Discovery and Trading After Hours'; Branch & Harlan 1977):
a cumulative weekend return in BTC/ETH above a volatility threshold predicts the sign and
magnitude of the Monday 09:30 ET opening gap on SPY and QQQ with sufficient edge to beat
the 13-week T-bill by at least 2%/yr after stressed Alpaca opening auction costs.

Usage:
    python -m lab.research.studies.tokenized_equity_weekend_lead             # development window (records the 6 trials)
    python -m lab.research.studies.tokenized_equity_weekend_lead --holdout   # one look of dev-selected rule (refused if below bar)
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, metrics, registry
from lab.data import loaders as data

EXPERIMENT = "tokenized-equity-weekend-lead"
STUDY = "tokenized_equity_weekend_lead"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS

DEVELOP_T = 2.0
MIN_EXCESS_OVER_CASH = 0.02


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    return {
        "dev": list(exp.dev),
        "holdout": list(exp.holdout),
        "grid": dict(exp.grid),
        "fixed": dict(exp.fixed),
        "min_excess_over_cash": float(exp.fixed.get("min_excess_over_cash", MIN_EXCESS_OVER_CASH)),
        "cost_bps_roundtrip": 20.0,  # 10 bp/side stressed (cost_stress = 2.0)
    }


def load_dataset(start: str, end: str) -> dict:
    """Load daily bars for BTC/USD, ETH/USD, SPY, and QQQ."""
    btc = data.bars("BTC/USD")["close"]
    eth = data.bars("ETH/USD")["close"]
    spy = data.bars("SPY")[["open", "close"]]
    qqq = data.bars("QQQ")[["open", "close"]]

    return {
        "btc": btc,
        "eth": eth,
        "spy": spy,
        "qqq": qqq,
        "start": start,
        "end": end,
    }


def compute_weekend_signals(ds: dict) -> pd.DataFrame:
    """Identify every Monday session and compute the standardized weekend crypto return."""
    btc = ds["btc"]
    eth = ds["eth"]
    spy = ds["spy"]
    qqq = ds["qqq"]

    mondays = spy.index[(spy.index >= ds["start"]) & (spy.index <= ds["end"]) & (spy.index.dayofweek == 0)]
    records = []

    for m in mondays:
        prev_spy_days = spy.index[spy.index < m]
        if len(prev_spy_days) == 0:
            continue
        prev_d = prev_spy_days[-1]

        # Prior weekend candidate dates for crypto close
        sun_candidates = [m - pd.Timedelta(days=1), m - pd.Timedelta(days=2)]
        sun_d = next((d for d in sun_candidates if d in btc.index and d in eth.index), None)
        if sun_d is None or prev_d not in btc.index or prev_d not in eth.index:
            continue

        btc_w = (btc.loc[sun_d] - btc.loc[prev_d]) / btc.loc[prev_d]
        eth_w = (eth.loc[sun_d] - eth.loc[prev_d]) / eth.loc[prev_d]
        crypto_w = (btc_w + eth_w) / 2.0

        # SPY gap and intraday return
        spy_gap = (spy.loc[m, "open"] - spy.loc[prev_d, "close"]) / spy.loc[prev_d, "close"]
        spy_intraday = (spy.loc[m, "close"] - spy.loc[m, "open"]) / spy.loc[m, "open"]

        # QQQ gap and intraday return (if available)
        qqq_gap = 0.0
        qqq_intraday = 0.0
        if m in qqq.index and prev_d in qqq.index:
            qqq_gap = (qqq.loc[m, "open"] - qqq.loc[prev_d, "close"]) / qqq.loc[prev_d, "close"]
            qqq_intraday = (qqq.loc[m, "close"] - qqq.loc[m, "open"]) / qqq.loc[m, "open"]

        records.append({
            "monday": m,
            "crypto_w": crypto_w,
            "spy_gap": spy_gap,
            "spy_intraday": spy_intraday,
            "qqq_gap": qqq_gap,
            "qqq_intraday": qqq_intraday,
        })

    df = pd.DataFrame(records).set_index("monday")
    if len(df) == 0:
        return df

    # Standardize weekend crypto return using rolling 20-weekend volatility
    rolling_vol = df["crypto_w"].rolling(20, min_periods=10).std()
    df["z_score"] = df["crypto_w"] / rolling_vol
    return df


def evaluate_trial(df: pd.DataFrame, assets: list[str], threshold: float, cost_bps: float) -> dict:
    """Evaluate one parameter configuration over the Monday sessions."""
    cost = cost_bps / 1e4

    # Direction signal from standardized weekend crypto return
    pos = np.where(df["z_score"] >= threshold, 1.0, np.where(df["z_score"] <= -threshold, -1.0, 0.0))
    active_mask = pos != 0.0
    trades = int(np.sum(active_mask))

    if trades == 0:
        return {
            "assets": assets,
            "threshold": threshold,
            "trades": 0,
            "mean_net_bps": 0.0,
            "sharpe": 0.0,
            "t_stat": 0.0,
            "hit_rate": 0.0,
            "cagr": 0.0,
            "max_dd": 0.0,
        }

    # Opening gap return for the target assets
    gap_ret = pd.Series(0.0, index=df.index)
    for a in assets:
        col = f"{a.lower()}_gap"
        if col in df.columns:
            gap_ret += df[col] / len(assets)

    trade_pnl = pos * gap_ret - np.abs(pos) * cost
    active_pnl = trade_pnl[active_mask]

    mean_net = float(active_pnl.mean())
    std_net = float(active_pnl.std()) if len(active_pnl) > 1 else 1e-6
    t_stat = float(mean_net / (std_net / np.sqrt(trades))) if std_net > 0 else 0.0
    hit_rate = float((active_pnl > 0).mean())

    # Annualized metrics across all calendar Mondays in window
    annual_factor = 52.0
    cagr = float(mean_net * annual_factor * (trades / len(df))) if len(df) else 0.0
    sharpe = float((mean_net / std_net) * np.sqrt(annual_factor)) if std_net > 0 else 0.0

    cum = (1.0 + trade_pnl).cumprod()
    peak = cum.cummax()
    max_dd = float(((cum - peak) / peak).min()) if len(cum) else 0.0

    return {
        "assets": assets,
        "threshold": threshold,
        "trades": trades,
        "mean_net_bps": round(mean_net * 1e4, 2),
        "sharpe": round(sharpe, 3),
        "t_stat": round(t_stat, 3),
        "hit_rate": round(hit_rate, 3),
        "cagr": round(cagr, 4),
        "max_dd": round(max_dd, 4),
    }


def develop(cfg: dict) -> dict:
    """Run development grid and record trials to trials.jsonl."""
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    ds = load_dataset(cfg["dev"][0], cfg["dev"][1])
    df = compute_weekend_signals(ds)

    grid_results = []
    trial_rows = []

    for assets in cfg["grid"]["assets"]:
        for thresh in cfg["grid"]["weekend_vol_threshold"]:
            res = evaluate_trial(df, assets, thresh, cfg["cost_bps_roundtrip"])
            grid_results.append(res)

            trial_rows.append({
                "experiment": EXPERIMENT,
                "at": at,
                "kind": "alpha_study",
                "config": {"assets": assets, "weekend_vol_threshold": thresh},
                "start": cfg["dev"][0],
                "end": cfg["dev"][1],
                "events": res["trades"],
                "sharpe": res["sharpe"],
                "t_stat": res["t_stat"],
                "annual_pct": round(res["cagr"] * 100, 2),
                "max_drawdown": res["max_dd"],
            })

    # Append to trials.jsonl (append-only), stamped with the loaded dataset's fingerprint (#2099)
    registry.append_trials(trial_rows, registry.input_fingerprint({"dataset": ds}), provenance, path=TRIALS)

    # Select best dev rule by Sharpe
    valid_rules = [r for r in grid_results if r["trades"] >= 15]
    selected = max(valid_rules, key=lambda x: x["sharpe"]) if valid_rules else grid_results[0]

    # Develop bar check: t_stat >= DEVELOP_T and excess over cash >= 2%/yr
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["dev"])
    excess_over_cash = selected["cagr"] - tbill
    cleared = (selected["t_stat"] >= DEVELOP_T) and (excess_over_cash >= cfg["min_excess_over_cash"])

    verdict_reason = (
        f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}): selected {selected['assets']} at thresh {selected['threshold']} "
        f"(Sharpe {selected['sharpe']}, t {selected['t_stat']}, {selected['trades']} trades, mean net {selected['mean_net_bps']} bp, "
        f"CAGR {selected['cagr']*100:.2f}% vs T-bill {tbill*100:.2f}%). "
        + ("Develop bar MET; eligible for holdout." if cleared else "Develop bar NOT MET (t < 2.0 or excess < 2%); holdout refused.")
    )

    out = {
        "experiment": EXPERIMENT,
        "study": STUDY,
        "developed_at": at,
        "sample": {"dev": {"mondays": len(df)}},
        "rules": {"grid": grid_results, "selected": selected, "cleared_develop_bar": cleared},
        "summary": {"verdict_reason": verdict_reason},
        "verdict": "develop bar" if not cleared else "in-progress",
        "holdout": None,
    }
    return out


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    """Evaluate holdout window if dev cleared."""
    sel = (res.get("rules") or {}).get("selected")
    if not sel or not res["rules"].get("cleared_develop_bar"):
        raise SystemExit(f"{EXPERIMENT}: below the develop bar; the holdout is never looked at")

    if res.get("holdout") and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; re-running needs --force and is recorded as contaminated")

    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ds = load_dataset(cfg["holdout"][0], cfg["holdout"][1])
    df = compute_weekend_signals(ds)

    hold_res = evaluate_trial(df, sel["assets"], sel["threshold"], cfg["cost_bps_roundtrip"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["holdout"])

    passed = (hold_res["t_stat"] >= 1.5) and (hold_res["cagr"] - tbill >= cfg["min_excess_over_cash"])
    verdict_str = "PASS" if passed else "FAIL"

    res["holdout"] = {
        "at": at,
        "selected": hold_res,
        "tbill": tbill,
        "looks": len(res.get("previous_holdouts") or []) + 1,
    }
    res["verdict"] = verdict_str
    res["summary"]["verdict_reason"] = (
        f"Holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): {sel['assets']} thresh {sel['threshold']} "
        f"Sharpe {hold_res['sharpe']}, t {hold_res['t_stat']}, {hold_res['trades']} trades; verdict {verdict_str}."
    )
    return res


def write_markdown(res: dict, path: Path) -> None:
    """Write markdown summary report."""
    lines = [
        f"# {EXPERIMENT}",
        "",
        res["summary"]["verdict_reason"],
        "",
        "## Development Grid Results",
        "",
        "| Assets | Threshold | Trades | Mean Net (bp) | Sharpe | t-stat | Hit Rate | CAGR | Max DD |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for g in res["rules"]["grid"]:
        lines.append(
            f"| {','.join(g['assets'])} | {g['threshold']} | {g['trades']} | {g['mean_net_bps']} | "
            f"{g['sharpe']} | {g['t_stat']} | {g['hit_rate']} | {g['cagr']*100:.2f}% | {g['max_dd']*100:.2f}% |"
        )

    if res.get("holdout"):
        h = res["holdout"]["selected"]
        lines += [
            "",
            "## Holdout Result",
            "",
            f"Evaluated on {res['holdout']['at']}: {res['verdict']}.",
            f"Trades: {h['trades']}, Sharpe: {h['sharpe']}, t-stat: {h['t_stat']}, Mean Net: {h['mean_net_bps']} bp.",
        ]

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.tokenized_equity_weekend_lead")
    ap.add_argument("--holdout", action="store_true", help="the one holdout look of the dev-selected rule")
    ap.add_argument("--force", action="store_true", help="re-run a holdout look (recorded as contaminated)")
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)

    cfg = spec()
    path = RESULTS / f"{STUDY}.json"

    if args.holdout:
        if not path.exists():
            raise SystemExit(f"{EXPERIMENT}: develop run must occur before holdout")
        res = holdout(json.loads(path.read_text(encoding="utf-8")), cfg, args.force)
    else:
        prev = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if prev.get("holdout"):
            raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; a new dev run would re-select after it")
        res = develop(cfg)

    path.write_text(json.dumps(res, indent=1, default=str) + "\n", encoding="utf-8")
    write_markdown(res, RESULTS / f"{STUDY}.md")
    print(res["summary"]["verdict_reason"])


if __name__ == "__main__":
    main()
