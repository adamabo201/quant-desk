"""Study for queue row 76: does the overnight move of 24/7 equity perps lead the next regular session?

Pre-registered in ``lab/experiments/overnight-perp-lead.toml`` (2026-11-13); the toml's notes hold the rule.
Signal for session d: a Hyperliquid trade.xyz perp's return from 20:00 UTC on the prior session day to 12:00 UTC on
d. Trade at the 09:30 open of d, follow or fade the signal's sign when ``|signal| >= threshold``, exit at the close
of d ("day") or the next session's open ("next_open"). Equal weight across active names, cash otherwise.

The dev run also measures how well the signal calls the cash open gap (``gap_accuracy``, dev window only); the
tokenized scanner shows that measurement instead of invented hit rates.

Usage:
    python -m lab.research.studies.overnight_perp_lead             # development window (records the 8 trials)
    python -m lab.research.studies.overnight_perp_lead --holdout   # the one look of the dev-selected rule
"""
from __future__ import annotations

import argparse
import json
import math
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, registry

EXPERIMENT = "overnight-perp-lead"
STUDY = "overnight_perp_lead"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
HL_INFO = "https://api.hyperliquid.xyz/info"
# The perp that stands for each universe ticker (the toml's notes); the rest trade under their own ticker.
PERP_FOR = {"QQQ": "xyz:XYZ100", "SPY": "xyz:SP500"}
SIGNAL_HOUR_UTC = 12
REFERENCE_HOUR_UTC = 20
DEVELOP_T = 2.0
HOLDOUT_T = 1.5
SESSIONS_PER_YEAR = 252
TIERS = ((0.0, 15.0, "under_15bp"), (15.0, 40.0, "15_to_40bp"), (40.0, math.inf, "over_40bp"))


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


def perp_name(ticker: str) -> str:
    return PERP_FOR.get(ticker, f"xyz:{ticker}")


def _post(body: dict) -> list:
    req = urllib.request.Request(HL_INFO, json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "research-client"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def parse_candles(rows: list[dict]) -> pd.Series:
    """Hyperliquid candles to a UTC-indexed series of each candle's open price (the price at its start time)."""
    if not rows:
        return pd.Series(dtype=float)
    idx = pd.to_datetime([int(r["t"]) for r in rows], unit="ms", utc=True)
    return pd.Series([float(r["o"]) for r in rows], index=idx).sort_index()


def perp_marks(ticker: str, refresh: bool = False) -> pd.Series:
    """4h opening marks for ``ticker``'s perp, cached next to the daily bars (the API serves the last 5000)."""
    path = data.CACHE / f"hl-{perp_name(ticker).replace(':', '-')}-4h.json"
    if path.exists() and not refresh:
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        now = int(time.time() * 1000)
        rows = _post({"type": "candleSnapshot", "req": {"coin": perp_name(ticker), "interval": "4h",
                                                        "startTime": now - 900 * 86_400_000, "endTime": now}})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows), encoding="utf-8")
    return parse_candles(rows)


def load_dataset(universe: list[str], refresh: bool = False) -> dict:
    return {"marks": {t: perp_marks(t, refresh) for t in universe},
            "bars": {t: data.bars(t)[["open", "close"]] for t in universe}}


def _at(marks: pd.Series, day: pd.Timestamp, hour: int) -> float | None:
    ts = pd.Timestamp(day.year, day.month, day.day, hour, tz="UTC")
    v = marks.get(ts)
    return float(v) if v is not None and v > 0 else None


def name_sessions(marks: pd.Series, bars: pd.DataFrame) -> pd.DataFrame:
    """One row per session d with a perp signal: signal, cash gap, open-to-close and open-to-next-open returns."""
    days = bars.index
    rows = []
    for i in range(1, len(days)):
        d, prev = days[i], days[i - 1]
        ref, sig = _at(marks, prev, REFERENCE_HOUR_UTC), _at(marks, d, SIGNAL_HOUR_UTC)
        if ref is None or sig is None:
            continue
        o, c, pc = (float(bars["open"].iloc[i]), float(bars["close"].iloc[i]), float(bars["close"].iloc[i - 1]))
        nxt = float(bars["open"].iloc[i + 1]) if i + 1 < len(days) else np.nan
        rows.append({"date": pd.Timestamp(d.date()), "signal": sig / ref - 1, "gap": o / pc - 1, "day": c / o - 1, "next_open": nxt / o - 1})
    return pd.DataFrame(rows).set_index("date") if rows else pd.DataFrame(
        columns=["signal", "gap", "day", "next_open"])


