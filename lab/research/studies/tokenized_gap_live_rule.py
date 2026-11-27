"""Study for queue row 83: the live tokenized-gap rule, tested as it trades (#2723).

Pre-registered in ``lab/experiments/tokenized-gap-live-rule.toml`` (2026-11-14); its notes hold the rule. For session
d: gap = the last pre-market trade before 09:30 ET over the prior close; names with |gap| >= 40 bp are followed,
largest first, three at 1/3 of sleeve capital, entered and exited at the 10:00-10:09 ET 1-minute VWAP, with a 3% stop
on regular-session 1-minute closes and the flip_day skip on the sleeve's own position. Prices are Alpaca SIP 1-minute
and daily bars (extended hours, adjustment "all"), downloaded per window and never past its end.

Usage:
    python -m lab.research.studies.tokenized_gap_live_rule             # development window (records the 1 trial)
    python -m lab.research.studies.tokenized_gap_live_rule --holdout   # the one forward look, on or after look_after
"""
from __future__ import annotations

import argparse
import json
import math
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timezone

import numpy as np
import pandas as pd

from lab.data import loaders as data
from lab.research import cash_hurdle, metrics, registry
from lab.research.studies import overnight_perp_lead as opl

EXPERIMENT = "tokenized-gap-live-rule"
STUDY = "tokenized_gap_live_rule"
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/bars"
NY = "America/New_York"
CALENDAR = "SPY"
LEAD_DAYS = 10  # calendar days fetched before a window's start, for its first session's prior close
PRE_OPEN = (time(4, 0), time(9, 29))
REGULAR = (time(9, 30), time(15, 59))
KILL = -0.20  # the live sleeve's latched kill: a diagnostic here, never applied


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = dict(exp.fixed)
    h, m = (int(x) for x in f["entry_window_et"][0].split(":"))
    h2, m2 = (int(x) for x in f["entry_window_et"][1].split(":"))
    return {
        "dev": list(exp.dev), "holdout": list(exp.holdout), "universe": list(exp.universe),
        "threshold": float(f["threshold_bp"]) / 1e4, "max_names": int(f["max_names"]),
        "weight": float(f["name_weight"]), "stop": float(f["stop"]),
        "entry_window": (time(h, m), time(h2, m2)),
        "cost_per_side": float(f["cost_bps"]) * float(f["cost_stress"]) / 1e4,
        "min_excess_over_cash": float(f["min_excess_over_cash"]),
        "min_active_sessions": int(f["min_active_sessions"]),
        "develop_t": float(f["develop_t"]), "holdout_t": float(f["holdout_t"]),
        "look_after": date.fromisoformat(f["look_after"]),
        "deflation_family": list(f["deflation_family"]),
        "deflation_annualisation": dict(f["deflation_annualisation"]),
        "config": {k: f[k] for k in ("direction", "threshold_bp", "max_names", "name_weight", "entry_window_et",
                                     "stop", "flip_day_skip")},
    }


# --- data -------------------------------------------------------------------------------------------------------

def _fetch(symbol: str, timeframe: str, start: str, end: str) -> list[dict]:
    from lab.trading import safety
    key, secret = safety.market_data_keys()
    rows, token = [], None
    while True:
        q = {"symbols": symbol, "timeframe": timeframe, "start": start, "end": end, "feed": "sip",
             "adjustment": "all", "limit": 10000, **({"page_token": token} if token else {})}
        req = urllib.request.Request(f"{ALPACA_BARS}?{urllib.parse.urlencode(q)}",
                                     headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.load(resp)
        rows += (body.get("bars") or {}).get(symbol, [])
        token = body.get("next_page_token")
        if not token:
            return rows


def parse_minutes(rows: list[dict]) -> pd.DataFrame:
    """Alpaca 1-minute bars to a frame indexed by each bar's start in New York time, 04:00-15:59 only."""
    if not rows:
        return pd.DataFrame(columns=["c", "v", "vw"], index=pd.DatetimeIndex([], tz=NY))
    idx = pd.to_datetime([r["t"] for r in rows], utc=True).tz_convert(NY)
    f = pd.DataFrame({"c": [float(r["c"]) for r in rows], "v": [float(r.get("v") or 0) for r in rows],
                      "vw": [float(r.get("vw") or r["c"]) for r in rows]}, index=idx).sort_index()
    t = f.index.time
    return f[(t >= PRE_OPEN[0]) & (t <= REGULAR[1])]


def parse_daily(rows: list[dict]) -> pd.Series:
    """Alpaca daily bars to the regular-session close by session date."""
    if not rows:
        return pd.Series(dtype=float)
    days = pd.to_datetime([r["t"] for r in rows], utc=True).tz_convert(NY).normalize().tz_localize(None)
    return pd.Series([float(r["c"]) for r in rows], index=days).sort_index()


def _bounds(start: str, end: str) -> tuple[str, str]:
    """The download bounds of a window: LEAD_DAYS before its start to its last session's 16:00 ET, never later."""
    lo = pd.Timestamp(start, tz=NY) - pd.Timedelta(days=LEAD_DAYS)
    hi = pd.Timestamp(f"{end} 16:00", tz=NY)
    return lo.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), hi.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def load_window(symbol: str, start: str, end: str, refresh: bool = False) -> tuple[pd.DataFrame, pd.Series]:
    """(1-minute frame, daily closes) of ``symbol`` for one window, cached per window under data/cache."""
    lo, hi = _bounds(start, end)
    paths = {tf: data.CACHE / f"alpaca-sip-{tf}-{symbol}-{start}-{end}.json" for tf in ("1Min", "1Day")}
    raw = {}
    for tf, path in paths.items():
        if path.exists() and not refresh:
            raw[tf] = json.loads(path.read_text(encoding="utf-8"))
        else:
            raw[tf] = _fetch(symbol, tf, lo, hi)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw[tf]), encoding="utf-8")
    return parse_minutes(raw["1Min"]), parse_daily(raw["1Day"])


