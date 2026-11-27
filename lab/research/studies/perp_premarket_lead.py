"""Study for queue row 78: does the 24/7 equity perp lead the stock's own pre-market into the open?

Pre-registered in ``lab/experiments/perp-premarket-lead.toml`` (2026-11-13); the toml's notes hold the rule.
For session d, on one UTC clock: residual = perp move - stock move, each from 20:00 UTC on the prior session to
12:00 UTC on d. When ``|residual| >= threshold`` trade the stock at its 12:00 UTC pre-market price toward the perp
and exit at the 09:30 open of d. Perp marks are row 76's Hyperliquid cache; stock prices are Alpaca SIP hourly bars
with extended hours (the close of the hour that ends at the clock time).

Usage:
    python -m lab.research.studies.perp_premarket_lead             # development window (records the 2 trials)
    python -m lab.research.studies.perp_premarket_lead --holdout   # the one look of the dev-selected rule
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, registry
from lab.research.studies import overnight_perp_lead as opl

EXPERIMENT = "perp-premarket-lead"
STUDY = "perp_premarket_lead"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/bars"
HISTORY_START = "2025-10-01T00:00:00Z"
SIGNAL_HOUR_UTC, REFERENCE_HOUR_UTC = 12, 20
DEVELOP_T = 2.0
HOLDOUT_T = 1.5


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    fixed = dict(exp.fixed)
    return {
        "dev": list(exp.dev),
        "holdout": list(exp.holdout),
        "grid": dict(exp.grid),
        "universe": list(exp.universe),
        "min_excess_over_cash": float(fixed["min_excess_over_cash"]),
        "min_active_sessions": int(fixed["min_active_sessions"]),
        "cost_per_side": float(fixed["cost_bps"]) * float(fixed["cost_stress"]) / 1e4,
    }


def parse_hour_bars(rows: list[dict]) -> pd.Series:
    """Alpaca hourly bars to a series of each bar's close, indexed by the UTC time the bar ends."""
    if not rows:
        return pd.Series(dtype=float)
    ends = pd.to_datetime([r["t"] for r in rows], utc=True) + pd.Timedelta(hours=1)
    return pd.Series([float(r["c"]) for r in rows], index=ends).sort_index()