def panel(ds: dict, start: str, end: str) -> dict[str, pd.DataFrame]:
    out = {}
    for t, marks in ds["marks"].items():
        frame = name_sessions(marks, ds["bars"][t])
        frame = frame.loc[(frame.index >= pd.Timestamp(start)) & (frame.index <= pd.Timestamp(end))]
        if len(frame):
            out[t] = frame
    return out


def book(sessions: dict[str, pd.DataFrame], direction: str, threshold_bp: float, exit_: str,
         cost_per_side: float) -> pd.Series:
    """Daily return of the equal-weight book over every session any name has a signal (0 when none is active)."""
    sign = 1.0 if direction == "follow" else -1.0
    legs = []
    for frame in sessions.values():
        f = frame.dropna(subset=[exit_])
        active = f[f["signal"].abs() * 1e4 >= threshold_bp]
        legs.append(sign * np.sign(active["signal"]) * active[exit_] - 2 * cost_per_side)
    all_days = sorted(set().union(*(f.index for f in sessions.values()))) if sessions else []
    if not legs or not any(len(x) for x in legs):
        return pd.Series(0.0, index=pd.Index(all_days))
    per_day = pd.concat(legs).groupby(level=0).mean()
    return per_day.reindex(all_days, fill_value=0.0)


def stats(daily: pd.Series) -> dict:
    n = len(daily)
    active = int((daily != 0).sum())
    if n < 2 or daily.std() == 0:
        return {"sessions": n, "active_sessions": active, "mean_bps": 0.0, "sharpe": 0.0, "t_stat": 0.0,
                "hit_rate": 0.0, "cagr": 0.0, "max_dd": 0.0}
    mean, sd = float(daily.mean()), float(daily.std())
    cum = (1 + daily).cumprod()
    on = daily[daily != 0]
    return {
        "sessions": n,
        "active_sessions": active,
        "mean_bps": round(float(on.mean()) * 1e4, 2) if len(on) else 0.0,
        "sharpe": round(mean / sd * math.sqrt(SESSIONS_PER_YEAR), 3),
        "t_stat": round(mean / sd * math.sqrt(n), 3),
        "hit_rate": round(float((on > 0).mean()), 3) if len(on) else 0.0,
        "cagr": round(float(cum.iloc[-1]) ** (SESSIONS_PER_YEAR / n) - 1, 4),
        "max_dd": round(float((cum / cum.cummax() - 1).min()), 4),
    }


def gap_accuracy(sessions: dict[str, pd.DataFrame]) -> dict:
    """How well the overnight signal calls the cash open gap, by signal size (the scanner's hit-rate source)."""
    if not sessions:
        return {"samples": 0}
    allrows = pd.concat(sessions.values())
    hit = np.sign(allrows["signal"]) == np.sign(allrows["gap"])
    size = allrows["signal"].abs() * 1e4
    tiers = {}
    for lo, hi, name in TIERS:
        m = (size >= lo) & (size < hi)
        tiers[name] = {"samples": int(m.sum()), "hit_rate_pct": round(float(hit[m].mean()) * 100, 1) if m.any() else None}
    return {
        "samples": len(allrows),
        "names": len(sessions),
        "correlation": round(float(allrows["signal"].corr(allrows["gap"])), 3),
        "hit_rate_pct": round(float(hit.mean()) * 100, 1),
        "mae_bp": round(float((allrows["signal"] - allrows["gap"]).abs().mean()) * 1e4, 1),
        "tiers": tiers,
    }