def load_dataset(universe: list[str], start: str, end: str, refresh: bool = False) -> dict:
    ds = {"minutes": {}, "closes": {}}
    for sym in dict.fromkeys([CALENDAR, *universe]):
        ds["minutes"][sym], ds["closes"][sym] = load_window(sym, start, end, refresh)
    return ds


# --- the rule ---------------------------------------------------------------------------------------------------

def name_days(minutes: pd.DataFrame, entry_window: tuple[time, time]) -> dict:
    """Per session date: the pre-market mark, the entry-window VWAP and the regular-session closes after it."""
    out = {}
    if minutes.empty:
        return out
    for day, f in minutes.groupby(minutes.index.date):
        t = f.index.time
        pre = f[(t >= PRE_OPEN[0]) & (t <= PRE_OPEN[1])]
        win = f[(t >= entry_window[0]) & (t <= entry_window[1])]
        reg = f[(t >= REGULAR[0]) & (t <= REGULAR[1])]
        vol = float(win["v"].sum())
        vwap = float((win["vw"] * win["v"]).sum() / vol) if vol > 0 else None
        out[pd.Timestamp(day)] = {
            "mark": float(pre["c"].iloc[-1]) if len(pre) else None,
            "vwap": vwap,
            "after": reg[reg.index.time > entry_window[1]]["c"],   # stop checks on the entry day
            "before": reg[reg.index.time < entry_window[0]]["c"],  # stop checks on the exit day, before its window
        }
    return out


def _stop_hit(closes: pd.Series, side: int, level: float) -> float | None:
    hit = closes[closes <= level] if side > 0 else closes[closes >= level]
    return float(hit.iloc[0]) if len(hit) else None