def stock_hours(symbol: str, refresh: bool = False) -> pd.Series:
    """SIP hourly closes with extended hours for ``symbol``, cached next to the daily bars."""
    path = data.CACHE / f"alpaca-sip-1h-{symbol}.json"
    if path.exists() and not refresh:
        return parse_hour_bars(json.loads(path.read_text(encoding="utf-8")))
    from lab.trading import safety
    key, secret = safety.market_data_keys()
    rows, token = [], None
    end = (datetime.now(timezone.utc) - pd.Timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    while True:
        q = {"symbols": symbol, "timeframe": "1Hour", "start": HISTORY_START, "end": end, "feed": "sip",
             "adjustment": "all", "limit": 10000, **({"page_token": token} if token else {})}
        req = urllib.request.Request(f"{ALPACA_BARS}?{urllib.parse.urlencode(q)}",
                                     headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.load(resp)
        rows += (body.get("bars") or {}).get(symbol, [])
        token = body.get("next_page_token")
        if not token:
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    return parse_hour_bars(rows)


def load_dataset(universe: list[str], refresh: bool = False) -> dict:
    return {"marks": {t: opl.perp_marks(t, refresh) for t in universe},
            "hours": {t: stock_hours(t, refresh) for t in universe},
            "bars": {t: data.bars(t)[["open"]] for t in universe}}


def name_sessions(marks: pd.Series, hours: pd.Series, bars: pd.DataFrame) -> pd.DataFrame:
    """One row per session d with every price: the residual and the stock's 12:00 UTC to open return."""
    days = bars.index
    rows = []
    for i in range(1, len(days)):
        d, prev = days[i], days[i - 1]
        p_ref, p_sig = opl._at(marks, prev, REFERENCE_HOUR_UTC), opl._at(marks, d, SIGNAL_HOUR_UTC)
        s_ref, s_sig = opl._at(hours, prev, REFERENCE_HOUR_UTC), opl._at(hours, d, SIGNAL_HOUR_UTC)
        if None in (p_ref, p_sig, s_ref, s_sig):
            continue
        rows.append({"date": pd.Timestamp(d.date()), "residual": (p_sig / p_ref - 1) - (s_sig / s_ref - 1),
                     "ret": float(bars["open"].iloc[i]) / s_sig - 1})
    return pd.DataFrame(rows).set_index("date") if rows else pd.DataFrame(columns=["residual", "ret"])


def panel(ds: dict, start: str, end: str) -> dict[str, pd.DataFrame]:
    out = {}
    for t in ds["marks"]:
        f = name_sessions(ds["marks"][t], ds["hours"][t], ds["bars"][t])
        f = f.loc[(f.index >= pd.Timestamp(start)) & (f.index <= pd.Timestamp(end))]
        if len(f):
            out[t] = f
    return out


def book(sessions: dict[str, pd.DataFrame], threshold_bp: float, cost_per_side: float) -> pd.Series:
    legs = []
    for f in sessions.values():
        a = f[f["residual"].abs() * 1e4 >= threshold_bp]
        if len(a):
            legs.append(np.sign(a["residual"]) * a["ret"] - 2 * cost_per_side)
    all_days = sorted(set().union(*(f.index for f in sessions.values()))) if sessions else []
    if not legs:
        return pd.Series(0.0, index=pd.Index(all_days))
    return pd.concat(legs).groupby(level=0).mean().reindex(all_days, fill_value=0.0)


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    ds = ds or load_dataset(cfg["universe"])
    sessions = panel(ds, *cfg["dev"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["dev"])
    grid, trial_rows = [], []
    for threshold in cfg["grid"]["threshold_bp"]:
        rule = {"threshold_bp": threshold}
        s = opl.stats(book(sessions, threshold, cfg["cost_per_side"]))
        grid.append({**rule, **s})
        trial_rows.append({"experiment": EXPERIMENT, "at": at, "kind": "alpha_study", "config": rule,
                           "start": cfg["dev"][0], "end": cfg["dev"][1], "events": s["active_sessions"],
                           "sharpe": s["sharpe"], "t_stat": s["t_stat"], "annual_pct": round(s["cagr"] * 100, 2),
                           "max_drawdown": s["max_dd"]})
    registry.append_trials(trial_rows, registry.input_fingerprint({"dataset": ds}), provenance, path=TRIALS)
    eligible = [g for g in grid if g["active_sessions"] >= cfg["min_active_sessions"]] or grid
    selected = max(eligible, key=lambda g: g["sharpe"])
    cleared = (selected["active_sessions"] >= cfg["min_active_sessions"] and selected["t_stat"] >= DEVELOP_T
               and selected["cagr"] - tbill >= cfg["min_excess_over_cash"])
    allrows = pd.concat(sessions.values()) if sessions else pd.DataFrame(columns=["residual", "ret"])
    diagnostic = {"name_sessions": len(allrows),
                  "residual_vs_ret_correlation": round(float(allrows["residual"].corr(allrows["ret"])), 3)
                  if len(allrows) > 2 else None,
                  "median_abs_residual_bp": round(float(allrows["residual"].abs().median()) * 1e4, 1)
                  if len(allrows) else None}
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}, {len(sessions)} names): best of {len(grid)} rules is "
              f"residual >= {selected['threshold_bp']} bp: Sharpe {selected['sharpe']}, t {selected['t_stat']}, "
              f"{selected['active_sessions']} active sessions, {selected['mean_bps']} bp net per active session, CAGR "
              f"{selected['cagr'] * 100:.2f}% vs T-bill {tbill * 100:.2f}%. "
              + ("Develop bar MET; the holdout needs its research-review first." if cleared else
                 "Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few sessions); holdout refused."))
    return {"experiment": EXPERIMENT, "study": STUDY, "developed_at": at,
            "sample": {"dev": {"names": sorted(sessions), **diagnostic}},
            "rules": {"grid": grid, "selected": selected, "cleared_develop_bar": cleared, "tbill": tbill},
            "summary": {"verdict_reason": reason}, "verdict": "in-progress" if cleared else "develop bar",
            "holdout": None}


