"""Study for queue row 77: trade a 24/7 equity perp through the night on its after-hours move.

Pre-registered in ``lab/experiments/overnight-perp-session.toml`` (2026-11-13); the toml's notes hold the rule.
For each NYSE session day d: signal = the perp's return from 20:00 UTC on d to 00:00 UTC on d+1; hold the perp
from 00:00 to 12:00 UTC on d+1, following or fading the signal's sign when ``|signal| >= threshold``. Prices are
Hyperliquid trade.xyz 4h candle opens (``overnight_perp_lead.perp_marks``), the proxy for the OKX demo perp.

Usage:
    python -m lab.research.studies.overnight_perp_session             # development window (records the 4 trials)
    python -m lab.research.studies.overnight_perp_session --holdout   # the one look of the dev-selected rule
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, registry
from lab.research.studies import overnight_perp_lead as opl

EXPERIMENT = "overnight-perp-session"
STUDY = "overnight_perp_session"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
SIGNAL_FROM, SIGNAL_TO, HOLD_TO = 20, 0, 12   # UTC hours: 20:00 on d, 00:00 and 12:00 on d+1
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
        "cost_per_trade": (2 * float(fixed["cost_bps"]) * float(fixed["cost_stress"])
                           + float(fixed["funding_bps_per_trade"])) / 1e4,
    }


def load_dataset(universe: list[str], refresh: bool = False) -> dict:
    return {"marks": {t: opl.perp_marks(t, refresh) for t in universe},
            "sessions": [pd.Timestamp(d.date()) for d in data.bars("SPY").index]}


def name_nights(marks: pd.Series, sessions: list[pd.Timestamp]) -> pd.DataFrame:
    """One row per session day d with all three marks: the after-hours ``signal`` and the night's ``ret``."""
    rows = []
    for d in sessions:
        nxt = d + pd.Timedelta(days=1)
        start, mid, end = opl._at(marks, d, SIGNAL_FROM), opl._at(marks, nxt, SIGNAL_TO), opl._at(marks, nxt, HOLD_TO)
        if start is None or mid is None or end is None:
            continue
        rows.append({"date": d, "signal": mid / start - 1, "ret": end / mid - 1})
    return pd.DataFrame(rows).set_index("date") if rows else pd.DataFrame(columns=["signal", "ret"])


def panel(ds: dict, start: str, end: str) -> dict[str, pd.DataFrame]:
    days = [d for d in ds["sessions"] if pd.Timestamp(start) <= d <= pd.Timestamp(end)]
    out = {t: name_nights(m, days) for t, m in ds["marks"].items()}
    return {t: f for t, f in out.items() if len(f)}


def book(nights: dict[str, pd.DataFrame], direction: str, threshold_bp: float, cost_per_trade: float) -> pd.Series:
    """Daily return of the equal-weight book over every session day any name has a night (0 when none is active)."""
    sign = 1.0 if direction == "follow" else -1.0
    legs = [sign * np.sign(f.loc[f["signal"].abs() * 1e4 >= threshold_bp, "signal"])
            * f.loc[f["signal"].abs() * 1e4 >= threshold_bp, "ret"] - cost_per_trade for f in nights.values()]
    all_days = sorted(set().union(*(f.index for f in nights.values()))) if nights else []
    legs = [x for x in legs if len(x)]
    if not legs:
        return pd.Series(0.0, index=pd.Index(all_days))
    return pd.concat(legs).groupby(level=0).mean().reindex(all_days, fill_value=0.0)


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    ds = ds or load_dataset(cfg["universe"])
    nights = panel(ds, *cfg["dev"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["dev"])
    grid, trial_rows = [], []
    for direction in cfg["grid"]["direction"]:
        for threshold in cfg["grid"]["threshold_bp"]:
            rule = {"direction": direction, "threshold_bp": threshold}
            s = opl.stats(book(nights, direction, threshold, cfg["cost_per_trade"]))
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
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}, {len(nights)} names): best of {len(grid)} rules is "
              f"{selected['direction']} >= {selected['threshold_bp']} bp: Sharpe {selected['sharpe']}, t "
              f"{selected['t_stat']}, {selected['active_sessions']} active nights, {selected['mean_bps']} bp net per "
              f"active night, CAGR {selected['cagr'] * 100:.2f}% vs T-bill {tbill * 100:.2f}%. "
              + ("Develop bar MET; the holdout needs its research-review first." if cleared else
                 "Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few nights); holdout refused."))
    return {"experiment": EXPERIMENT, "study": STUDY, "developed_at": at,
            "sample": {"dev": {"names": sorted(nights), "name_nights": int(sum(len(f) for f in nights.values()))}},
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
    s = opl.stats(book(panel(ds, *cfg["holdout"]), sel["direction"], sel["threshold_bp"], cfg["cost_per_trade"]))
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["holdout"])
    passed = s["t_stat"] >= HOLDOUT_T and s["cagr"] - tbill >= cfg["min_excess_over_cash"]
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "selected": s, "tbill": tbill,
                      "contaminated": bool(force), "looks": len(res.get("previous_holdouts") or []) + 1}
    res["verdict"] = "PASS" if passed else "FAIL"
    res["summary"]["verdict_reason"] = (
        f"Holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): {sel['direction']} >= {sel['threshold_bp']} bp: Sharpe "
        f"{s['sharpe']}, t {s['t_stat']}, {s['active_sessions']} active nights, CAGR {s['cagr'] * 100:.2f}% vs "
        f"T-bill {tbill * 100:.2f}%; verdict {res['verdict']}.")
    return res


def write_markdown(res: dict, path) -> None:
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             "## Development grid (10 bp/side stressed plus 2 bp funding per trade)", "",
             "| Direction | Threshold (bp) | Active nights | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |",
             "|---|---|---|---|---|---|---|---|---|"]
    for g in res["rules"]["grid"]:
        lines.append(f"| {g['direction']} | {g['threshold_bp']} | {g['active_sessions']} | {g['mean_bps']} | "
                     f"{g['sharpe']} | {g['t_stat']} | {g['hit_rate']} | {g['cagr'] * 100:.2f}% | "
                     f"{g['max_dd'] * 100:.2f}% |")
    if res.get("holdout"):
        h = res["holdout"]["selected"]
        lines += ["", "## Holdout", "", f"Evaluated {res['holdout']['at']}: {res['verdict']}. Sharpe {h['sharpe']}, "
                  f"t {h['t_stat']}, {h['active_sessions']} active nights, {h['mean_bps']} bp net per active night."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.overnight_perp_session")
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
