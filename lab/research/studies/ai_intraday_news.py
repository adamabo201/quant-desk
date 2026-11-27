"""The pre-registered reading of the AI same-day news scorecard (W6a, ``lab/experiments/ai-intraday-news.toml``).

A forward study: this module runs no backtest, reads no prices and never touches ``results/trials.jsonl``. ``reading``
applies the toml's ``[fixed.scorecard]`` bars to the scorecard's statistics. The scorecard itself (scoring the W6c
trader's closed same-day ideas and their two baselines from fills) is a later slice that calls it once at each scoring
and freezes the first reading taken at the look.

Until 400 ideas over at least 50 sessions are scored the reading is ``insufficient``: at +20 bp per idea and a 200 bp
per-idea standard deviation, t = 2 needs (2 x 200 / 20)^2 = 400 ideas (``ideas_needed``). The states are deliberately
not ``registry.STUDY_VERDICT`` words, so the leaderboard never reads this record as PASS.
"""
from __future__ import annotations

import math
import tomllib
from pathlib import Path

from lab.paths import EXPERIMENTS

EXPERIMENT = 'ai-intraday-news'
SPEC = EXPERIMENTS / f'{EXPERIMENT}.toml'
STATES = ('insufficient', 'promising', 'stop')
BASELINES = ('chase-the-tape', 'spy-open-momentum')


def bars(path: Path = SPEC) -> dict:
    """The pre-registered scorecard bars (``[fixed.scorecard]``)."""
    return tomllib.loads(Path(path).read_text())['fixed']['scorecard']


def ideas_needed(mean_bp: float, sd_bp: float, t: float) -> int:
    """Ideas needed for a mean of ``mean_bp`` to reach ``t`` when one idea's net return has sd ``sd_bp``."""
    return math.ceil((t * sd_bp / mean_bp) ** 2 - 1e-9)


def _f(x) -> float:
    """A statistic as a float; None, a bool, an infinity or anything non-numeric is NaN (missing)."""
    ok = isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return float(x) if ok else math.nan


def reading(n: int, sessions: int, mean_bp: float, t: float, paired: dict, killed: bool = False,
            bar: dict | None = None) -> tuple[str, list[str]]:
    """(state, reasons) of the scorecard: ``n`` scored ideas over ``sessions`` New York sessions, their mean net return
    ``mean_bp`` (bp of entry notional) with date-clustered ``t``, ``paired`` ``{baseline: (mean_diff_bp, t)}`` of the
    idea's net minus each baseline's net, and whether the -15% kill has latched. A missing or non-finite statistic never
    reads as promising, and the early stop needs a finite negative mean and t."""
    b = bar or bars()
    mean_bp, t = _f(mean_bp), _f(t)
    if killed:
        return 'stop', [f"the {b['kill_drawdown']:.0%} sleeve kill latched"]
    if n >= b['early_stop_min_ideas'] and mean_bp < 0 and t <= b['early_stop_t']:
        return 'stop', [f"early stop: {n} ideas, mean {mean_bp:+.1f} bp, t {t:.2f} <= {b['early_stop_t']}"]
    if n < b['min_ideas'] or sessions < b['min_sessions']:
        return 'insufficient', [f"{n} of {b['min_ideas']} scored ideas over {sessions} of {b['min_sessions']} sessions"]
    fails = []
    if not (mean_bp >= b['promising_mean_bp'] and t >= b['promising_t']):
        fails.append(f"mean {mean_bp:+.1f} bp, t {t:.2f} vs >= {b['promising_mean_bp']:+.0f} bp at t >= {b['promising_t']}")
    for name in BASELINES:
        diff, diff_t = map(_f, (paired or {}).get(name) or (None, None))
        if not (diff > 0 and diff_t >= b['baseline_paired_t']):
            fails.append(f"vs {name}: paired {diff:+.1f} bp, t {diff_t:.2f} vs > 0 at t >= {b['baseline_paired_t']}")
    if fails:
        return 'stop', ['the look at 400 is not promising'] + fails
    return 'promising', [f"{n} ideas over {sessions} sessions: mean {mean_bp:+.1f} bp, t {t:.2f}, beats both baselines"]


if __name__ == '__main__':
    b = bars()
    print(f"{EXPERIMENT}: forward study, reading 'insufficient' until {b['min_ideas']} ideas over {b['min_sessions']} "
          f"sessions; promising at >= {b['promising_mean_bp']:+.0f} bp with t >= {b['promising_t']} and beating "
          f"{' and '.join(BASELINES)}. No scorecard yet: the W6c trader books the first same-day idea.")