def holdout(res: dict, cfg: dict, force: bool, ds: dict | None = None) -> dict:
    sel = (res.get("rules") or {}).get("selected")
    if not sel or not res["rules"].get("cleared_develop_bar"):
        raise SystemExit(f"{EXPERIMENT}: below the develop bar; the holdout is never looked at")
    if res.get("holdout") and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; re-running needs --force and is "
                         "recorded as contaminated")
    if res.get("holdout"):
        res.setdefault("previous_holdouts", []).append(res["holdout"])
    ds = ds or load_dataset(cfg["universe"])
    s = opl.stats(book(panel(ds, *cfg["holdout"]), sel["threshold_bp"], cfg["cost_per_side"]))
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["holdout"])
    passed = s["t_stat"] >= HOLDOUT_T and s["cagr"] - tbill >= cfg["min_excess_over_cash"]
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "selected": s, "tbill": tbill,
                      "contaminated": bool(force), "looks": len(res.get("previous_holdouts") or []) + 1}
    res["verdict"] = "PASS" if passed else "FAIL"
    res["summary"]["verdict_reason"] = (
        f"Holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): residual >= {sel['threshold_bp']} bp: Sharpe "
        f"{s['sharpe']}, t {s['t_stat']}, {s['active_sessions']} active sessions, CAGR {s['cagr'] * 100:.2f}% vs "
        f"T-bill {tbill * 100:.2f}%; verdict {res['verdict']}.")
    return res


def write_markdown(res: dict, path) -> None:
    d = res["sample"]["dev"]
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             f"Diagnostic (dev, not a trial): {d.get('name_sessions')} name-sessions, median |residual| "
             f"{d.get('median_abs_residual_bp')} bp, correlation of residual with the 12:00 UTC-to-open return "
             f"{d.get('residual_vs_ret_correlation')}.", "",
             "## Development grid (20 bp/side stressed)", "",
             "| Threshold (bp) | Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |",
             "|---|---|---|---|---|---|---|---|"]
    for g in res["rules"]["grid"]:
        lines.append(f"| {g['threshold_bp']} | {g['active_sessions']} | {g['mean_bps']} | {g['sharpe']} | "
                     f"{g['t_stat']} | {g['hit_rate']} | {g['cagr'] * 100:.2f}% | {g['max_dd'] * 100:.2f}% |")
    if res.get("holdout"):
        h = res["holdout"]["selected"]
        lines += ["", "## Holdout", "", f"Evaluated {res['holdout']['at']}: {res['verdict']}. Sharpe {h['sharpe']}, "
                  f"t {h['t_stat']}, {h['active_sessions']} active sessions, {h['mean_bps']} bp net per active session."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.perp_premarket_lead")
    ap.add_argument("--holdout", action="store_true", help="the one holdout look of the dev-selected rule")
    ap.add_argument("--force", action="store_true", help="re-run a holdout look (recorded as contaminated)")
    args = ap.parse_args(argv)
    if args.holdout:
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f"{STUDY}.json"
    prev = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if args.holdout:
        if not prev:
            raise SystemExit(f"{EXPERIMENT}: run develop before the holdout")
        res = holdout(prev, cfg, args.force)
    else:
        if prev.get("holdout"):
            raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; a new dev run would re-select after it")
        res = develop(cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + "\n", encoding="utf-8")
    write_markdown(res, RESULTS / f"{STUDY}.md")
    print(res["summary"]["verdict_reason"])


if __name__ == "__main__":
    main()