def simulate(ds: dict, start: str, end: str, cfg: dict) -> dict:
    """The sleeve's daily return on its capital over the window's sessions, and the diagnostics."""
    cal = ds["closes"][CALENDAR].index
    sessions = [d for d in cal if pd.Timestamp(start) <= d <= pd.Timestamp(end)]
    prev_of = {cal[i]: cal[i - 1] for i in range(1, len(cal))}
    days = {s: name_days(ds["minutes"][s], cfg["entry_window"]) for s in cfg["universe"]}
    closes = {s: ds["closes"][s] for s in cfg["universe"]}
    w, c, thr = cfg["weight"], cfg["cost_per_side"], cfg["threshold"]
    held: dict[str, dict] = {}  # name -> {"side", "entry"}: what the sleeve holds going into a session's window
    daily = pd.Series(0.0, index=pd.DatetimeIndex(sessions))
    diag = {"candidate_sessions": 0, "flip_day": 0, "stops": 0, "no_vwap": 0, "legs": 0, "gross": 0.0,
            "names_per_active_session": []}

    def price(sym, d):
        x = days[sym].get(d) or {}
        return x.get("vwap")

    for k, d in enumerate(sessions):
        last = k == len(sessions) - 1
        cands = []
        if not last and d in prev_of:
            for sym in cfg["universe"]:
                ref = closes[sym].get(prev_of[d])
                mark = (days[sym].get(d) or {}).get("mark")
                if ref and mark and abs(mark / ref - 1) >= thr:
                    cands.append((sym, int(np.sign(mark / ref - 1)), abs(mark / ref - 1)))
        diag["candidate_sessions"] += bool(cands)
        kept = []
        for sym, side, g in cands:
            if sym in held and held[sym]["side"] != side:
                diag["flip_day"] += 1
                continue
            kept.append((sym, side, g))
        kept.sort(key=lambda x: (-x[2], x[0]))
        targets = {}
        for sym, side, _ in kept[:cfg["max_names"]]:
            if price(sym, d) is None:
                diag["no_vwap"] += 1
            else:
                targets[sym] = side
        turnover = 0.0
        for sym in list(held):
            if targets.get(sym) != held[sym]["side"]:
                turnover += w
                held.pop(sym)
        for sym, side in targets.items():
            if sym not in held:
                turnover += w
                held[sym] = {"side": side, "entry": price(sym, d)}
        ret = -c * turnover
        if held:
            diag["names_per_active_session"].append(len(held))
        nxt = sessions[k + 1] if not last else None
        for sym in list(held):
            p = held[sym]
            side, p0 = p["side"], price(sym, d)  # every name held after the rebalance is a target, so it has a VWAP
            level = p["entry"] * (1 - side * cfg["stop"])
            today, nday = days[sym].get(d) or {}, days[sym].get(nxt) or {}
            hit = _stop_hit(today.get("after", pd.Series(dtype=float)), side, level)
            if hit is None and nxt is not None:
                hit = _stop_hit(nday.get("before", pd.Series(dtype=float)), side, level)
            if hit is not None:
                leg = side * (hit / p0 - 1)
                ret += w * leg - c * w
                diag["stops"] += 1
                held.pop(sym)
            else:
                p1 = nday.get("vwap") or p0
                leg = side * (p1 / p0 - 1)
                ret += w * leg
            diag["legs"] += 1
            diag["gross"] += w * leg
        daily.loc[d] = ret
        if last:  # the window ends: whatever is held was closed at this session's window (costed above)
            held.clear()
    n = diag.pop("names_per_active_session")
    diag["mean_names_held"] = round(float(np.mean(n)), 2) if n else 0.0
    diag["gross_bp_per_leg"] = round(diag.pop("gross") / w / diag["legs"] * 1e4, 2) if diag["legs"] else 0.0
    nav = (1 + daily).cumprod()
    dd = nav / nav.cummax() - 1
    below = dd[dd <= KILL]
    diag["kill_would_latch_on"] = str(below.index[0].date()) if len(below) else None
    return {"daily": daily, "diagnostics": diag}


# --- statistics and the gate ------------------------------------------------------------------------------------

def family_srs(cfg: dict) -> list[float]:
    """Per-period Sharpes of this experiment's and its deflation family's distinct trials (the toml's notes)."""
    rows = registry.family_rows(EXPERIMENT, cfg["deflation_family"])
    ann = cfg["deflation_annualisation"]
    out = []
    for row in rows:
        if row.get("sr_per_period") is not None:
            out.append(float(row["sr_per_period"]))
        else:
            out.append(float(row["sharpe"]) / math.sqrt(ann[row["experiment"]]))
    return out


def _sr_per_period(daily: pd.Series) -> float | None:
    sd = float(daily.std())
    return round(float(daily.mean()) / sd, 6) if len(daily) > 1 and sd > 0 else None


def summary_line(s: dict, tbill: float | None) -> str:
    return (f"Sharpe {s['sharpe']}, t {s['t_stat']}, {s['active_sessions']} active sessions, {s['mean_bps']} bp net "
            f"per active session, CAGR {s['cagr'] * 100:.2f}% vs T-bill {(tbill or 0) * 100:.2f}%, "
            f"max DD {s['max_dd'] * 100:.2f}%")