def _grid(cfg: dict):
    for direction in cfg["grid"]["direction"]:
        for threshold in cfg["grid"]["threshold_bp"]:
            for exit_ in cfg["grid"]["exit"]:
                yield {"direction": direction, "threshold_bp": threshold, "exit": exit_}


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    ds = ds or load_dataset(cfg["universe"])
    sessions = panel(ds, *cfg["dev"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["dev"])
    grid, trial_rows = [], []
    for rule in _grid(cfg):
        s = stats(book(sessions, rule["direction"], rule["threshold_bp"], rule["exit"], cfg["cost_per_side"]))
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
    rule = f"{selected['direction']} >= {selected['threshold_bp']} bp, exit {selected['exit']}"
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}, {len(sessions)} names): best of {len(grid)} rules is "
              f"{rule}: Sharpe {selected['sharpe']}, t {selected['t_stat']}, {selected['active_sessions']} active "
              f"sessions, {selected['mean_bps']} bp net per active session, CAGR {selected['cagr'] * 100:.2f}% vs "
              f"T-bill {tbill * 100:.2f}%. "
              + ("Develop bar MET; the holdout needs its research-review first." if cleared else
                 "Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few sessions); holdout refused."))
    return {
        "experiment": EXPERIMENT,
        "study": STUDY,
        "developed_at": at,
        "sample": {"dev": {"names": sorted(sessions), "name_sessions": int(sum(len(f) for f in sessions.values()))}},
        "gap_accuracy": {"window": cfg["dev"], **gap_accuracy(sessions)},
        "rules": {"grid": grid, "selected": selected, "cleared_develop_bar": cleared, "tbill": tbill},
        "summary": {"verdict_reason": reason},
        "verdict": "in-progress" if cleared else "develop bar",
        "holdout": None,
    }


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
    sessions = panel(ds, *cfg["holdout"])
    s = stats(book(sessions, sel["direction"], sel["threshold_bp"], sel["exit"], cfg["cost_per_side"]))
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["holdout"])
    passed = s["t_stat"] >= HOLDOUT_T and s["cagr"] - tbill >= cfg["min_excess_over_cash"]
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "selected": s, "tbill": tbill,
                      "contaminated": bool(force), "looks": len(res.get("previous_holdouts") or []) + 1}
    res["verdict"] = "PASS" if passed else "FAIL"
    res["summary"]["verdict_reason"] = (
        f"Holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): {sel['direction']} >= {sel['threshold_bp']} bp, exit "
        f"{sel['exit']}: Sharpe {s['sharpe']}, t {s['t_stat']}, {s['active_sessions']} active sessions, CAGR "
        f"{s['cagr'] * 100:.2f}% vs T-bill {tbill * 100:.2f}%; verdict {res['verdict']}.")
    return res


def write_markdown(res: dict, path: Path) -> None:
    acc = res.get("gap_accuracy") or {}
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             "## Does the overnight perp call the open? (dev window, not a trial)", "",
             f"{acc.get('samples', 0)} name-sessions over {acc.get('names', 0)} names: correlation with the cash "
             f"open gap {acc.get('correlation')}, sign hit rate {acc.get('hit_rate_pct')}%, mean absolute miss "
             f"{acc.get('mae_bp')} bp.", "", "| Signal size | Samples | Sign hit rate |", "|---|---|---|"]
    for name, t in (acc.get("tiers") or {}).items():
        lines.append(f"| {name} | {t['samples']} | {t['hit_rate_pct']}% |")
    lines += ["", "## Development grid (stressed costs, 10 bp/side)", "",
              "| Direction | Threshold (bp) | Exit | Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for g in res["rules"]["grid"]:
        lines.append(f"| {g['direction']} | {g['threshold_bp']} | {g['exit']} | {g['active_sessions']} | "
                     f"{g['mean_bps']} | {g['sharpe']} | {g['t_stat']} | {g['hit_rate']} | {g['cagr'] * 100:.2f}% | "
                     f"{g['max_dd'] * 100:.2f}% |")
    if res.get("holdout"):
        h = res["holdout"]["selected"]
        lines += ["", "## Holdout", "", f"Evaluated {res['holdout']['at']}: {res['verdict']}. Sharpe {h['sharpe']}, "
                  f"t {h['t_stat']}, {h['active_sessions']} active sessions, {h['mean_bps']} bp net per active session."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.overnight_perp_lead")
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