def develop(cfg: dict, ds: dict | None = None) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    provenance = registry.provenance_start()
    ds = ds or load_dataset(cfg["universe"], *cfg["dev"])
    sim = simulate(ds, *cfg["dev"], cfg)
    s = opl.stats(sim["daily"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["dev"])
    row = {"experiment": EXPERIMENT, "at": at, "kind": "alpha_study", "config": cfg["config"],
           "start": cfg["dev"][0], "end": cfg["dev"][1], "events": s["active_sessions"], "sharpe": s["sharpe"],
           "t_stat": s["t_stat"], "annual_pct": round(s["cagr"] * 100, 2), "max_drawdown": s["max_dd"],
           "sr_per_period": _sr_per_period(sim["daily"])}
    registry.append_trials([row], registry.input_fingerprint({"dataset": ds}, through=cfg["dev"][1]), provenance,
                           path=TRIALS)
    srs = family_srs(cfg)
    dsr = float(metrics.dsr(sim["daily"], srs))
    min_dsr = registry.DEFAULT_PROMOTION["min_dsr"]
    checks = {"t": s["t_stat"] >= cfg["develop_t"],
              "excess": tbill is not None and s["cagr"] - tbill >= cfg["min_excess_over_cash"],
              "sessions": s["active_sessions"] >= cfg["min_active_sessions"], "dsr": dsr >= min_dsr}
    cleared = all(checks.values())
    reason = (f"Dev window ({cfg['dev'][0]}..{cfg['dev'][1]}), the live rule, 1 trial: {summary_line(s, tbill)}; "
              f"dev DSR {dsr:.3f} vs {min_dsr} over {len(srs)} family trials. "
              + ("Develop bar MET; the forward holdout is looked at once on or after "
                 f"{cfg['look_after']}, after its research-review." if cleared else
                 "Develop bar NOT MET (" + ", ".join(k for k, v in checks.items() if not v) + "); holdout refused."))
    return {"experiment": EXPERIMENT, "study": STUDY, "developed_at": at,
            "sample": {"dev": {"names": sorted(cfg["universe"]), **sim["diagnostics"]}},
            "rules": {"selected": {**cfg["config"], **s, "dev_dsr": round(dsr, 4)}, "cleared_develop_bar": cleared,
                      "checks": checks, "tbill": tbill, "family_trials": len(srs)},
            "summary": {"verdict_reason": reason}, "verdict": "in-progress" if cleared else "no edge",
            "holdout_look_from": str(cfg["look_after"]), "holdout": None}


def holdout(res: dict, cfg: dict, force: bool, ds: dict | None = None, today: date | None = None) -> dict:
    if not (res.get("rules") or {}).get("cleared_develop_bar"):
        raise SystemExit(f"{EXPERIMENT}: below the develop bar; the holdout is never looked at")
    if res.get("holdout") and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated; re-running needs --force and is "
                         "recorded as contaminated")
    early = (today or date.today()) < cfg["look_after"]
    if early and not force:
        raise SystemExit(f"{EXPERIMENT}: the forward holdout is looked at on or after {cfg['look_after']}")
    review = registry.holdout_review(EXPERIMENT)
    if res.get("holdout"):
        res.setdefault("previous_holdouts", []).append(res["holdout"])
    ds = ds or load_dataset(cfg["universe"], *cfg["holdout"])
    sim = simulate(ds, *cfg["holdout"], cfg)
    s = opl.stats(sim["daily"])
    tbill, _ = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg["holdout"])
    contaminated = bool(force)
    passed = (not contaminated and s["t_stat"] >= cfg["holdout_t"] and tbill is not None
              and s["cagr"] - tbill >= cfg["min_excess_over_cash"] and s["active_sessions"] >= cfg["min_active_sessions"])
    line = f"holdout ({cfg['holdout'][0]}..{cfg['holdout'][1]}): {summary_line(s, tbill)}"
    res["holdout"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "review": review,
                      "selected": {**s, "summary_line": line}, "tbill": tbill, "diagnostics": sim["diagnostics"],
                      "early_look": early, "contaminated": contaminated,
                      "looks": len(res.get("previous_holdouts") or []) + 1}
    res["contaminated"] = contaminated or bool(res.get("contaminated"))
    res["verdict"] = "edge" if passed else "no edge"
    res["summary"]["verdict_reason"] = f"{line}; verdict {'PASS' if passed else 'FAIL'}."
    return res


def write_markdown(res: dict, path) -> None:
    d, sel = res["sample"]["dev"], res["rules"]["selected"]
    lines = [f"# {EXPERIMENT}", "", res["summary"]["verdict_reason"], "",
             "## Development (10 bp/side stressed, sleeve capital)", "",
             "| Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD | DSR |", "|---|---|---|---|---|---|---|---|",
             f"| {sel['active_sessions']} | {sel['mean_bps']} | {sel['sharpe']} | {sel['t_stat']} | {sel['hit_rate']} | "
             f"{sel['cagr'] * 100:.2f}% | {sel['max_dd'] * 100:.2f}% | {sel['dev_dsr']} |", "",
             f"Diagnostics (dev, not trials): {d['candidate_sessions']} sessions with a candidate, {d['legs']} legs, "
             f"{d['gross_bp_per_leg']} bp gross per leg before costs, {d['stops']} stops, {d['flip_day']} flip_day "
             f"skips, {d['no_vwap']} names without an entry VWAP, {d['mean_names_held']} names held on average; the "
             f"-20% kill would have latched on {d['kill_would_latch_on'] or 'no session'}."]
    if res.get("holdout"):
        h = res["holdout"]
        lines += ["", "## Holdout", "", f"Evaluated {h['at']} (review {h['review']}): {h['selected']['summary_line']}."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m lab.research.studies.tokenized_gap_live_rule")
    ap.add_argument("--holdout", action="store_true", help="the one forward look, on or after fixed.look_after")
    ap.add_argument("--force", action="store_true", help="re-run or an early look (recorded as contaminated)")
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
