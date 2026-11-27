"""Experiment registry: the lightweight replacement for frozen protocols.

An experiment (``lab/experiments/<name>.toml``) states a hypothesis, universe,
cost model, a development window and a holdout window. The discipline is:

1. ``develop``: every parameter combination tried on the development window is
   appended to ``results/trials.jsonl`` (append-only). A re-run whose inputs changed
   (new data, code or window) adds trials; Deflated Sharpe accounts for the retained
   trial count and Sharpe distribution. A re-run on identical inputs does not
   count (user decision, 2026-09-27, #122; see ``distinct_trials``): a row without
   input fingerprints always counts, unless it is an explicitly evidenced historical
   reproduction (``EVIDENCED_REPRODUCTIONS``: #214's numpy controls); a fingerprinted
   row is skipped only when its config, window, every input fingerprint and its
   statistics match an earlier row. The row stays in the file; only the count skips
   it. The fingerprint contract is #250 (prospective reproduction mode); ``append_trials`` stamps it (#1939).
2. The best development configuration is selected mechanically (highest net
   Sharpe after stressed costs).
3. ``holdout``: that one configuration is evaluated once on data it never saw.
   A second look is refused unless forced, and a forced look is recorded. For perps, a
   holdout window with days on which a symbol has no funding print (priced at the base
   funding rate) is refused unless forced too, and a forced look records ``funding_gap``
   (#473); ``develop`` records the same flag for its window as ``dev_funding_gap``. A row not yet looked at that is
   below its develop bar, or whose results file already holds a verdict, is refused its look, forced or not
   (``holdout_refusal``, #3621, #3608).
4. ``verdict``: PASS only if the development DSR and the holdout both clear the
   experiment's promotion bar. PASS strategies become eligible for automated
   paper trading; nothing else does. An experiment whose selected development DSR is
   below that bar stops there, its holdout unrun: the leaderboard shows FAIL (reason
   ``develop bar``), derived from the saved state, which stays as it is (``board_verdict``, #360). A toml
   registered on or after ``ADR_0042_FROM`` may add two develop bars (``DEV_REPORT_BARS``, ADR 0042 B, #3586).

Perps (``instrument = "perp"``, #624): a strategy that names a ``funding_signal`` parameter receives each coin's
funding lagged by one day (``lagged_funding``: on row t, the mean of the complete UTC days t-7 .. t-1, so at the
row's 00:00 UTC t+1 decision its newest print is about 32 hours old), read from the source that prices the
backtest's funding. A ``[funding_stress]`` table stresses the funding the stressed-cost runs book, never more mildly
than ``backtest.FUNDING_STRESS``. Both are off unless asked for, and then nothing changes.

Kalshi experiments (``kind = "kalshi_study"``) are prediction-market studies run by their own
module (``python -m lab.research.studies.<study>``) under the same rules: every rule tried is appended to
``results/trials.jsonl`` and the holdout is looked at once. Their verdict lives in
``results/<study>.json`` and shows on the leaderboard; they never trade on Alpaca.
"""
from __future__ import annotations

import hashlib
import inspect
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.trading import exits
from lab.research import backtest, baselines, lookahead, metrics, robustness
from lab.data import loaders as data
from lab.paths import LAB
from lab.strategies.library import EXECUTION, STRATEGIES

EXPERIMENTS = LAB / 'experiments'
RESULTS = LAB / 'results'
TRIALS = RESULTS / 'trials.jsonl'
EQUAL_WEIGHT = 'EW'  # benchmark name for the equal-weight experiment universe


def _research_output(path: str) -> bool:
    # These generated artifacts are inputs/results, not executable/config source.
    # In particular, a new .py or .toml under results must still prevent pinning.
    p = Path(path)
    return (p.parts[:2] == ('lab', 'results')
            and p.suffix in {'.json', '.jsonl', '.csv', '.md', '.png'})


def _checkout_provenance() -> tuple[str | None, str]:
    """Best-effort clean checkout identity; never substitute a deployment SHA.

    Count staged, unstaged and untracked files, except known generated research
    outputs. Ignored caches/logs do not affect the executable source identity.
    ``--no-optional-locks``: these reads never take ``index.lock``, so a timed-out
    call cannot leave a stale lock that breaks the next commit (#3260).
    """
    def git(*args: str) -> str:
        return subprocess.run(['git', '--no-optional-locks', *args], cwd=LAB.parent, check=True,
                              capture_output=True, text=True, timeout=2).stdout.strip()
    try:
        commit = git('rev-parse', '--verify', 'HEAD')
        paths = (git('diff', '--name-only', '--no-renames', '-z', 'HEAD').split('\0')
                 + git('ls-files', '--others', '--exclude-standard', '-z').split('\0'))
        dirty = any(path and not _research_output(path) for path in paths)
        after = git('rev-parse', '--verify', 'HEAD')
    except (OSError, subprocess.SubprocessError):
        return None, 'unavailable'
    if not re.fullmatch(r'[0-9a-f]{40}', commit) or commit != after:
        return None, 'changed'
    return (None, 'dirty') if dirty else (commit, 'pinned')


# A long-lived interpreter must not attribute already-imported code to a newer
# checkout. Fresh research-runner processes can pin; changed sessions cannot.
_LOADED_PROVENANCE = _checkout_provenance()


def _evaluation_provenance(start: tuple[str | None, str]) -> dict:
    end = _checkout_provenance()
    snapshots = (_LOADED_PROVENANCE, start, end)
    status = next((status for _, status in snapshots if status != 'pinned'), 'pinned')
    if status == 'pinned' and len({commit for commit, _ in snapshots}) != 1:
        status = 'changed'
    return {'evaluated_at_commit': start[0] if status == 'pinned' else None,
            'evaluation_provenance': status}

# Spent holdout windows (ADR 0040, #2918, #2933): the acceptance date (2026-11-24), from which ``gate_problems``
# applies ``spent_windows.enforced`` to every toml outside its baseline. None would switch the rule off.
SPENT_WINDOW_RULE_FROM: str | None = '2026-11-24'
# ADR 0042 (accepted 2026-11-24): its gate items bind only tomls whose ``registered`` date is on or after this day
# (``adr_0042_applies``); a toml registered before it, or with no ``registered`` date (the spent-window baseline),
# keeps the gate it was registered under. Item A (#3585): ``develop`` scores the DSR on returns over T-bills
# (``dsr_basis``). Item F (#3589): its PSR uses the dependence-adjusted sample size (``metrics.effective_n``).
# Item C (#3588): a backtest grid of fewer than ``SMALL_GRID`` configurations needs its idea family's N and variance
# (``small_grid_problems``). Each keys on the same function. None would switch them off.
ADR_0042_FROM: str | None = '2026-11-24'
SMALL_GRID = 5

DEFAULT_PROMOTION = {
    'min_dsr': 0.90,               # development: P(skill) after multiple-testing deflation
    'min_holdout_sharpe': 0.40,    # holdout, stressed costs
    'min_holdout_t': 1.0,          # holdout HAC t-stat of mean daily return
    'max_holdout_dd': -0.35,
    'min_holdout_days': 250,
    'min_holdout_alpha_t': 1.0,    # must add something beyond benchmark beta
}
# ADR 0042 B (#3586): two optional develop bars, with no default, that a backtest toml registered on or after
# ``ADR_0042_FROM`` may set in [promotion] (``gate_problems``), each a finite number >= 0. ``dev_bar_check`` reads them
# from the blocks ``develop`` saves: the selected trial's stressed CAGR less ``dev_excess`` ``rf_mean`` (the mean
# 13-week T-bill yield over its dev days), a yearly return (0.01 = +1%/yr); and its stressed Sharpe less the
# benchmark's (``dev_stats`` and ``dev_benchmark``, both ``metrics.summary`` on raw returns over the dev window).
# The cash basis is a compounded CAGR less the simple mean of the discount-basis T-bill yield over the strategy's
# return days, as the tomls' notes pre-registered it; it favours the strategy by about rf**2 / 2 (about 0.1%/yr at
# 5% bills). Set the bar with that in mind; the definition is not changed here.
DEV_REPORT_BARS = ('min_dev_excess_over_cash', 'min_dev_sharpe_vs_benchmark')

# Stressed annual borrow rates for short positions (Alpaca easy-to-borrow names cost far
# less; hard-to-borrow names are never shorted live, see lab.trading.live).
BORROW = {'etf': 0.01, 'stock': 0.03}
ETFS = {'SPY', 'QQQ', 'IWM', 'DIA', 'EFA', 'EEM', 'TLT', 'IEF', 'LQD', 'BIL', 'GLD', 'DBC', 'VNQ',
        'SVXY', 'EWA', 'EWC', 'EWG', 'EWJ', 'EWU', 'XLB', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLU',
        'XLV', 'XLY', 'IBIT', 'FBTC', 'ETHA', 'FETH', 'GBTC', 'ETHE', 'BITO'}


@dataclass
class Experiment:
    name: str
    hypothesis: str
    strategy: str
    universe: list[str]
    benchmark: str
    dev: tuple[str, str]
    holdout: tuple[str, str | None]
    cost_bps: float = 3.0
    stress_cost_bps: float = 6.0
    signal_symbols: list[str] = field(default_factory=list)  # data-only inputs (e.g. ^VIX)
    grid: dict = field(default_factory=dict)
    fixed: dict = field(default_factory=dict)
    promotion: dict = field(default_factory=dict)
    live: bool = True  # False for validation-only experiments (e.g. replications of a live rule)
    notes: str = ''
    # Extra benchmarks whose alpha/beta are recorded next to the main one (reporting only).
    report_benchmarks: list[str] = field(default_factory=list)
    # Annual borrow rate on short exposure: {"default": rate, SYMBOL: rate}. Without a
    # default, ETFs pay BORROW['etf'] and single stocks BORROW['stock'] (stressed levels).
    borrow: dict = field(default_factory=dict)
    # {traded symbol: proxy symbol}: before the traded symbol lists, backtests use the
    # proxy's closes (see ``Experiment.prices``). E.g. IBIT before 2024 from BTC/USD.
    proxies: dict = field(default_factory=dict)
    # 'spot' (default; crypto symbols can only be held long) or 'perp': the universe is
    # traded as perpetual futures (both directions, 24/7), paying/earning daily funding.
    instrument: str = 'spot'
    # 'backtest' (Alpaca strategies, run by develop/holdout) or 'kalshi_study' (run by
    # ``python -m lab.research.studies.<study>``, verdict read from ``results/<study>.json``).
    kind: str = 'backtest'
    study: str = ''
    # Family deflation (#623): the DSR also deflates by these experiments' distinct trials (``family_rows``). Each
    # entry names a committed backtest or discovery toml, or is 'campaign:<id>' for the trial rows whose ``campaign``
    # field is <id>. Such a toml must say live = false (``gate_problems``).
    trial_family: list[str] = field(default_factory=list)
    # Explicit-N deflation (#623): {'n_trials': N, 'var_floor': v} for ``metrics.dsr``. Both can only lower the DSR.
    deflation: dict = field(default_factory=dict)
    # Perps funding stress (#624): a ``[funding_stress]`` table (backtest.FUNDING_STRESS's multipliers, each key it
    # names replacing that default; an empty table is the defaults). None, the default, books funding as before.
    funding_stress: dict | None = None
    # Registration date (ADR 0040, #2918): "YYYY-MM-DD", the date the toml is committed. A toml outside the
    # spent-window baseline needs it (``spent_windows.enforced``, on from 2026-11-24).
    registered: str = ''
    # Live execution dynamic properties
    tier: str = ''
    allocation: float = 0.0
    allocation_rule: dict = field(default_factory=dict)

    def funding(self, index: pd.Index) -> pd.DataFrame | None:
        """Daily funding per symbol for perps; a day without a print gets the base rate.

        ``attrs['base_rate_dates']`` lists the days (``YYYY-MM-DD`` of ``index``) on which some symbol had no print
        and was priced at that base rate (#473), from the frame before the fill: an earlier island of prints, such as
        OKX's September 2021 before its archive gap, keeps its rates and is not listed."""
        if self.instrument != 'perp':
            return None
        series = {s: data.funding(s) for s in self.universe}
        prints = pd.DataFrame({s: rates.reindex(index) for s, rates in series.items()}, index=index)
        frame = prints.fillna(3 * data.PERP_BASE_FUNDING)
        frame.attrs['base_rate_dates'] = tuple(str(day.date()) for day in prints.index[prints.isna().any(axis=1)])
        frame.attrs.update(_funding_provenance(series))
        return frame

    def funding_signal(self, index: pd.Index) -> pd.DataFrame | None:
        """The lagged funding signal of the universe on ``index`` (``lagged_funding``, #624), labelled with the
        ``funding_source`` and ``funding_from`` of the series it was computed from, as ``funding`` labels its frame;
        None for spot. develop and holdout read it once, only for a strategy that asks (``wants_funding_signal``), and
        refuse it unless its labels equal the funding frame's (``_same_funding_source``)."""
        if self.instrument != 'perp':
            return None
        series = {s: data.funding(s) for s in self.universe}
        frame = lagged_funding(series, index)
        frame.attrs.update(_funding_provenance(series))
        return frame

    def funding_multipliers(self) -> dict | None:
        """The complete ``[funding_stress]`` multipliers (backtest.funding_stress_multipliers), or None when the toml
        has no such table (off)."""
        return backtest.funding_stress_multipliers(self.funding_stress)

    def borrow_rates(self) -> pd.Series:
        default = self.borrow.get('default')
        return pd.Series({s: float(self.borrow.get(s, default if default is not None else
                                                   BORROW['etf'] if s in ETFS else BORROW['stock']))
                          for s in self.universe})

    @classmethod
    def load(cls, name: str) -> 'Experiment':
        raw = tomllib.loads((EXPERIMENTS / f'{name}.toml').read_text())
        raw['dev'] = tuple(raw['dev'])
        raw['holdout'] = (raw['holdout'][0], raw['holdout'][1] if len(raw['holdout']) > 1 else None)
        raw['promotion'] = {**DEFAULT_PROMOTION, **raw.get('promotion', {})}
        exp = cls(name=name, **{k: v for k, v in raw.items() if k != 'name'})
        problems = gate_problems(exp)
        if problems:  # loaded fail-safe: never live; develop, holdout and reassess refuse it, the board shows ERROR
            exp.live = False
            exp.refused = problems
        return exp

    def configs(self) -> list[dict]:
        keys = sorted(self.grid)
        return [{**self.fixed, **dict(zip(keys, combo))}
                for combo in itertools.product(*(self.grid[k] for k in keys))] or [dict(self.fixed)]

    def prices(self, refresh: bool = False) -> dict[str, pd.DataFrame]:
        extra = [b for b in [self.benchmark] + self.report_benchmarks if b != EQUAL_WEIGHT]
        symbols = self.universe + self.signal_symbols + extra + list(self.proxies.values())
        prices = data.panel(list(dict.fromkeys(symbols)), refresh=refresh)
        return splice_proxies(prices, self.proxies) if self.proxies else prices

    def benchmark_returns(self, prices: dict, symbol: str | None = None) -> pd.Series:
        """Daily returns of a benchmark symbol, or of the equal-weight universe for 'EW'
        (rebalanced daily, no costs; a stock counts from its second listed day)."""
        symbol = symbol or self.benchmark
        close = prices['close']
        if symbol == EQUAL_WEIGHT:
            return close[self.universe].pct_change(fill_method=None).mean(axis=1)
        return close[symbol].pct_change()


def splice_proxies(prices: dict, proxies: dict) -> dict:
    """Extend each traded symbol back in time with its proxy's closes, scaled to meet the
    first real close. Proxy rows get open = high = low = close, so a ``next_open`` trade
    decided at close t fills at close t+1: a full day of delay, more than the real one
    (e.g. a BTC signal at the 00:00 UTC close traded at the 09:30 New York open)."""
    out = {k: v.copy() for k, v in prices.items()}
    for sym, proxy in proxies.items():
        real = out['close'][sym]
        first = real.first_valid_index()
        src = out['close'][proxy]
        if first is None or pd.isna(src.get(first)):
            raise ValueError(f'proxy {proxy} has no price on the first {sym} day {first}')
        before = src.loc[:first].iloc[:-1] * float(real[first] / src[first])
        for f in ('open', 'high', 'low', 'close'):
            out[f].loc[before.index, sym] = before
        out['volume'].loc[before.index, sym] = 0.0
    return out


def _funding_provenance(series: dict[str, pd.Series]) -> dict:
    """``funding_source`` and ``funding_from`` of the per-symbol series ``data.funding`` returned. #415 labels each
    returned series: provenance is bound to those exact bytes, never the mutable process-wide map of whatever was most
    recently served. ``funding_from`` (the last start of an unbroken history, the latest over the symbols) is left out
    when a symbol has no prints."""
    sources = {s: rates.attrs.get('source') for s, rates in series.items()}
    sources = {s: src if src in ('binance', 'okx') else 'unknown' for s, src in sources.items()}
    out = {'funding_source': _funding_source_label(sources)}
    firsts = []
    for rates in series.values():
        days = rates.index
        if len(days):
            breaks = (days[1:] - days[:-1]) > pd.Timedelta(days=1)
            firsts.append(str(days[int(breaks.nonzero()[0][-1]) + 1 if breaks.any() else 0].date()))
    if len(firsts) == len(series) and firsts:
        out['funding_from'] = max(firsts)
    return out


# The lagged funding signal (#624). A perps strategy asks for it by naming a ``funding_signal`` parameter
# (``wants_funding_signal``); it then receives ``Experiment.funding_signal``: per coin, the mean of the day's summed
# funding rate (``data.funding``; positive when longs pay) over the FUNDING_SIGNAL_DAYS UTC days that end
# FUNDING_SIGNAL_LAG day(s) before the row.
#
# Timing. Row t is UTC day t's bar (labelled by its 00:00 UTC open); its target is decided at the bar's close,
# 00:00 UTC t+1, which is also when next_open fills it. Row t reads days t-7 .. t-1: the window ends the UTC day before
# the row's own day, two UTC days before the decision instant's day, so with 8-hourly funding its newest print
# (16:00 UTC t-1) is 32 hours old at the decision. That is one day more than the minimum, and deliberately so: day t's
# prints are stamped before the decision too, but from daily sums alone a day is known to be complete only once the
# next day has a print (``lagged_funding`` never uses a day that may be partial), and at the decision day t has
# prints while day t+1 may not yet. With the extra day, the signal a backtest computes on row t is the one a live run
# would compute at 00:00 UTC t+1 from the prints it had; prints stamped at or after that instant never change it.
FUNDING_SIGNAL_ARG = 'funding_signal'
FUNDING_SIGNAL_DAYS = 7
FUNDING_SIGNAL_LAG = 1


def wants_funding_signal(fn) -> bool:
    """Whether a strategy asks for the lagged funding signal: it names a ``funding_signal`` parameter that can be
    passed by keyword (``**kwargs`` alone is not asking). Every other strategy is called exactly as before."""
    try:
        param = inspect.signature(fn).parameters.get(FUNDING_SIGNAL_ARG)
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)


def lagged_funding(series: dict[str, pd.Series], index: pd.Index) -> pd.DataFrame:
    """The funding signal on ``index`` (one column per symbol of ``series``): the mean daily funding over the
    FUNDING_SIGNAL_DAYS UTC days through the day before each row (see the timing note above).

    Computed on each symbol's own calendar of UTC days, so a price calendar with missing days cannot shorten the
    window. NaN unless every day of the window is a complete day with prints. A day without a print is never priced at
    the base rate here (that is a P&L convention, not information). A day at either end of a run of printed days (a
    symbol's first day, its newest, or a day next to one without prints) is treated as possibly partial and never
    used: its sum may hold only some of the day's prints (a listing at 08:00, a cache read mid-day, an outage). So a
    row whose window reaches the newest day or past it is NaN, not a partial or stale mean. ``series`` holds
    ``data.funding``'s daily sums: unique, increasing, timezone-naive UTC days; ``index`` is UTC days too."""
    idx = pd.DatetimeIndex(index)
    if idx.tz is not None:
        raise ValueError('the signal index must be timezone-naive UTC days')
    if not idx.equals(idx.normalize()):
        raise ValueError('the signal index must be UTC days (midnight timestamps): other rows match no funding day')
    columns = {}
    for symbol, rates in series.items():
        days = pd.DatetimeIndex(rates.index)
        if not len(days):
            columns[symbol] = pd.Series(np.nan, index=idx)
            continue
        if days.tz is not None or not days.equals(days.normalize()) or not days.is_unique \
                or not days.is_monotonic_increasing:
            raise ValueError(f'{symbol}: funding must be daily sums on unique, increasing UTC days')
        daily = pd.Series(rates.to_numpy(dtype=float), index=days).reindex(
            pd.date_range(days[0], days[-1], freq='D'))
        printed = daily.notna()
        complete = printed & printed.shift(1, fill_value=False) & printed.shift(-1, fill_value=False)
        daily = daily.where(complete)  # only days with a printed day on both sides
        mean = daily.rolling(FUNDING_SIGNAL_DAYS, min_periods=FUNDING_SIGNAL_DAYS).mean()
        mean.index = mean.index + pd.Timedelta(days=FUNDING_SIGNAL_LAG)  # known from the next UTC day on
        columns[symbol] = mean.reindex(idx)
    return pd.DataFrame(columns, index=index)


def _same_funding_source(funding, signal) -> None:
    """Refuse (ValueError) a funding signal whose source labels differ from the funding frame that prices the run,
    or that has none: a strategy never reads one venue's funding while paying another's."""
    labels = [{key: getattr(frame, 'attrs', {}).get(key) for key in backtest.FUNDING_LABEL}
              for frame in (funding, signal)]
    if not labels[1]['funding_source'] or labels[0] != labels[1]:
        raise ValueError(f'the funding signal ({labels[1]}) and the funding that prices the run ({labels[0]}) '
                         'come from different sources')


# Tighten-only [promotion] (#516, #623). A toml's [promotion] is merged over DEFAULT_PROMOTION and may only raise its
# bars. Every check in ``verdict`` is ``value >= bar``, so a higher bar shrinks PASS and PASS + INCUBATE alike
# (INCUBATE also needs every other bar, plus INCUBATION's own, which no toml can set). A bar below its default is
# refused unless this allowlist names the experiment and field; ``floor`` is the loosest value allowed. The entries
# are the overrides on develop at #623, audited in git (#516): each is in its toml's first commit, but that commit also
# adds the holdout result, committed minutes after the look on 2026-09-25 (UTC times below), so none is provably
# pre-registered and none has a recorded user decision. They stay so that no verdict changes silently.
# crypto-trend-basket's INCUBATE depends on its entry (holdout max DD -43.3% against the default -35%); that is
# reported on #623 for a decision, not applied here. Adding or widening an entry edits this money path (RISK).
PROMOTION_ALLOWLIST = {
    ('crypto-risk-regime', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 5b72575a 08:44 adds the result of the 08:38 look; FAIL either way'},
    ('crypto-trend', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 4fb38b64 07:10, after the 07:00 look (re-looked 07:18 on a data fix); '
                                 'INCUBATE either way (holdout max DD -34.98%)'},
    ('crypto-trend-basket', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 5b72575a 08:44 adds the result of the 08:38 look; its INCUBATE '
                                 'depends on this override (holdout max DD -43.3%; FAIL at the default -35%)'},
    ('crypto-trend-atr-stop', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 8b9edb78 11:04 adds the result of the 11:01 look; PASS either way'},
    ('crypto-trend-basket-atr-stop', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 8b9edb78 11:04 adds the result of the 11:01 look; PASS either way'},
    ('crypto-trend-ls-etf', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit ad153ebd 12:59 adds the result of the 12:52 look; FAIL either way'},
    ('crypto-trend-ls-perp', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit ad153ebd 12:59 adds the result of the 12:52 look; FAIL either way'},
    ('crypto-xsmom', 'max_holdout_dd'): {
        'floor': -0.45, 'audit': 'first commit 5b72575a 08:44 adds the result of the 08:38 look; FAIL either way'},
    ('pre-fomc', 'min_holdout_days'): {
        'floor': 60, 'audit': 'first commit 9dd3c395 07:16:41, 8 s after the 07:16:33 look (re-looked 07:18 on a data '
                              'fix); FAIL either way'},
}
# The explore promotion route (the owner's decision 2026-09-28, #507; lab/explore/PROTOCOL.md section 4): min_holdout_days
# may drop to 126 only together with min_holdout_alpha_t = inf, so ``verdict`` can return INCUBATE or FAIL but never
# PASS, and with a pinned holdout end, so the one look is on a date fixed in advance (``holdout`` refuses earlier).
EXPLORE_PROMOTION_DAYS = 126
# Discovery tomls (kind 'discovery') and tomls deflated by a trial_family are committed with live = false (#623). A
# separate, risk-reviewed PR that also sets the cap flips one live by naming it here with its decision.
LIVE_APPROVALS: dict[str, str] = {}
CAMPAIGN = 'campaign:'  # a trial_family entry 'campaign:<id>' counts the trial rows whose 'campaign' field is <id>
_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\Z')


def _real(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value)


def _toml_kind(name: str) -> str | None:
    try:
        return tomllib.loads((EXPERIMENTS / f'{name}.toml').read_text()).get('kind', 'backtest')
    except (OSError, ValueError):
        return None


# Pinned holdouts with fewer rows than their min_holdout_days (#3537): committed before ``window_problems`` refused
# such a window, so they can never PASS or INCUBATE (verdict's ``days`` check). The owner keeps their windows and bars
# (2026-11-24); naming them here turns the refusal into a warning (``gate_warnings``). Never add a new entry.
SHORT_HOLDOUT_ALLOWLIST = {
    'crypto-trend-basket-forward-demo-costs': '2026-11-24: 150 calendar days against 250',
    'vol-managed-spy': '2026-11-24: 249 NYSE sessions against 250',
    'vol-managed-efa-replication': '2026-11-24: 249 NYSE sessions against 250',
}


def _iso(value) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def holdout_rows_bound(exp: Experiment) -> int | None:
    """The most rows a pinned holdout can have (``verdict``'s holdout ``days``), None for an open one: every calendar
    day when the panel can hold a crypto row (a crypto symbol, or perps), else the weekdays less the NYSE closures
    ``lab.calendars.nyse`` lists (none outside its years, so the count can only be too high, never too low)."""
    start, end = _iso(exp.holdout[0]), _iso(exp.holdout[1]) if exp.holdout[1] else None
    if start is None or end is None or end < start:
        return None
    days = pd.date_range(start, end, freq='D')
    symbols = [*exp.universe, *exp.signal_symbols, exp.benchmark, *exp.report_benchmarks, *exp.proxies.values()]
    if exp.instrument != 'spot' or any(s in data.CRYPTO for s in symbols):
        return len(days)
    from lab.calendars import nyse
    return int(sum(d.weekday() < 5 and d.strftime('%Y-%m-%d') not in nyse.HOLIDAYS for d in days))


def _short_holdout(exp: Experiment) -> str | None:
    rows, bar = holdout_rows_bound(exp), (exp.promotion or {}).get('min_holdout_days')
    if exp.kind != 'backtest' or rows is None or not _real(bar) or rows >= bar:
        return None
    return (f'the pinned holdout {exp.holdout[0]}..{exp.holdout[1]} has at most {rows} rows against min_holdout_days '
            f'{bar:g}, so it can never pass')


def window_problems(exp: Experiment) -> list[str]:
    """The windows' rules (#3537): the develop end strictly before the holdout start (both slices include their end
    dates), and a pinned backtest holdout long enough to meet its ``min_holdout_days``. A window that is not a date (a
    study's "none") is not compared; ``SHORT_HOLDOUT_ALLOWLIST`` names the short ones the owner keeps."""
    out = []
    dev_end, start = _iso(exp.dev[1]), _iso(exp.holdout[0])
    if dev_end and start and start <= dev_end:
        out.append(f'the holdout start {start} overlaps the development window ending {dev_end}: it must start after it')
    short = _short_holdout(exp)
    if short and exp.name not in SHORT_HOLDOUT_ALLOWLIST:
        out.append(short + '; lengthen the window or pick a later end')
    return out


def gate_warnings(exp: Experiment) -> list[str]:
    """What the gate reports without refusing: an allow-listed pinned holdout too short to pass (#3537), and a
    ``DEV_REPORT_BARS`` key the looked-at holdout's saved verdict does not reflect (``late_dev_bar``)."""
    short = _short_holdout(exp) if exp.name in SHORT_HOLDOUT_ALLOWLIST else None
    out = [f'{short} (kept by the owner, {SHORT_HOLDOUT_ALLOWLIST[exp.name]})'] if short else []
    return out + late_dev_bar(exp)


def late_dev_bar(exp: Experiment) -> list[str]:
    """#3621: a toml that sets a ``DEV_REPORT_BARS`` key it misses, over a looked-at holdout whose saved verdict is not
    FAIL. ``holdout_refusal`` refuses a first look below the bar, so either the key came after the look or develop
    was re-run after it: the board shows FAIL 'develop bar' while the saved verdict, which ``live.passing()`` reads,
    stands until a data-fix re-look or ``reassess``. A warning only; a develop bar is pre-registered, so a new one is a
    new experiment. Never raises: a state it cannot read gives no warning."""
    try:
        promotion = exp.promotion if isinstance(exp.promotion, dict) else {}
        if not any(key in promotion for key in DEV_REPORT_BARS):
            return []
        state = load_state(exp.name)
        if not state.get('holdout') or state.get('verdict') == 'FAIL' or dev_bar_check(exp, state)[0] is True:
            return []
        return [f'{" and ".join(k for k in DEV_REPORT_BARS if k in promotion)} missed over a holdout already looked at '
                '(the key added, or develop re-run, after the look): the board shows FAIL (develop bar) while the '
                f'saved verdict {state.get("verdict")!r} stands; a new develop bar is a new pre-registered experiment '
                '(#3621)']
    except Exception:  # noqa: BLE001 - a warning never breaks the gate or the leaderboard
        return []


def gate_problems(exp: Experiment) -> list[str]:
    """Every way ``exp`` breaks the registry's tighten-only rules (#516, #623); empty when it may run.

    - ``[promotion]``: only DEFAULT_PROMOTION's keys, as numbers (not NaN), none below its default unless
      ``PROMOTION_ALLOWLIST`` names it or it is the explore route's ``min_holdout_days``; and ``DEV_REPORT_BARS``
      (ADR 0042 B, #3586), each a finite number >= 0, only on a backtest toml registered on or after
      ``ADR_0042_FROM`` (an older or undated toml that sets one is refused, not scored).
    - ``trial_family``: a list of committed backtest or discovery experiment names, or 'campaign:<id>' entries.
    - ``deflation``: ``n_trials`` (an int >= 1) and ``var_floor`` (a finite number >= 0) only.
    - A discovery toml, or one with a trial_family, must say live = false unless ``LIVE_APPROVALS`` names it.
    - ``[funding_stress]`` (#624): only on a perps backtest, only its four multipliers, each a finite number at
      least as severe as ``backtest.FUNDING_STRESS`` (``backtest.funding_stress_problems``).
    - Spent holdout windows (ADR 0040, #2918, on from 2026-11-24): a new backtest toml whose holdout overlaps a window
      looked at more often than its limit needs a forward holdout (``spent_windows.enforced``).
    - Windows (#3537, ``window_problems``): the holdout starts after the develop end, and a pinned holdout can reach
      its ``min_holdout_days``.
    - ``registered`` (#3598, ``registration_problems``): a valid date on every backtest or discovery toml outside the
      spent-window baseline, holdout or not.
    - Small grids (ADR 0042 C, #3588, ``small_grid_problems``): a backtest toml registered on or after
      ``ADR_0042_FROM`` with fewer than ``SMALL_GRID`` configurations takes its idea family's N and variance.

    ``Experiment.load`` keeps what it found in ``refused`` and loads such a toml with live False, so the strategy
    trader never trades it. develop, holdout and reassess refuse it; the leaderboard shows it as ERROR.
    """
    if getattr(exp, 'refused', None):
        return list(exp.refused)
    out = []
    promotion = exp.promotion if isinstance(exp.promotion, dict) else {}
    for key, value in promotion.items():
        if key in DEV_REPORT_BARS:  # ADR 0042 B (#3586): optional, so any finite value >= 0 only adds a check
            if not _real(value):
                out.append(f'[promotion] {key} = {value!r} is not a number')
            elif not math.isfinite(value) or value < 0:
                out.append(f'[promotion] {key} = {value!r} must be a finite number >= 0 (ADR 0042 B)')
            elif exp.kind != 'backtest' or not adr_0042_applies(exp):
                out.append(f'[promotion] {key} applies only to a backtest toml registered on or after '
                           f'{ADR_0042_FROM} (ADR 0042 B, #3586)')
        elif key not in DEFAULT_PROMOTION:
            out.append(f'[promotion] {key} is not a gate bar (only {", ".join(DEFAULT_PROMOTION)}, and '
                       f'{" and ".join(DEV_REPORT_BARS)} on a backtest toml registered on or after {ADR_0042_FROM}; '
                       'INCUBATION is global)')
        elif not _real(value):
            out.append(f'[promotion] {key} = {value!r} is not a number')
        elif value < DEFAULT_PROMOTION[key]:
            allowed = PROMOTION_ALLOWLIST.get((exp.name, key))
            explore_route = (key == 'min_holdout_days' and value >= EXPLORE_PROMOTION_DAYS
                             and promotion.get('min_holdout_alpha_t') == math.inf and bool(exp.holdout[1]))
            if not explore_route and (allowed is None or value < allowed['floor']):
                out.append(f'[promotion] {key} = {value} loosens the default {DEFAULT_PROMOTION[key]}; a toml may only '
                           'tighten the gate (#516; the allowlist is registry.PROMOTION_ALLOWLIST)')
    family = exp.trial_family
    if not isinstance(family, list) or not all(isinstance(f, str) and f for f in family):
        out.append('trial_family must be a list of experiment names or "campaign:<id>" entries')
    else:
        for entry in family:
            if entry.startswith(CAMPAIGN):
                if not _NAME.match(entry[len(CAMPAIGN):]):
                    out.append(f'trial_family entry {entry!r} needs a campaign id')
            elif not _NAME.match(entry) or not (EXPERIMENTS / f'{entry}.toml').exists():
                out.append(f'trial_family entry {entry!r} is not a committed experiment')
            elif _toml_kind(entry) not in ('backtest', 'discovery'):
                out.append(f'trial_family entry {entry!r} is not a backtest or discovery experiment')
    deflation = exp.deflation
    if not isinstance(deflation, dict):
        out.append('[deflation] must be a table')
    else:
        for key, value in deflation.items():
            if key == 'n_trials':
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    out.append(f'[deflation] n_trials = {value!r} must be an int >= 1')
            elif key == 'var_floor':
                if not _real(value) or not math.isfinite(value) or value < 0:
                    out.append(f'[deflation] var_floor = {value!r} must be a finite number >= 0')
            else:
                out.append(f'[deflation] {key} is not a setting (only n_trials and var_floor)')
    if exp.funding_stress is not None:  # #624: a stress table, on a perps backtest only
        out.extend(backtest.funding_stress_problems(exp.funding_stress))
        if exp.instrument != 'perp' or exp.kind != 'backtest':
            out.append('[funding_stress] applies only to a perps backtest (instrument = "perp", kind = "backtest")')
    if (exp.kind == 'discovery' or family) and exp.live is not False and exp.name not in LIVE_APPROVALS:
        what = 'a discovery toml' if exp.kind == 'discovery' else 'a toml with a trial_family'
        out.append(f'live = true is refused for {what}: commit it with live = false; a separate risk-reviewed PR '
                   'flips live (#623)')
    out.extend(window_problems(exp))
    if SPENT_WINDOW_RULE_FROM:  # ADR 0040, accepted 2026-11-24 (#2933)
        from lab.research import spent_windows
        out.extend(registration_problems(exp) or spent_windows.enforced(exp))
    out.extend(small_grid_problems(exp))
    return out


def registration_problems(exp: Experiment) -> list[str]:
    """#3598: a backtest or discovery toml outside the spent-window baseline (new, or its holdout changed since) needs
    ``registered``: a date, not in the future, not before ``SPENT_WINDOW_RULE_FROM``. ``spent_windows.check`` asks
    for it only of a toml with a holdout, and ``adr_0042_applies`` keys ADR 0042 A, C and F on it, so without this a
    new toml with no holdout and no date would take the gate from before 2026-11-24. Every committed toml is in the
    baseline, so none changes."""
    from lab.research import spent_windows
    if exp.kind not in spent_windows.KINDS or (spent_windows.baseline().get(exp.name)
                                               == spent_windows.window_key(exp.holdout)):
        return []
    day = _iso(getattr(exp, 'registered', '') or '')
    if day is None or day > _today() or day < date.fromisoformat(SPENT_WINDOW_RULE_FROM):
        return [f'registered = "YYYY-MM-DD" (the commit date, on or after {SPENT_WINDOW_RULE_FROM}, not in the future) '
                'is required of a backtest or discovery toml outside the spent-window baseline, with or without a '
                'holdout (#3598)']
    return []


def small_grid(exp: Experiment) -> bool:
    """ADR 0042 C: a backtest toml registered on or after ``ADR_0042_FROM`` with fewer than ``SMALL_GRID``
    configurations of its own."""
    return adr_0042_applies(exp) and exp.kind == 'backtest' and len(exp.configs()) < SMALL_GRID


def small_grid_problems(exp: Experiment) -> list[str]:
    """ADR 0042 C (#3588): a backtest toml registered on or after ``ADR_0042_FROM`` whose own grid has fewer than
    ``SMALL_GRID`` configurations is refused unless its DSR takes its idea family's N and variance: a declared
    ``trial_family``, or else the strategy family (``strategy_family``, what ``develop`` deflates by), holding at
    least ``SMALL_GRID`` distinct trials besides its own; or ``[deflation]`` ``n_trials`` of at least ``SMALL_GRID``
    plus its own configurations with a ``var_floor`` above 0, copied from the family the QUEUE names. A frozen
    replication keeps one trial and names its parent as its family; ``deflation_args`` floors its N and variance at
    what the parent was deflated by (``thin_grid_floors``, ``member_deflation``), so a member that cannot be
    resolved (a cycle, a missing or refused toml) refuses it. Discovery tomls are outside the rule (their grids
    are generated campaigns, deflated by ``campaign:`` families). A toml that cannot be evaluated is refused, never
    raised, so one bad toml never stops every load."""
    try:
        if not small_grid(exp):
            return []
        family = exp.trial_family or strategy_family(exp)
        for member in (f for f in family if not f.startswith(CAMPAIGN)):
            member_deflation(member, exp.name)  # raises on a cycle or a member that cannot be loaded or is refused
        deflation = exp.deflation if isinstance(exp.deflation, dict) else {}
        n, floor = deflation.get('n_trials'), deflation.get('var_floor')
        need = SMALL_GRID + len(exp.configs())  # the family's trials besides its own, as the family routes count
        if isinstance(n, int) and not isinstance(n, bool) and n >= need and _real(floor) and floor > 0:
            return []
        others = sum(row.get('experiment') != exp.name for row in family_rows(exp.name, family)) if family else 0
    except Exception as e:  # noqa: BLE001 - this toml is refused, every other still loads (as #3591)
        return [f'small-grid rule could not be evaluated: {type(e).__name__}: {e} (ADR 0042 C)']
    if others >= SMALL_GRID:
        return []
    what = 'its trial_family' if exp.trial_family else 'its strategy family'
    return [f'the grid has {len(exp.configs())} configuration(s), under {SMALL_GRID}, and {what} has {others} trials '
            f'besides its own (ADR 0042 C): declare a trial_family of at least {SMALL_GRID} trials (a frozen '
            f"replication: its parent and the parent's family), or copy [deflation] n_trials (>= "
            f'{SMALL_GRID + len(exp.configs())}, its own configurations included) and var_floor (> 0) from the family '
            'the QUEUE names']


def _require_gate(exp: Experiment) -> None:
    problems = gate_problems(exp)
    if problems:
        raise SystemExit(f'{exp.name}: refused by the registry gate (#623): ' + '; '.join(problems))
    for warning in gate_warnings(exp):
        print(f'{exp.name}: warning: {warning}', file=sys.stderr)


def list_experiments() -> list[str]:
    return sorted(p.stem for p in EXPERIMENTS.glob('*.toml'))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


_LOAD_FUNDING = object()


def simulate(exp: Experiment, prices: dict, config: dict, cost_bps: float,
             baseline_inputs: dict | None = None, *, funding=_LOAD_FUNDING, funding_signal=_LOAD_FUNDING,
             stress_funding: bool = True, capture: dict | None = None,
             target: pd.DataFrame | None = None) -> backtest.Result:
    """One backtest of ``config``. Perps (#624): a strategy that asks (``wants_funding_signal``) is also given
    ``funding_signal`` (``Experiment.funding_signal``, read here unless passed; it must carry the funding frame's
    source labels); any other strategy, and every spot experiment, is called exactly as before. ``stress_funding``
    applies the experiment's ``[funding_stress]``, if it has one; the holdout's base-cost run passes False.
    The random-entry null (#3092) only: ``capture`` receives the final target (``capture['target']``, a weights
    frame, or Legs for a leg-based strategy or an exit overlay), and ``target`` replaces the strategy's output (the
    strategy is not called), costed the same way."""
    fn = STRATEGIES[exp.strategy]
    trade = {k: v[exp.universe] for k, v in prices.items()}
    if baseline_inputs is not None:
        try:
            baseline_inputs['hashes'] = {f'prices/{key}': baselines.frame_hash(frame)
                                        for key, frame in prices.items()}
        except Exception as error:
            baseline_inputs['error'] = type(error).__name__
    signal = {}
    if target is None:  # else the random-entry null's target (#3092): the strategy is not called
        if exp.instrument == 'perp' and wants_funding_signal(fn):
            signal[FUNDING_SIGNAL_ARG] = (exp.funding_signal(trade['close'].index) if funding_signal is _LOAD_FUNDING
                                          else funding_signal)
        target = strategy_target(exp, prices, config, signal.get(FUNDING_SIGNAL_ARG))
    if capture is not None:
        capture['target'] = target
    held = [target] if not isinstance(target, backtest.Legs) else [target.overnight, target.intraday]
    spot = [s for s in exp.universe if s in data.CRYPTO] if exp.instrument == 'spot' else []
    if spot and any((frame.reindex(columns=spot).fillna(0) < -1e-12).any().any() for frame in held):
        raise ValueError(f'{exp.name}: negative weight on a spot crypto symbol (Alpaca cannot short coins)')
    borrow = exp.borrow_rates() if exp.instrument == 'spot' else 0.0  # perps carry funding, not borrow
    if funding is _LOAD_FUNDING:
        funding = exp.funding(trade['close'].index)
    if signal.get(FUNDING_SIGNAL_ARG) is not None:
        _same_funding_source(funding, signal[FUNDING_SIGNAL_ARG])
    stress = exp.funding_multipliers() if stress_funding and funding is not None else None
    if baseline_inputs is not None:
        try:
            if funding is not None:
                baseline_inputs['hashes']['funding'] = baselines.frame_hash(funding)
            baseline_inputs['cost'] = {
                'stress_bps_per_turnover': cost_bps, 'execution': EXECUTION[exp.strategy],
                'annual_borrow_rates': borrow.to_dict() if isinstance(borrow, pd.Series) else borrow,
                'funding': 'actual_normalized_frame' if funding is not None else 'not_applicable',
                'funding_normalization': 'reindex to price calendar; missing rates use PERP_BASE_FUNDING',
                'perp_base_funding': data.PERP_BASE_FUNDING if funding is not None else None,
            }
            if funding is not None:
                baseline_inputs['cost'].update({key: funding.attrs[key] for key in
                                               ('funding_source', 'funding_from') if key in funding.attrs})
            if stress is not None:
                baseline_inputs['cost']['funding_stress'] = dict(stress)
        except Exception as error:
            baseline_inputs['error'] = type(error).__name__
    if stress is None:  # off: called exactly as before #624
        return backtest.run(trade, target, EXECUTION[exp.strategy], cost_bps, borrow, funding)
    return backtest.run(trade, target, EXECUTION[exp.strategy], cost_bps, borrow, funding, funding_stress=stress)


def strategy_target(exp: Experiment, prices: dict, config: dict, funding_signal: pd.DataFrame | None = None):
    """The final target of ``config`` on ``prices``: the strategy's weights frame (on the universe, a missing weight
    0) with the configuration's exit overlay, or its Legs. ``simulate`` costs it; the look-ahead check
    (``lab.research.lookahead``, #3264) calls it on cut panels. ``funding_signal`` is handed only to a perps strategy
    that asks (``wants_funding_signal``), each call its own copy (attrs included): develop and holdout hand one signal
    to every configuration and to both holdout runs, and a strategy that writes into its input must not reach the
    next one."""
    fn = STRATEGIES[exp.strategy]
    trade = {k: v[exp.universe] for k, v in prices.items()}
    rule = exits.ExitRule.from_config(config)
    rule_keys = exits.ExitRule.config_keys()
    config = {k: v for k, v in config.items() if k not in rule_keys}
    handed = {}
    if exp.instrument == 'perp' and wants_funding_signal(fn):
        handed = {FUNDING_SIGNAL_ARG: funding_signal.copy() if funding_signal is not None else None}
    target = fn(prices, **config, **handed) if exp.signal_symbols else fn(trade, **config, **handed)
    if not isinstance(target, backtest.Legs):
        target = target.reindex(columns=exp.universe).fillna(0)
        if rule is not None:
            if (target < 0).any().any():
                raise ValueError(f'{exp.name}: the ATR exit overlay is long-only')
            target = exits.overlay(trade, target, EXECUTION[exp.strategy], rule)
    elif rule is not None:
        raise ValueError(f'{exp.name}: exit overlay does not support leg-based strategies')
    return target


def lookahead_check(exp: Experiment, prices: dict, config: dict, funding_signal: pd.DataFrame | None = None) -> dict:
    """``lookahead.check`` of ``config``'s target (``strategy_target``) on the development panel ``prices`` over the
    development window (#3264), the funding signal cut with the panel. Signals only: no return is computed."""
    def signal(panel: dict):
        cut = funding_signal.reindex(panel['close'].index) if funding_signal is not None else None
        return strategy_target(exp, panel, config, cut)
    return {'config': config, 'at': _now(), **lookahead.check(signal, prices, exp.dev, config)}


def _refuse_lookahead(name: str, look: dict | None) -> None:
    """Refuse a holdout whose look-ahead check failed (#3264); ``unchecked`` and ``pass`` go on."""
    leak = lookahead.failure(look)
    if leak:
        raise SystemExit(f'{name}: the look-ahead check failed ({leak}); holdout not evaluated. A leak is fixed as a new '
                         'pre-registered experiment (lab/experiments/AGENTS.md); a start-dependent signal the check '
                         'misreads goes to an issue for the owner')


def lookahead_record(name: str) -> dict:
    """The look-ahead check of an experiment's selected configuration, recomputed on the cached development panel
    without writing anything (``python -m lab.research.lookahead``): the read-only audit of developed experiments."""
    exp = Experiment.load(name)
    _backtest_only(exp)
    state = load_state(name)
    if 'selected' not in state:
        raise SystemExit(f'{name}: not developed')
    prices = {field: panel.loc[:exp.dev[1]].copy() for field, panel in exp.prices().items()}
    signal = _funding_signal_for(exp, prices['close'].index, exp.funding(prices['close'].index))
    return lookahead_check(exp, prices, state['selected'], signal)


def _funding_signal_for(exp: Experiment, index: pd.Index, funding) -> pd.DataFrame | None:
    """The lagged funding signal develop and holdout hand every configuration (#624): read once per run, before any
    strategy, and only for a perps strategy that asks; refused (SystemExit) unless it carries the funding frame's
    source labels. None, with nothing read, for every other experiment."""
    if exp.instrument != 'perp' or not wants_funding_signal(STRATEGIES[exp.strategy]):
        return None
    signal = exp.funding_signal(index)
    try:
        _same_funding_source(funding, signal)
    except ValueError as error:
        raise SystemExit(f'{exp.name}: {error}; not evaluated') from error
    return signal


# The development window must hold data (#2863, #3548). One home for the share both checks use (80% leaves room for a
# symbol listed in the window's first year of five, never one listed after it): the idea loop needs
# each universe symbol (own or proxy close) on HISTORY of the window's sessions (``local_ideas.history_problems``);
# develop needs the universe on HISTORY of them (any symbol: a basket may list names inside the window, the crypto
# baskets do) and every trial's returns on DEV_RETURNS of them. The returns share is lower because a strategy's
# warm-up spends part of the window (crypto-trend-presample-replication, INCUBATE: returns on 64% of 2014-09..2016-06).
# A session is a day on which any loaded series has a close.
HISTORY = 0.8
DEV_RETURNS = 0.5


def window_sessions(close: pd.DataFrame, start: str, end: str | None) -> pd.DatetimeIndex:
    """The sessions of ``close`` from ``start`` to ``end``: the days any of its series has a close."""
    frame = close.loc[start:end] if end else close.loc[start:]
    return frame.index[frame.notna().any(axis=1)]


def coverage(present: pd.Series, sessions: pd.DatetimeIndex) -> float:
    """The share of ``sessions`` on which the boolean series ``present`` is true (a missing day is false); 0 without
    sessions."""
    return float(present.reindex(sessions, fill_value=False).astype(bool).mean()) if len(sessions) else 0.0


def dev_history_problems(exp: 'Experiment', close: pd.DataFrame) -> list[str]:
    """Why ``develop`` must not run ``exp`` on the closes ``close`` (proxies spliced): its universe has a close on
    under ``HISTORY`` of the development window's sessions, or the window has none (#3548:
    factor-etf-momentum-volmanaged-replication ran MTUM and QUAL, listed 2013, on 1997-2001 and recorded one day)."""
    sessions = window_sessions(close, *exp.dev)
    have = close.reindex(columns=exp.universe).notna().any(axis=1)
    share = coverage(have, sessions)
    if share >= HISTORY:
        return []
    return [f'the universe has closes on {share:.0%} of the {len(sessions)} sessions of the development window '
            f'{exp.dev[0]} to {exp.dev[1]}, under {HISTORY:.0%}: too little data to develop there']


def _window(r: pd.Series, start: str, end: str | None) -> pd.Series:
    return r.loc[start:end] if end else r.loc[start:]


# Re-runs on identical inputs don't count as trials (user decision, 2026-09-27, #122). Fingerprint contract: #250.
# A row is fingerprinted when it records all of these (#250: data source plus content hash, and the code).
INPUT_FINGERPRINTS = ('data_fingerprint', 'code_commit')
# What ``append_trials`` adds to a row (#1939): the fingerprints and why one is null. Provenance, not statistics.
TRIAL_STAMP = (*INPUT_FINGERPRINTS, 'input_provenance')
# What ``develop`` adds to a row beside its statistics (#2700): the robustness diagnostics, derived from the grid.
TRIAL_DIAGNOSTICS = ('neighbours',)
# Fields that differ between identical runs and say nothing about their inputs.
RUN_TIMESTAMPS = ('at',)
# Reviewed allowlist of historical reproductions whose identical inputs are evidenced by a receipt (#214, #267).
# Rows labelled ``run`` are skipped only when the receipt's hashes check out against trials.jsonl (see
# ``_evidenced_reproductions``); otherwise they count like any other legacy row.
EVIDENCED_REPRODUCTIONS = {
    'numpy_control': {
        'receipt': 'dev_rerun_numpy25.receipt.json', 'section': 'etf_rows',
        'reproduction_sha256': 'rows_sha256_numpy246', 'original_sha256': 'rows_sha256_numpy253',
        'provenance': ('at', 'run', 'numpy', 'python', 'pandas', 'note'),
    },
}


def _statistics(row: dict) -> dict:
    """A trial row's recorded statistics: every top-level number, bool or null."""
    return {k: v for k, v in row.items() if v is None or isinstance(v, (int, float))}


def _inputs(row: dict) -> str:
    """Everything else but the run timestamp: experiment, config, window, labels, versions, fingerprints."""
    stats = _statistics(row)
    return json.dumps({k: v for k, v in row.items() if k not in stats and k not in RUN_TIMESTAMPS},
                      sort_keys=True, default=str)


def _fingerprinted(row: dict) -> bool:
    return all(isinstance(row.get(k), str) and row[k] for k in INPUT_FINGERPRINTS)


def _same_statistics(a: dict, b: dict) -> bool:
    """Same nonempty fields and exact finite values; no tolerance chains (#394).

    Compare ints/floats without float coercion (large integers keep their precision).
    Booleans only match booleans, null only null. Any nonfinite value disqualifies
    both rows from prospective deduplication, including an exact nonfinite copy.
    """
    sa, sb = _statistics(a), _statistics(b)
    if not sa or sa.keys() != sb.keys():
        return False
    for k, x in sa.items():
        y = sb[k]
        if x is None or y is None:
            if x is not y:
                return False
        elif isinstance(x, bool) or isinstance(y, bool):
            if type(x) is not type(y) or x != y:
                return False
        elif (any(isinstance(v, float) and not math.isfinite(v) for v in (x, y))
              or x != y):
            return False
    return True


def data_fingerprint(frames: dict[str, pd.DataFrame | None]) -> str:
    """Content hash of the frames a run loaded (#1939): ``lab.data.loaders.DATA_VERSION`` and ``baselines.frame_hash`` of
    each named frame (columns, index and values, NaNs kept). Identical inputs give the same string; a changed
    cell, row, column or data version gives another. A ``None`` frame (no funding for spot) is recorded as null."""
    hashes = {name: None if frame is None else baselines.frame_hash(frame) for name, frame in frames.items()}
    return 'sha256:' + hashlib.sha256(baselines.canonical({'data_version': data.DATA_VERSION,
                                                            'frames': hashes})).hexdigest()


def _input_hash(value, cut: pd.Timestamp | None = None):
    """One study input as canonical JSON-able content (``input_fingerprint``); TypeError when it cannot be."""
    if isinstance(value, float) and not math.isfinite(value):
        return {'nonfinite': repr(value)}
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (pd.DataFrame, pd.Series)):
        frame = value.to_frame() if isinstance(value, pd.Series) else value
        if cut is not None and isinstance(frame.index, pd.DatetimeIndex):
            frame = frame[frame.index < (cut if frame.index.tz is None else cut.tz_localize(frame.index.tz))]
        h = hashlib.sha256(baselines.canonical({
            'kind': type(value).__name__, 'shape': list(frame.shape), 'index': str(frame.index.dtype),
            'columns': [str(c) for c in frame.columns], 'dtypes': [str(d) for d in frame.dtypes]}))
        h.update(pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes())
        return h.hexdigest()
    if isinstance(value, Path):
        if not value.exists():
            return 'missing'
        files = sorted(f for f in value.rglob('*') if f.is_file()) if value.is_dir() else [value]
        h = hashlib.sha256()
        for f in files:
            h.update(baselines.canonical(f.relative_to(value).as_posix() if value.is_dir() else f.name))
            h.update(hashlib.sha256(f.read_bytes()).digest())
        return h.hexdigest()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, np.ndarray) and value.dtype != object:
        h = hashlib.sha256(baselines.canonical({'dtype': str(value.dtype), 'shape': list(value.shape)}))
        h.update(np.ascontiguousarray(value).tobytes())
        return h.hexdigest()
    if isinstance(value, np.generic):
        return _input_hash(value.item(), cut)
    if isinstance(value, dict):
        return {str(k): _input_hash(v, cut) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_input_hash(v, cut) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_input_hash(v, cut) for v in value), key=json.dumps)
    raise TypeError(f'cannot fingerprint {type(value).__name__}')


def input_fingerprint(inputs: dict, through: str | None = None) -> str | None:
    """Content hash of what a study loaded (#2099), like ``data_fingerprint`` but for any input: a frame or series
    by its pandas row hashes (any dtype, index kept), a file by its bytes, a directory by every file under it, plain
    values and dicts and lists of them, and ``lab.data.loaders.DATA_VERSION``. Identical inputs give the same string. An
    input it cannot hash (an arbitrary object, a cell pandas cannot hash) gives None, so the row always counts.
    ``through`` (a window's last day) drops the rows after that day from every frame or series with a
    ``DatetimeIndex``. Anything else (date columns, files, plain values) is hashed whole, so later data there can
    only make a re-run count again, never merge it. A malformed ``through`` also gives None."""
    try:
        cut = None if through is None else pd.Timestamp(through).normalize() + pd.Timedelta(days=1)
        return 'sha256:' + hashlib.sha256(baselines.canonical({'data_version': data.DATA_VERSION,
                                                                'inputs': _input_hash(inputs, cut),
                                                                'through': through})).hexdigest()
    except (TypeError, ValueError, OSError):
        return None


def provenance_start() -> tuple[str | None, str]:
    """The checkout identity before a run loads its inputs; pass it to ``append_trials`` (#1939, #2099)."""
    return _checkout_provenance()


def trial_fingerprints(data_fp: str | None, start: tuple[str | None, str] | None = None) -> dict:
    """The input fingerprints a new trial row carries (``INPUT_FINGERPRINTS``) and why one is null (#1939).

    ``code_commit`` is the clean checkout's full SHA, pinned across import, ``start`` (taken before the inputs
    were loaded; now when omitted) and now, exactly as holdout provenance (``_evaluation_provenance``); never a
    deployment SHA. A dirty, changed or unavailable checkout records null and ``input_provenance`` says which;
    a missing data fingerprint records ``no data fingerprint``. A row with a null fingerprint always counts."""
    prov = _evaluation_provenance(start if start is not None else _checkout_provenance())
    commit = prov['evaluated_at_commit']
    data_fp = data_fp if isinstance(data_fp, str) and data_fp else None
    reason = prov['evaluation_provenance'] if commit is None else ('pinned' if data_fp else 'no data fingerprint')
    return {'data_fingerprint': data_fp, 'code_commit': commit, 'input_provenance': reason}


def append_trials(rows: list[dict], data_fp: str | None, start: tuple[str | None, str] | None = None, *,
                  path: Path | None = None, default=str) -> list[dict]:
    """Stamp each row with ``trial_fingerprints`` and append it to ``path`` (``TRIALS``); never rewrites an
    existing row. Returns the stamped rows. The stamp wins over a row's own ``TRIAL_STAMP`` keys, so a study's
    unpinned commit (a dirty HEAD, a deployment SHA) never passes for a pinned one (#2099). ``default`` is
    ``json.dumps``'s, for a writer whose rows hold numpy scalars."""
    stamp = trial_fingerprints(data_fp, start)
    stamped = [row | stamp for row in rows]
    path = TRIALS if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as f:
        for row in stamped:
            f.write(json.dumps(row, default=default) + '\n')
    return stamped


def _identical_run(a: dict, b: dict) -> bool:
    """Prospective rule: both rows carry the input fingerprints, every non-statistic field but the timestamp is
    equal (config, window, fingerprints and any other provenance; a missing or differing one means distinct), and
    the statistics match."""
    return _fingerprinted(a) and _fingerprinted(b) and _inputs(a) == _inputs(b) and _same_statistics(a, b)


def _rows_sha256(rows: list[dict], provenance: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps([{k: v for k, v in r.items() if k not in provenance} for r in rows],
                                     sort_keys=True).encode()).hexdigest()


def _evidenced_reproductions(rows: list[dict]) -> set[int]:
    """Positions in ``rows`` of historical reproductions proven to repeat an earlier row on identical inputs.

    For each allowlisted ``run`` label and experiment, every labelled row must have an exact earlier twin (an
    unlabelled row equal to it once the listed provenance fields are dropped), the labelled rows must hash to the
    receipt's reproduction hash and their twins to its original hash, and the counts must match. The receipt
    records the input-cache hashes both runs shared. Any mismatch, or a missing receipt, and the rows count.
    """
    skip: set[int] = set()
    for run, spec in EVIDENCED_REPRODUCTIONS.items():
        try:
            section = json.loads((RESULTS / spec['receipt']).read_text())[spec['section']]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        prov = spec['provenance']
        strip = lambda r: json.dumps({k: v for k, v in r.items() if k not in prov}, sort_keys=True)
        by_experiment: dict[str, list[int]] = {}
        for i, r in enumerate(rows):
            if r.get('run') == run:
                by_experiment.setdefault(r.get('experiment'), []).append(i)
        for name, idx in by_experiment.items():
            entry = section.get(name) if isinstance(section, dict) else None
            if not isinstance(entry, dict) or entry.get('configs') != len(idx):
                continue
            twins = []
            for i in idx:
                key = strip(rows[i])
                twin = next((rows[j] for j in range(i - 1, -1, -1)
                             if 'run' not in rows[j] and rows[j].get('experiment') == name and strip(rows[j]) == key),
                            None)
                if twin is None:
                    break
                twins.append(twin)
            if (len(twins) == len(idx)
                    and _rows_sha256([rows[i] for i in idx], prov) == entry.get(spec['reproduction_sha256'])
                    and _rows_sha256(twins, prov) == entry.get(spec['original_sha256'])):
                skip.update(idx)
    return skip


def distinct_trials(rows: list[dict]) -> list[dict]:
    """The rows that count as trials, in file order (user decision 2026-09-27, #122: identical inputs don't count).

    - A row without input fingerprints (every row written before #250) counts, whatever its statistics, unless it
      is an evidenced historical reproduction (``_evidenced_reproductions``: today only #214's numpy controls).
    - A fingerprinted row is skipped when an earlier counted row of the same experiment has the same config,
      window, input fingerprints and other provenance, and exact finite recorded statistics (``_identical_run``).
      Numerical noise now counts: exact equality is transitive, unlike the former 1e-9 tolerance. Null-only
      nonempty statistics still qualify; empty statistics and any nonfinite value never do.
    Prospective counts and retained statistic multisets are order-independent only with a fixed historical
    receipt skip mask. Ordered receipts are validated first; completing one can change that mask. Retain the
    first eligible representative in file order, without sorting or rewriting the receipt input.
    "Prospective" names the fingerprinted rule, not a date cutoff: existing eligible fingerprinted rows use
    this equality too, so their derived grouping may change when read after deployment.
    Nothing is removed from ``trials.jsonl`` (append-only); this only decides what the count and the DSR see.
    More trials do not necessarily make DSR stricter: its retained Sharpe distribution also changes. Actual
    record/count/DSR impact is unmeasured here; no saved score, verdict or holdout is recomputed by this function.
    """
    evidenced = _evidenced_reproductions(rows)
    seen: dict[tuple, list[dict]] = {}
    out = []
    for i, row in enumerate(rows):
        if i in evidenced:
            continue
        key = (row.get('experiment'), json.dumps(row.get('config'), sort_keys=True, default=str),
               row.get('start'), row.get('end'))
        earlier = seen.setdefault(key, [])
        if _fingerprinted(row) and any(_identical_run(prev, row) for prev in earlier):
            continue
        earlier.append(row)
        out.append(row)
    return out


def _trial_rows() -> list[dict]:
    if not TRIALS.exists():
        return []
    return [json.loads(line) for line in TRIALS.read_text().splitlines() if line.strip()]


def trial_rows(name: str) -> list[dict]:
    """The experiment's rows that count as trials (identical re-runs skipped, see ``distinct_trials``)."""
    return distinct_trials([row for row in _trial_rows() if row.get('experiment') == name])


def trial_count(name: str) -> int:
    return len(trial_rows(name))


def family_rows(name: str, family: list[str]) -> list[dict]:
    """The distinct trial rows of the experiment and its ``trial_family`` (#623), in file order.

    A row counts once however many entries select it (the experiment itself, a member listed twice, a campaign whose
    rows also belong to a member). ``distinct_trials`` then applies per experiment, so the union equals each member's
    own distinct rows plus the campaigns' other rows: a family never drops or double counts a trial."""
    names = {name} | {f for f in family if not f.startswith(CAMPAIGN)}
    campaigns = {f[len(CAMPAIGN):] for f in family if f.startswith(CAMPAIGN)}
    return distinct_trials([row for row in _trial_rows()
                            if row.get('experiment') in names or (campaigns and row.get('campaign') in campaigns)])


def _declared_family(name: str) -> list[str]:
    """The ``trial_family`` a committed toml declares; none for a name without a toml."""
    path = EXPERIMENTS / f'{name}.toml'
    if not _NAME.match(name) or not path.exists():
        return []
    family = tomllib.loads(path.read_text()).get('trial_family', [])
    if not isinstance(family, list) or not all(isinstance(f, str) and f for f in family):
        raise ValueError(f'{name}: trial_family must be a list of names')
    return family


def trial_srs(name: str, family: list[str] | None = None) -> list[float]:
    """Per-period Sharpes of the experiment's distinct trials, the input to its Deflated Sharpe. With a
    ``trial_family`` (the toml's, unless ``family`` is given) they are the family's (``family_rows``).

    A row with no ``sr_per_period`` key (a study row judged on its t-stat, #2110) is refused with a ValueError naming
    it: dropping it would deflate by fewer trials, and nothing stored gives its per-period Sharpe exactly. A null value
    is returned as is, for the caller to handle."""
    family = _declared_family(name) if family is None else family
    rows = family_rows(name, family) if family else trial_rows(name)
    missing = [row for row in rows if 'sr_per_period' not in row]
    if missing:
        named = sorted({f"{row.get('experiment')} ({row.get('kind', 'no kind')}, {row.get('at')})" for row in missing})
        raise ValueError(f'{name}: {len(missing)} of {len(rows)} trial rows have no sr_per_period, so they give no '
                         f'Deflated Sharpe: {", ".join(named[:5])}{" ..." if len(named) > 5 else ""}')
    return [row['sr_per_period'] for row in rows]


def strategy_family(exp: Experiment) -> list[str]:
    """The default trial family (#2244): every other committed backtest or discovery toml whose ``strategy`` is
    ``exp``'s, in name order. ``develop`` deflates by it when the toml declares no ``trial_family`` and its holdout
    has not been looked at (owner decision 2026-11-15, "new experiments only")."""
    out = []
    for name in list_experiments():
        if name == exp.name:
            continue
        raw = tomllib.loads((EXPERIMENTS / f'{name}.toml').read_text())
        if raw.get('kind', 'backtest') in ('backtest', 'discovery') and raw.get('strategy') == exp.strategy:
            out.append(name)
    return out


def dsr_family(exp: Experiment, state: dict) -> list[str]:
    """The family ``develop`` deflates ``exp`` by: the declared ``trial_family``; else, before the holdout look
    (``state`` has no ``holdout``), the default ``strategy_family`` (#2244); else the default family the state recorded
    (``state['deflation']`` with ``default_family``), so a re-run of develop after a look never drops the family the
    look was judged with; else none: own trials, as for every look recorded before #2244."""
    if exp.trial_family:
        return list(exp.trial_family)
    if not state.get('holdout'):
        return strategy_family(exp)
    recorded = state.get('deflation') or {}
    return list(recorded.get('trial_family') or []) if recorded.get('default_family') == 'strategy' else []


def dev_deflation(exp: Experiment, state: dict, recorded: bool = False, n_obs: int | None = None) -> dict:
    """What ``develop``'s DSR deflates ``exp`` by, given its results ``state`` before the run: the ``family``
    (``dsr_family``), the ``own`` and family Sharpes (``srs``), ``metrics.dsr``'s keyword ``args`` and the trial count
    the state records. One function, so a study that checks develop's state (``studies.consensus``) cannot drift.

    After a look, a recorded default family keeps only the members' rows written by the look (``holdout['at']``), so
    a DSR never rises because a look happened; the experiment's own rows all count. A look with no time keeps every
    family row (fails closed, #2897): an empty cut would drop them all. ``recorded`` reproduces the DSR
    develop saved in ``state`` instead: the family it recorded (``state['deflation']``; own trials when absent, as for
    every state saved before #2244), less family rows written after the experiment's last own row (``trials.jsonl``
    is append-only and develop's rows are its last own rows). ``n_obs`` is the scored series' length, for the
    no-skill variance floor of a thin grid (``thin_grid_floors``); ``recorded`` reads it from ``dev_dsr_se``."""
    family = (list((state.get('deflation') or {}).get('trial_family') or []) if recorded
              else dsr_family(exp, state))
    own = trial_srs(exp.name, family=[])
    srs = trial_srs(exp.name, family=family) if family else own  # refuses rows with no sr_per_period (#2110)
    rows = None
    if family:
        rows = family_rows(exp.name, family)
        if recorded:
            last = max((i for i, row in enumerate(rows) if row.get('experiment') == exp.name), default=-1)
            rows = rows[:last + 1]
        elif not exp.trial_family and state.get('holdout') and state['holdout'].get('at'):
            look = str(state['holdout']['at'])
            rows = [row for row in rows if row.get('experiment') == exp.name or str(row.get('at', '')) <= look]
        srs = [row['sr_per_period'] for row in rows]
    basis = state.get('dev_dsr_basis') if recorded else dsr_basis(exp)
    hac = 'dev_dsr_se' in state if recorded else adr_0042_applies(exp)  # ADR 0042 F: ``metrics.dsr``'s ``hac``
    kept = None  # recorded: what develop deflated by, a thin grid's floor (its members are not resolved again)
    if recorded:
        n_obs, kept = (state.get('dev_dsr_se') or {}).get('n'), state.get('deflation') or {}
    if basis == OVER_TBILLS:  # ADR 0042 A; every other toml takes the unchanged path below
        return {**_over_tbills_deflation(exp, family, trial_rows(exp.name) if rows is None else rows, n_obs, kept),
                'hac': hac}
    args = deflation_args(exp, own, family, rows, n_obs, kept)  # {} without a family or [deflation]: as before #623
    return {'family': family, 'own': own, 'srs': srs, 'args': args, 'trials': max(args.get('n_trials', 0), len(srs)),
            'basis': 'raw', 'hac': hac}


OVER_TBILLS = 'over_tbills'  # ADR 0042 A: the ``sr_basis`` of a trial row and the ``dev_dsr_basis`` of a state


def adr_0042_applies(exp: Experiment) -> bool:
    """True when ``exp`` is registered on or after ``ADR_0042_FROM``. False with no valid ``registered`` date, so
    every toml in the spent-window baseline and every toml registered before the day computes as before."""
    day = _iso(getattr(exp, 'registered', '') or '')
    return bool(ADR_0042_FROM) and day is not None and day >= date.fromisoformat(ADR_0042_FROM)


def dsr_basis(exp: Experiment) -> str:
    """``OVER_TBILLS`` when ``develop`` scores ``exp``'s Deflated Sharpe on returns over T-bills (ADR 0042 A,
    ``adr_0042_applies``), else 'raw' (returns against zero, as before)."""
    return OVER_TBILLS if adr_0042_applies(exp) else 'raw'


def _over_tbills_deflation(exp: Experiment, family: list[str], rows: list[dict], n_obs: int | None = None,
                           kept: dict | None = None) -> dict:
    """``dev_deflation`` on returns over T-bills (ADR 0042 A). A row an ADR 0042 A develop wrote gives its
    ``sr_per_period_over_tbills``. A row on raw returns (every row written before, in the family or the experiment's
    own) is not recomputed and never enters the same variance: it counts in N (``n_trials`` is every row), and the
    variance of the raw Sharpes as recorded is a floor under the cross-trial variance. So a raw and an over-T-bills
    Sharpe are never mixed and no trial is dropped: the DSR is never looser than with the raw rows left out. It is not
    the DSR of every trial rescored over T-bills (taking the rate out moves each trial's Sharpe by rf / its own
    volatility, so the rescored spread can be wider); their daily returns are not stored. ``raw_basis`` says so."""
    over = [row for row in rows if row.get('sr_basis') == OVER_TBILLS]
    raw = [row['sr_per_period'] for row in rows if row.get('sr_basis') != OVER_TBILLS]
    srs = [row['sr_per_period_over_tbills'] for row in over]
    own = [row['sr_per_period_over_tbills'] for row in over if row.get('experiment') == exp.name]
    args = deflation_args(exp, own, family, rows if family else None, n_obs, kept)
    out = {'family': family, 'own': own, 'srs': srs, 'args': args, 'basis': OVER_TBILLS}
    if raw:
        finite = metrics.finite_srs(raw)
        var = float(np.var(finite, ddof=1)) if len(finite) >= 2 else None
        args['n_trials'] = max(args.get('n_trials', 0), len(rows))
        if var is not None:
            args['var_floor'] = max(args.get('var_floor', 0.0), var)
        out['raw_basis'] = {'trials': len(raw), 'var': var}
    out['trials'] = max(args.get('n_trials', 0), len(srs))
    return out


def _dev_tbill(name: str, rf: pd.Series | None, sessions: pd.DatetimeIndex) -> pd.Series:
    """The 13-week T-bill yield an ADR 0042 A develop scores against, read before any trial is written; refused
    when it is unavailable or does not cover the development window's sessions, as ``_excess`` refuses a holdout."""
    from lab.research import cash_hurdle
    why = 'ADR 0042 A scores the develop DSR on returns over T-bills'
    if rf is None:
        try:
            rf = _tbill()
        except Exception as error:
            raise SystemExit(f'{name}: not developed: the 13-week T-bill series is unavailable '
                             f'({type(error).__name__}); {why}') from None
    rf = rf.dropna().sort_index() if rf is not None else None
    if rf is None or rf.empty:
        raise SystemExit(f'{name}: not developed: the 13-week T-bill series is empty; {why}')
    if len(sessions):
        start, end = sessions[0], sessions[-1]
        _, reason = cash_hurdle.cash_rate(rf, str(start.date()), str(end.date()))
        if not reason and rf.index[0] > start:  # no session is dropped for want of a yield
            reason = f'T-bill series starts {rf.index[0].date()}, after the first dev session {start.date()}'
        inside = rf.loc[:end].index
        gap = pd.Series(inside[1:] - inside[:-1], index=inside[1:]).loc[start:] if len(inside) > 1 else None
        if not reason and gap is not None and len(gap) and gap.max() > pd.Timedelta(days=cash_hurdle.EDGE_DAYS):
            reason = (f'T-bill series has a {gap.max().days}-day gap ending {gap.idxmax().date()} in the dev window '
                      f'(more than {cash_hurdle.EDGE_DAYS})')
        if reason:
            raise SystemExit(f'{name}: not developed: {reason} ({why})')
    return rf


def _over_tbills(r: pd.Series, rf: pd.Series) -> pd.Series:
    """``r`` over T-bills (``metrics.excess_returns``), its missing days and any day before a yield is known
    dropped."""
    return metrics.excess_returns(r.dropna(), rf).dropna()


def deflation_args(exp: Experiment, own_srs: list[float], family: list[str] | None = None,
                   rows: list[dict] | None = None, n_obs: int | None = None, kept: dict | None = None) -> dict:
    """``metrics.dsr``'s optional arguments for ``exp``; {} for an experiment with neither a family nor
    ``[deflation]``, whose DSR is computed exactly as before #623. ``family`` defaults to the declared
    ``trial_family``; ``develop`` passes ``dsr_family``.

    With a family the variance floor is at least the experiment's own trials' variance. A large family of similar
    trials has a small cross-trial variance and could otherwise lower the expected maximum Sharpe; with the floor, and
    N at least the own count, the family DSR is never above the experiment's own DSR. A thin grid under ADR 0042 C
    takes the further floors of ``thin_grid_floors`` (``rows``: the family rows the DSR counts, ``n_obs``: the scored
    series' length, ``kept``: the deflation develop recorded, when a recorded DSR is reproduced)."""
    family = exp.trial_family if family is None else family
    thin = thin_grid(exp, own_srs)
    if not family and not exp.deflation and not thin:
        return {}
    out = {}
    floors = [float(exp.deflation['var_floor'])] if 'var_floor' in exp.deflation else []
    own_finite = metrics.finite_srs(own_srs)  # a None Sharpe is no variance input; it still counts in N (#2113)
    if family and len(own_finite) >= 2:
        floors.append(float(np.var(own_finite, ddof=1)))
    n_trials = [exp.deflation['n_trials']] if 'n_trials' in exp.deflation else []
    if thin:
        extra = thin_grid_floors(exp, family, rows, n_obs, len(own_srs), kept)
        floors.extend(extra['floors'])
        n_trials.extend(extra['n_trials'])
    if floors:
        out['var_floor'] = max(floors)
    if n_trials:
        out['n_trials'] = max(n_trials)
    return out


def thin_grid(exp: Experiment, own_srs: list[float]) -> bool:
    """ADR 0042 C: a backtest toml registered on or after ``ADR_0042_FROM`` whose grid is small (``small_grid``) or
    whose own trials give fewer than ``SMALL_GRID`` distinct finite Sharpes (a grid padded with a parameter that
    changes nothing), so its own trials say little about the cross-trial variance."""
    if not (adr_0042_applies(exp) and exp.kind == 'backtest'):
        return False
    distinct = {round(x, 9) for x in metrics.finite_srs(own_srs)}
    return len(exp.configs()) < SMALL_GRID or len(distinct) < SMALL_GRID


def _sample_var(srs: list) -> list[float]:
    finite = metrics.finite_srs(srs)
    return [float(np.var(finite, ddof=1))] if len(finite) >= 2 else []


# The members ``member_deflation`` is resolving in this call chain: a name met twice is a cycle. A ContextVar, so each
# thread (the trader, a scheduler job, an HTTP request calling ``live.passing()``) has its own chain and one thread's
# resolve never looks like a cycle to another (risk review of #3609).
_RESOLVING: ContextVar[frozenset[str]] = ContextVar('registry_resolving', default=frozenset())


def member_deflation(name: str, asking: str) -> dict:
    """ADR 0042 C: what the family member ``name`` was deflated by, for a thin grid (``asking``) naming it: its
    recorded deflation once it has a develop DSR (``dev_deflation(recorded=True)``), else what develop would deflate
    it by now; ``n_trials`` is its N and ``var`` its cross-trial variance (the larger of its Sharpes' sample variance
    and its floor). Resolved recursively, so a parent deflated by its own family passes that family on. Raises
    ValueError on a cycle (a member naming ``asking`` back, or any loop) and on a member that cannot be loaded or is
    refused by the gate: the caller refuses the toml, never deflates it less."""
    chain = _RESOLVING.get()
    if name in chain or name == asking:
        raise ValueError(f'trial_family cycle through {name!r}')
    token = _RESOLVING.set(chain | {name})
    try:
        if not _NAME.match(name) or not (EXPERIMENTS / f'{name}.toml').exists():
            raise ValueError(f'family member {name!r} is not a committed experiment')
        member, state = Experiment.load(name), load_state(name)
        if getattr(member, 'refused', None):
            raise ValueError(f'family member {name!r} is refused by the gate: {"; ".join(member.refused)}')
        d = dev_deflation(member, state, recorded='dev_dsr' in state)
    finally:
        _RESOLVING.reset(token)  # also on an exception: a failed resolve never poisons a later load
    return {'n_trials': d['trials'], 'var': max([d['args'].get('var_floor', 0.0), *_sample_var(d['srs'])])}


def thin_grid_floors(exp: Experiment, family: list[str], rows: list[dict] | None, n_obs: int | None,
                     own: int = 0, kept: dict | None = None) -> dict:
    """ADR 0042 C: what a thin grid's DSR takes besides its own settings, so a frozen replication is deflated at
    least as its parent was and a soft family or a tiny copied floor cannot make the deflation vanish.

    ``floors``: the no-skill variance of one per-period Sharpe estimate, 1 / ``n_obs`` (the desk reality check's
    theory sigma, 1 / sqrt(years) annualised, in per-period units); with a family, on each row's scored basis
    (``sr_per_period_over_tbills`` for an ADR 0042 A row, else ``sr_per_period``), the variance of every family row
    but its own and of each member's own rows; and each non-campaign member's own deflation (``member_deflation``):
    its variance, and its N plus the ``own`` trials in ``n_trials``. ``rows`` are the family rows the DSR counts
    (``dev_deflation`` cuts them for a recorded DSR); None reads them all. ``kept`` (a recorded DSR) is the deflation
    develop recorded: its ``n_trials`` and ``var_floor`` replace the members' resolution, which later trials could
    move."""
    floors = [1.0 / n_obs] if n_obs else []
    n_trials = []
    if family:
        rows = family_rows(exp.name, family) if rows is None else rows
        others = [row for row in rows if row.get('experiment') != exp.name]
        for over in (False, True):
            key = 'sr_per_period_over_tbills' if over else 'sr_per_period'
            basis = [row for row in others if (row.get('sr_basis') == OVER_TBILLS) == over]
            floors.extend(_sample_var([row.get(key) for row in basis]))
            for member in sorted({row.get('experiment') for row in basis}):
                floors.extend(_sample_var([row.get(key) for row in basis if row.get('experiment') == member]))
    if kept is not None:
        floors.extend([float(kept['var_floor'])] if _real(kept.get('var_floor')) else [])
        n_trials.extend([kept['n_trials']] if _real(kept.get('n_trials')) else [])
    else:
        for name in (f for f in family if not f.startswith(CAMPAIGN)):
            resolved = member_deflation(name, exp.name)
            floors.append(resolved['var'])
            n_trials.append(resolved['n_trials'] + own)
    return {'floors': floors, 'n_trials': [int(n) for n in n_trials]}


def _state_path(name: str) -> Path:
    return RESULTS / f'{name}.json'


def load_state(name: str) -> dict:
    path = _state_path(name)
    return json.loads(path.read_text()) if path.exists() else {}


def _save_state(name: str, state: dict) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    _state_path(name).write_text(json.dumps(state, indent=1, default=str) + '\n')


def study_module(exp: 'Experiment') -> str | None:
    """The ``lab.research.studies`` module that runs a study experiment: the one ``study`` names, else (a dated
    configuration whose ``study`` names its results file, ``cpcv_gate_2026-11``, #2903) the one ``strategy`` names;
    None when neither is a module (a module still to come, or one named only in the toml's notes)."""
    for stem in (exp.study, exp.strategy):
        if stem and (LAB / 'research' / 'studies' / f'{stem}.py').is_file():
            return f'lab.research.studies.{stem}'
    return None


def _backtest_only(exp: 'Experiment') -> None:
    if exp.kind != 'backtest':
        module = study_module(exp)
        how = (f'run python -m {module}' + ('' if module.endswith(f'.{exp.study}') else f' --experiment {exp.name}')
               if module else 'neither its study nor its strategy names a module: its notes give the command')
        raise SystemExit(f'{exp.name}: a {exp.kind}; {how} (see the notes in lab/experiments/{exp.name}.toml)')


def _random_entry(exp: Experiment, prices: dict, config: dict, target, funding) -> dict:
    """``robustness.random_entry`` of the selected configuration's target (#3092): the timing taken away, each path
    costed by ``simulate`` at the stressed cost (the strategy is not called again), Sharpe over the development
    window. Reported only, never a bar; a leg-based target (a leg strategy or an exit overlay) or any error gives a
    ``reason`` instead."""
    if not isinstance(target, pd.DataFrame):
        return {'reason': 'leg-based target' if isinstance(target, backtest.Legs) else 'no target'}
    try:
        def sharpe_of(moved: pd.DataFrame) -> float:
            result = simulate(exp, prices, config, exp.stress_cost_bps, funding=funding, target=moved)
            return metrics.summary(_window(result.net, *exp.dev))['sharpe']
        return robustness.random_entry(target, sharpe_of, *exp.dev) or {'reason': 'window too short'}
    except Exception as error:  # report-only: a failed null must never stop develop
        return {'reason': type(error).__name__}


def develop(name: str, refresh: bool = False, *, rf: pd.Series | None = None) -> dict:
    exp = Experiment.load(name)
    _require_gate(exp)
    _backtest_only(exp)
    provenance_start = _checkout_provenance()  # before any input is loaded (#1939)
    # Keep pre-development warmup, but never expose holdout rows to a strategy or benchmark.
    prices = {field: panel.loc[:exp.dev[1]].copy()
              for field, panel in exp.prices(refresh).items()}
    if problems := dev_history_problems(exp, prices['close']):
        raise SystemExit(f'{exp.name}: not developed (#3548): ' + '; '.join(problems))
    sessions = window_sessions(prices['close'], *exp.dev)
    # ADR 0042 A: the T-bill series must cover the dev window before any trial is written; None keeps the raw basis.
    rf_dev = _dev_tbill(name, rf, sessions) if dsr_basis(exp) == OVER_TBILLS else None
    bench = exp.benchmark_returns(prices)
    # Perps: one funding frame for every configuration, and the dev window's base-rate days counted from that
    # frame (#473) before any trial is written. Spot: None, as simulate would load.
    funding = exp.funding(prices['close'].index)
    # #624: the lagged funding signal, for a perps strategy that asks (None otherwise), read once from the source
    # that prices the funding; the stress table, recorded on every row it priced (absent when off).
    signal = _funding_signal_for(exp, prices['close'].index, funding)
    stress = exp.funding_multipliers() if funding is not None else None
    gap = _funding_gap(exp.dev, funding) if funding is not None else None
    rows, series, excess = [], {}, {}
    top: dict = {}  # the target of the best Sharpe so far, for the random-entry null (#3092): max() keeps the first
    for config in exp.configs():
        got: dict = {}
        result = simulate(exp, prices, config, exp.stress_cost_bps, funding=funding, funding_signal=signal, capture=got)
        r = _window(result.net, *exp.dev)
        if infinite := int(np.isinf(r.to_numpy(dtype=float)).sum()):  # before any statistic or trial row (#3601)
            raise SystemExit(f'{name}: not developed (#3601): configuration {json.dumps(config, sort_keys=True)} has '
                             f'{infinite} infinite return(s) in the development window')
        stats = metrics.summary(r, result.daily)
        if not top or stats['sharpe'] > top['sharpe']:
            top = {'sharpe': stats['sharpe'], 'target': got.get('target')}
        key = json.dumps(config, sort_keys=True)
        if (share := coverage(r.notna(), sessions)) < DEV_RETURNS:  # before any trial is written (#3548)
            raise SystemExit(f'{name}: not developed (#3548): configuration {key} has returns on {share:.0%} of the '
                             f'{len(sessions)} sessions of the development window, under {DEV_RETURNS:.0%}')
        rows.append({'experiment': name, 'at': _now(), 'config': config, **stats})
        if stress is not None:
            rows[-1]['funding_stress'] = stress
        if rf_dev is not None:  # the trial's Sharpe on the DSR's basis, labelled so no deflation mixes the two
            x = _over_tbills(r, rf_dev)
            rows[-1].update({'sr_basis': OVER_TBILLS,
                             'sr_per_period_over_tbills': float(x.mean() / x.std()) if x.std() > 0 else 0.0})
            excess[key] = x
        series[key] = r
    near = robustness.grid_neighbours(exp.grid, rows)  # #2700: reported beside the verdict, never a bar
    for row in rows:
        row['neighbours'] = near[json.dumps(row['config'], sort_keys=True, default=str)]
    # The file rows carry the stamp; the in-memory rows stay statistics, so dev_stats and the state do not.
    append_trials(rows, data_fingerprint({**prices, 'funding': funding}), provenance_start)

    best = max(rows, key=lambda row: row['sharpe'])
    state = load_state(name)
    best_r = series[json.dumps(best['config'], sort_keys=True)]
    dsr_r = best_r if rf_dev is None else excess[json.dumps(best['config'], sort_keys=True)]
    # declared family, else the strategy family before the holdout look (#2244)
    d = dev_deflation(exp, state, n_obs=int(dsr_r.notna().sum()))
    family, own, srs, deflate, trials = d['family'], d['own'], d['srs'], d['args'], d['trials']
    hac = d['hac']  # ADR 0042 F: the PSR's standard error on the effective sample size
    dev_excess = None
    if rf_dev is not None:  # covered by _dev_tbill, so never swallowed
        dev_excess = _excess(name, best_r, _window(bench, *exp.dev), rf_dev)
    elif rf is not None:
        try:
            dev_excess = _excess(name, best_r, _window(bench, *exp.dev), rf)
        except (Exception, SystemExit):
            pass
    state.update({
        'experiment': name, 'hypothesis': exp.hypothesis, 'strategy': exp.strategy,
        'universe': exp.universe, 'benchmark': exp.benchmark, 'dev': exp.dev, 'holdout_window': exp.holdout,
        'cost_bps': exp.cost_bps, 'stress_cost_bps': exp.stress_cost_bps,
        'developed_at': _now(), 'trials': trials, 'selected': best['config'],
        'dev_stats': {k: v for k, v in best.items() if k not in ('experiment', 'at', 'config', 'neighbours')},
        'dev_dsr': round(metrics.dsr(dsr_r, srs, **deflate, **({'hac': True} if hac else {})), 4),
        'dev_benchmark': metrics.summary(_window(bench.dropna(), *exp.dev)),
        'grid_sharpes': sorted((round(row['sharpe'], 3) for row in rows), reverse=True),
        'dev_neighbours': best['neighbours'], 'dev_drawdown': robustness.drawdown_distribution(best_r),
        'dev_grid_edge': robustness.grid_edge(exp.grid, best['config']),
        'dev_random_entry': _random_entry(exp, prices, best['config'], top['target'], funding),
        # #3264: truncation and warm-up checks of the selected signal; a failure blocks the holdout, never a verdict
        'dev_lookahead': lookahead_check(exp, prices, best['config'], signal),
    })
    if dev_excess is not None:
        state['dev_excess'] = dev_excess
    raw = d.get('raw_basis')
    if family or exp.deflation or raw or deflate:  # what the DSR deflated by (#623; a thin grid's floor, ADR 0042 C)
        state['deflation'] = {'trial_family': family, 'experiment_trials': len(own),
                              'family_trials': len(srs) + (raw['trials'] if raw else 0), 'n_trials': trials,
                              'var_floor': deflate.get('var_floor')}
        if family and not exp.trial_family:
            state['deflation']['default_family'] = 'strategy'  # #2244: not declared in the toml
        if raw:  # ADR 0042 A: trials scored on raw returns before it, kept as recorded (``_over_tbills_deflation``)
            state['deflation']['raw_basis'] = {
                **raw, 'note': 'trials on raw returns (before ADR 0042 A), not recomputed: counted in N, the variance '
                               'of their recorded Sharpes a floor under the over-T-bills variance'}
    else:
        state.pop('deflation', None)
    if rf_dev is not None:
        state['dev_dsr_basis'] = OVER_TBILLS
    else:
        state.pop('dev_dsr_basis', None)
    if hac:  # which standard error the DSR used (ADR 0042 F); absent: the nominal sqrt(n - 1), as before
        state['dev_dsr_se'] = metrics.effective_n(dsr_r)
    else:
        state.pop('dev_dsr_se', None)
    if gap:
        state['dev_funding_gap'] = gap
    else:
        state.pop('dev_funding_gap', None)
    if state.get('holdout') and state['holdout'].get('config') != best['config']:
        state['holdout_stale'] = True  # selection changed after the holdout was viewed
    _save_state(name, state)
    return state


def _funding_source_label(sources: dict[str, str]) -> str:
    kinds = set(sources.values())
    return (next(iter(kinds)) if len(kinds) == 1 else
            ' '.join(f'{symbol}={source}' for symbol, source in sorted(sources.items())))


def _funding_sources(label, symbols: list[str]) -> dict[str, str]:
    """Normalize only known, complete provenance; pair order is not an input change."""
    if not isinstance(label, str) or not symbols or len(set(symbols)) != len(symbols):
        raise ValueError('missing or invalid funding source')
    if label in ('binance', 'okx'):
        return dict.fromkeys(symbols, label)
    sources = {}
    for pair in label.split():
        parts = pair.split('=')
        if len(parts) != 2 or parts[0] in sources or parts[1] not in ('binance', 'okx'):
            raise ValueError('unknown or ambiguous funding source')
        sources[parts[0]] = parts[1]
    if set(sources) != set(symbols):
        raise ValueError('funding source symbols do not match the experiment')
    return sources


def _funding_comparison(exp: Experiment, state: dict, funding: pd.DataFrame,
                        allow_source: str | None) -> dict:
    try:
        # Only an absent historical field means Binance. Explicit null/unknown is
        # not historical evidence and an unlabelled current frame never defaults.
        dev = state.get('dev_stats', {})
        if not isinstance(dev, dict) or not isinstance(funding, pd.DataFrame):
            raise ValueError('missing or invalid funding provenance')
        before = _funding_sources(dev.get('funding_source', 'binance'), exp.universe)
        after = _funding_sources(funding.attrs.get('funding_source'), exp.universe)
        if list(funding.columns) != exp.universe:
            raise ValueError('funding frame symbols do not match the experiment')
        override = _funding_sources(allow_source, exp.universe) if allow_source is not None else None
    except ValueError as error:
        raise SystemExit(f'{exp.name}: {error}; holdout not evaluated') from error
    if override is not None and override != after:
        raise SystemExit(f'{exp.name}: funding-source override does not match the resolved source; holdout not evaluated')
    changed = before != after
    if changed and override is None:
        raise SystemExit(f'{exp.name}: funding source changed from {_funding_source_label(before)} '
                         f'to {_funding_source_label(after)}; holdout not evaluated '
                         '(--allow-funding-source-change SOURCE records an incomparable, contaminated look)')
    return {'development': _funding_source_label(before), 'holdout': _funding_source_label(after),
            'development_source_assumed': 'funding_source' not in dev,
            'status': 'incomparable' if changed else 'comparable',
            'override': _funding_source_label(override) if override is not None else None}


def _funding_gap(window, funding: pd.DataFrame) -> dict | None:
    """The days of ``window`` priced at the base funding rate (#473), or None when there are none.

    ``Experiment.funding`` prices a symbol's day without a print at ``3 * PERP_BASE_FUNDING`` (before a venue's
    history, or in OKX's archive gap to 2022-01-16) and lists those days in ``attrs['base_rate_dates']``.
    ``base_rate_days`` counts the window's days on that list: the pricing actually used, so an earlier island of
    prints (OKX's September 2021) is not counted although it lies before ``funding_from``, the start of the last
    continuous history (reported alongside; None when a symbol has no prints at all). Conservative: a day counts when
    any symbol lacks a print, including a symbol not yet listed, which had no price to hold."""
    dates = funding.attrs.get('base_rate_dates')
    if dates is None:
        raise ValueError('funding frame has no base_rate_dates (set by Experiment.funding, #473)')
    days = pd.DatetimeIndex(funding.index)
    labels = pd.Index([str(day.date()) for day in days])
    if days.tz is not None:
        days = days.tz_convert(None)
    start, end = window[0], window[1] if len(window) > 1 else None
    inside = days >= pd.Timestamp(start)
    if end:
        inside &= days <= pd.Timestamp(end)
    filled = inside & labels.isin(set(dates))
    if not filled.any():
        return None
    funding_from = funding.attrs.get('funding_from')
    known = isinstance(funding_from, str) and bool(funding_from)
    return {'window': [str(start), str(end) if end else None], 'funding_from': funding_from if known else None,
            'base_rate_days': int(filled.sum()), 'window_days': int(inside.sum())}


def _funding_contaminated(hold: dict) -> bool:
    return bool(hold.get('funding_source_contaminated')
                or hold.get('funding_comparison', {}).get('status') == 'incomparable')


def _funding_stress_unchanged(exp: Experiment, state: dict) -> dict | None:
    """The experiment's ``[funding_stress]`` multipliers (None when off), refused (SystemExit) when they differ from
    the ones the selected development row was priced with (``dev_stats['funding_stress']``; absent means off), #624.
    A cost model edited after develop would make the look incomparable; ``--force`` does not override this,
    re-running develop does."""
    dev = state.get('dev_stats')
    before = dev.get('funding_stress') if isinstance(dev, dict) else None
    now = exp.funding_multipliers()
    if before != now:
        raise SystemExit(f'{exp.name}: [funding_stress] is {now} but development was priced with {before}; '
                         'holdout not evaluated (re-run develop with the current toml)')
    return now


def _look_funding_stress(look: dict) -> dict | None:
    """The ``[funding_stress]`` multipliers a recorded holdout look's stress run was priced with (#624); None when it
    had none (off, or a look from before #624)."""
    stress = look.get('stress')
    return stress.get('funding_stress') if isinstance(stress, dict) else None


def _today() -> date:
    return datetime.now(timezone.utc).date()


# The research-review a holdout look needs (AGENTS.md: look once, after the review): an issue or PR number or its URL.
_REVIEW_REF = re.compile(r'#\d+|https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/\d+(?:[/#][\w/#-]*)?')


def holdout_review(name: str) -> str:
    """The HOLDOUT_REVIEW reference for one holdout look, else refuse (#2184). Every path that computes a holdout
    result calls this before it loads any data: ``holdout`` here and every study's ``--holdout``/``--look``. A forced
    look needs it too: ``--force`` records a contaminated look, it does not waive the review."""
    ref = os.environ.get('HOLDOUT_REVIEW', '').strip()
    if not _REVIEW_REF.fullmatch(ref):
        raise SystemExit(f'{name}: refused: a holdout look needs HOLDOUT_REVIEW set to its research-review '
                         f'(#n or a GitHub issue/PR URL), got {ref!r}')
    return ref


def holdout_refusal(exp: Experiment, state: dict) -> str | None:
    """Why a developed experiment's holdout may not be looked at, else None; ``--force`` lifts neither, and neither
    loads data, writes or changes a saved verdict. Every toml, whatever its ``registered`` date: ``verdict`` applies
    the same develop bar to every toml, so a refused look could only have been a FAIL (tighten-only).

    - #3608: the results file holds a ``verdict`` and no ``holdout`` (a FAIL recorded at development, ADR 0042 B): a
      look would overwrite it, so the row is reopened only by a new pre-registered experiment.
    - #3621: a row not yet looked at whose selected configuration misses its develop bar (``dev_bar_check``:
      ``min_dsr`` and, from ``ADR_0042_FROM``, ``DEV_REPORT_BARS``). A DSR that is not a number, or a check that
      cannot be scored, is a miss, never an error. A row already looked at is left to ``holdout``'s second-look rules:
      a data-fix re-look after a re-developed DSR fell below the bar must run, so ``verdict`` saves the FAIL rather
      than leave the old verdict for ``live.passing()`` to read."""
    if state.get('holdout'):
        return None
    if 'verdict' in state:
        reasons = state.get('reasons') if isinstance(state.get('reasons'), list) else []
        why = f" ({'; '.join(map(str, reasons))})" if reasons else ''
        return (f'the results file already holds verdict {state["verdict"]!r}{why} with no holdout; a closed row is '
                'reopened only by a new pre-registered experiment (#3608)')
    dsr = state.get('dev_dsr')
    if isinstance(dsr, bool) or not isinstance(dsr, (int, float)):
        return f'the develop bar cannot be read: dev DSR {dsr!r} is not a number (#3621)'
    try:
        ok, reason = dev_bar_check(exp, state)
    except Exception as e:  # noqa: BLE001 - a state the check cannot score is a miss, never a look
        return f'the develop bar cannot be scored ({type(e).__name__}: {e}) (#3621)'
    if ok is not True:
        return f'the selected configuration missed its develop bar: {reason}; by its pre-registered rule the holdout ' \
               'is not looked at: re-run develop after a genuine data or develop fix; otherwise a new pre-registered ' \
               'experiment (#3621)'
    return None


def holdout(name: str, force: bool = False, *, allow_funding_source_change: str | None = None) -> dict:
    review = holdout_review(name)
    provenance_start = _checkout_provenance()
    exp = Experiment.load(name)
    _require_gate(exp)
    _backtest_only(exp)
    state = load_state(name)
    if 'selected' not in state:
        raise SystemExit(f'{name}: run develop first')
    if why := holdout_refusal(exp, state):  # before any data loads; --force does not lift it (#3608, #3621)
        raise SystemExit(f'{name}: holdout refused, nothing looked at or written: {why}')
    look = state.get('dev_lookahead')
    _refuse_lookahead(name, look)
    previous = state.get('holdout')
    revised = bool(previous) and previous.get('data_version', 1) != data.DATA_VERSION
    same_config = bool(previous) and previous.get('config') == state['selected']
    # #624: costs do not change after a look (AGENTS.md). A data-fix re-look is clean only when priced with the
    # [funding_stress] the previous look was priced with, even if develop was re-run with a new table since.
    stress_moved = bool(previous) and _look_funding_stress(previous) != exp.funding_multipliers()
    clean_relook = (revised and same_config and previous.get('looks') == 1
                    and not _funding_contaminated(previous) and not previous.get('early_look') and not stress_moved)
    if previous and not force and not clean_relook:
        moved = (f'; its [funding_stress] is now {exp.funding_multipliers()}, but the previous look was priced with '
                 f'{_look_funding_stress(previous)}' if stress_moved else '')
        raise SystemExit(f'{name}: holdout already evaluated at {state["holdout"]["at"]}{moved}; '
                         'a second look contaminates it (use --force to record one anyway)')
    # A pinned holdout (``holdout = [start, end]``, #623) is looked at once its end has passed: the end session is
    # complete only on the next UTC day. A forced earlier look is recorded as contamination and never passes.
    early = None
    if exp.holdout[1]:
        try:
            pinned_end = date.fromisoformat(str(exp.holdout[1]))
        except ValueError:
            raise SystemExit(f'{name}: holdout end {exp.holdout[1]!r} is not a date') from None
        today = _today()
        if today <= pinned_end:
            if not force:
                raise SystemExit(f'{name}: the holdout is pinned to end {pinned_end}; a look on {today} is early and '
                                 'contaminates it (use --force to record one anyway; it can never pass)')
            early = {'on': today.isoformat(), 'pinned_end': pinned_end.isoformat()}
    if allow_funding_source_change is not None and exp.instrument != 'perp':
        raise SystemExit(f'{name}: --allow-funding-source-change applies only to perps')
    try:
        spec_bytes = (EXPERIMENTS / f'{name}.toml').read_bytes()
    except OSError:
        spec_bytes = None
    prices = exp.prices()
    panel_index = prices['close'].index.copy()
    funding_args, comparison, gap, stress = {}, None, None, None
    if exp.instrument == 'perp':
        # Resolve and check before benchmarks, strategies, returns, statistics or
        # state mutations. Base and stress must consume this one resolved frame.
        stress = _funding_stress_unchanged(exp, state)
        funding = exp.funding(panel_index)
        comparison = _funding_comparison(exp, state, funding, allow_funding_source_change)
        signal = _funding_signal_for(exp, panel_index, funding)  # #624, after the source check
        if signal is not None:
            funding_args['funding_signal'] = signal
        gap = _funding_gap(exp.holdout, funding)
        if gap and not force:
            raise SystemExit(f'{name}: on {gap["base_rate_days"]} of {gap["window_days"]} holdout days a symbol has '
                             'no funding print and is priced at the base funding rate (continuous prints from '
                             f'{gap["funding_from"]}); holdout not evaluated (use --force to record a flagged look)')
        funding_args['funding'] = funding
    if look is None:  # developed before the check (#3264): run it now, on the development rows only, after the
        # funding checks and before any benchmark, return or state change
        dev = {key: frame.loc[:exp.dev[1]].copy() for key, frame in prices.items()}
        dev_signal = funding_args.get('funding_signal')
        look = lookahead_check(exp, dev, state['selected'],
                               dev_signal.loc[:exp.dev[1]] if dev_signal is not None else None)
        _refuse_lookahead(name, look)
    bench = exp.benchmark_returns(prices)
    rf = _tbill_or_exit(name)
    config = state['selected']
    if revised:  # retain the old-data result, including forced changed-config re-evaluations
        state.setdefault('previous_holdouts', []).append(previous)
    # A data fix permits a clean re-look only of the configuration originally selected.
    looks = 1 if clean_relook else (previous or {}).get('looks', 0) + 1
    out = {'at': _now(), 'config': config, 'looks': looks, 'data_version': data.DATA_VERSION, 'review': review,
           'lookahead': {key: look[key] for key in ('status', 'reason', 'at') if key in look}}
    early = (previous or {}).get('early_look') or early  # an early look contaminates every later one too
    if early:
        out['early_look'] = early
    if comparison is not None:
        out['funding_comparison'] = comparison
    if gap:
        out['funding_gap'] = gap
    if _funding_contaminated(previous or {}) or _funding_contaminated(out):
        out['funding_source_contaminated'] = True
    baseline_inputs = {}
    for label, bps in (('base', exp.cost_bps), ('stress', exp.stress_cost_bps)):
        # #624: [funding_stress] is a stressed cost: the stress run books it, the base-cost run actual funding. Off
        # (no table, no signal asked for), simulate is called exactly as before.
        extra = {'stress_funding': False} if stress is not None and label == 'base' else {}
        result = simulate(exp, prices, config, bps,
                          baseline_inputs=baseline_inputs if label == 'stress' else None, **funding_args, **extra)
        r = _window(result.net, *exp.holdout)
        out[label] = metrics.summary(r, result.daily, _window(bench, *exp.holdout))
        if comparison is not None:
            out[label].update({key: funding.attrs[key] for key in
                               ('funding_source', 'funding_from') if key in funding.attrs})
        if label == 'stress' and stress is not None:
            out[label]['funding_stress'] = dict(stress)
        if label == 'stress':
            out[label]['excess'] = _excess(name, r, _window(bench, *exp.holdout), rf)
            stress_returns = r.copy()
            out['equity'] = metrics.equity_curve(r)
            for sym in exp.report_benchmarks:  # reporting only; the verdict uses the main benchmark
                other = _window(exp.benchmark_returns(prices, sym), *exp.holdout)
                out.setdefault('vs', {})[sym] = {**metrics.alpha_beta(r, other),
                                                 'benchmark': metrics.summary(other.dropna())}
    out['benchmark'] = metrics.summary(_window(bench.dropna(), *exp.holdout))
    out['benchmark_equity'] = metrics.equity_curve(_window(bench.dropna(), *exp.holdout))
    if comparison is not None and 'cost' in baseline_inputs:
        baseline_inputs['cost']['funding_comparison'] = comparison.copy()
        baseline_inputs['cost']['funding_source_contaminated'] = _funding_contaminated(out)
        if gap:
            baseline_inputs['cost']['funding_gap'] = dict(gap)
    out.update(_evaluation_provenance(provenance_start))
    state['holdout'] = out
    state.pop('holdout_stale', None)
    state['verdict'], state['reasons'] = verdict(exp, state)
    # Record the completed look before auxiliary artifact work. Export failure must
    # never make the already-seen holdout appear unevaluated and permit a new look.
    out['baseline'] = {'status': 'unavailable', 'reason': 'publication_pending'}
    _save_state(name, state)
    try:
        if spec_bytes is None or baseline_inputs.get('error') or not baseline_inputs.get('hashes'):
            raise baselines.BaselineError('source provenance unavailable')
        expected = panel_index[(panel_index >= stress_returns.index[0])
                               & (panel_index >= pd.Timestamp(exp.holdout[0]))]
        if exp.holdout[1]:
            expected = expected[expected <= pd.Timestamp(exp.holdout[1])]
        symbols = list(prices['close'].columns)
        crypto = [symbol in data.CRYPTO for symbol in symbols]
        calendar_kind = ('crypto_24_7_panel' if all(crypto) else
                         'mixed_exchange_day_panel' if any(crypto) else 'exchange_session_panel')
        payload = baselines.build(
            stress_returns, expected, experiment=name, config=config, spec_bytes=spec_bytes,
            evaluation=out, requested_bounds=exp.holdout, cost=baseline_inputs['cost'],
            inputs={'hashes': baseline_inputs['hashes'],
                    'normalization': 'lab.data.panel/_clean; internal gaps carried forward, mixed '
                                     'calendars use exchange days; experiment proxies may be spliced'},
            calendar_kind=calendar_kind)
        if _funding_contaminated(out):
            payload['contaminated'] = True
        out['baseline'] = baselines.publish(payload, RESULTS / 'baselines')
    except Exception as error:
        out['baseline'] = {'status': 'unavailable', 'reason': 'publication_failed',
                           'error_type': type(error).__name__}
    _save_state(name, state)
    return state


def _tbill() -> pd.Series:
    from lab.research import cash_hurdle
    return cash_hurdle.tbill()


def _tbill_or_exit(name: str) -> pd.Series:
    """The 13-week T-bill yield the gate scores against (ADR 0027), read before any holdout statistic exists."""
    try:
        rf = _tbill()
    except Exception as error:
        raise SystemExit(f'{name}: the 13-week T-bill series (ADR 0027) is unavailable ({type(error).__name__}); '
                         'holdout not evaluated') from None
    if rf is None or rf.dropna().empty:
        raise SystemExit(f'{name}: the 13-week T-bill series (ADR 0027) is empty; holdout not evaluated')
    return rf


def _excess(name: str, r: pd.Series, bench: pd.Series, rf: pd.Series) -> dict:
    """``metrics.excess_summary`` of a holdout run; refused, before anything is saved, when the T-bill series does
    not cover the run's dates (so no look is recorded on a half-scored holdout)."""
    from lab.research import cash_hurdle
    r = r.dropna()
    if r.empty:
        return metrics.excess_summary(r, rf, bench)
    _, reason = cash_hurdle.cash_rate(rf, str(r.index[0].date()), str(r.index[-1].date()))
    if reason:
        raise SystemExit(f'{name}: {reason} (ADR 0027 scores the holdout on returns above T-bills); holdout not '
                         'recorded')
    return metrics.excess_summary(r, rf, bench)


RESCORE_TOLERANCE = 0.02  # a re-simulated stress Sharpe must match the saved one this closely


def rescore_excess(name: str, apply: bool = False) -> dict:
    """Add the ADR 0027 statistics to a holdout recorded before them: re-simulate the saved configuration over the
    saved holdout window at stressed cost, check it reproduces the saved stress Sharpe, and score the excess. Not a
    new look: the configuration, window, costs and look count are unchanged. With ``apply`` the excess block and the
    new verdict are saved; without it nothing is written."""
    exp, state = Experiment.load(name), load_state(name)
    _require_gate(exp)
    _backtest_only(exp)
    h = state.get('holdout') or {}
    stress = h.get('stress') or {}
    out = {'experiment': name, 'old_verdict': state.get('verdict')}
    if not stress:
        return out | {'status': 'no holdout'}
    if stress.get('excess'):
        return out | {'status': 'already scored', 'new_verdict': state.get('verdict')}
    if exp.instrument == 'perp':
        return out | {'status': 'not rescored: perps need their recorded funding frame'}
    if h.get('data_version', 1) != data.DATA_VERSION:
        return out | {'status': f"not rescored: holdout data_version {h.get('data_version', 1)} != {data.DATA_VERSION}"}
    prices = exp.prices()
    bench = exp.benchmark_returns(prices)
    rf = _tbill_or_exit(name)
    window = (exp.holdout[0], stress.get('end'))
    r = _window(simulate(exp, prices, h['config'], exp.stress_cost_bps).net, *window)
    again = metrics.sharpe(r.dropna())
    if stress.get('days') is not None and len(r.dropna()) != stress['days']:
        return out | {'status': f"not rescored: {len(r.dropna())} holdout days re-simulated, saved {stress['days']}"}
    if not math.isfinite(again) or abs(again - stress['sharpe']) > RESCORE_TOLERANCE:
        return out | {'status': f"not rescored: stress Sharpe re-simulates to {again:.3f}, saved {stress['sharpe']:.3f}"}
    excess = _excess(name, r, _window(bench, *window), rf)
    trial = {**state, 'holdout': {**h, 'stress': {**stress, 'excess': excess}}}
    new, reasons = verdict(exp, trial)
    out |= {'status': 'applied' if apply else 'dry run', 'new_verdict': new, 'reasons': reasons,
            'raw_sharpe': stress['sharpe'], 'excess_sharpe': excess['sharpe'], 'excess_t': excess['t_stat'],
            'excess_alpha_t': excess.get('alpha_t'), 'rf_mean': excess['rf_mean']}
    if apply:
        trial['verdict'], trial['reasons'] = new, reasons
        trial['holdout'].setdefault('rescored', []).append({'at': _now(), 'by': 'ADR 0027', 'old_verdict': out['old_verdict']})
        _save_state(name, trial)
    return out


# Incubation (added 2026-09-25): a strategy that clears every holdout check except the
# significance of its alpha may trade a small, labelled paper allocation to collect
# forward evidence. It graduates only on forward results and is killed on a sleeve drawdown.
INCUBATION = {'min_holdout_sharpe': 0.5, 'min_alpha_t': 0.5, 'allocation': 0.10,
              'forward_months_to_graduate': 6, 'kill_drawdown': -0.25}


def dev_bar_check(exp: Experiment, state: dict) -> tuple[bool, str]:
    """The gate's development check: the selected configuration's DSR against the experiment's pre-registered bar
    (``promotion['min_dsr']``), and its reason line. ``verdict`` and ``board_verdict`` both use it, so the develop
    bar is one rule.

    ADR 0042 B (#3586): a toml that sets ``DEV_REPORT_BARS`` must clear each of them too (``dev_report_bars``). Each
    only adds a check, so such a toml can fail where it would have passed and never the other way; when one is
    missed the reason line names only the missed bars. Without them the check and its line are as before."""
    bar = exp.promotion['min_dsr']
    over = ' over T-bills' if state.get('dev_dsr_basis') == OVER_TBILLS else ''  # ADR 0042 A
    extra = dev_report_bars(exp, state)
    if not extra:
        return state['dev_dsr'] >= bar, f"dev DSR{over} {state['dev_dsr']:.2f} vs {bar} ({state['trials']} trials)"
    dsr = state.get('dev_dsr')
    if isinstance(dsr, bool) or not isinstance(dsr, (int, float)):  # a hand-edited state: a FAIL, never an error
        checks = [(False, f'dev DSR{over} {dsr!r} is not a number vs {bar}')]
    else:
        checks = [(dsr >= bar, f"dev DSR{over} {dsr:.2f} vs {bar} ({state.get('trials')} trials)")]
    checks += extra
    missed = [line for ok, line in checks if ok is not True]
    return not missed, '; '.join(missed or [line for _, line in checks])


def _finite(value) -> bool:
    return _real(value) and math.isfinite(value)


def dev_report_bars(exp: Experiment, state: dict) -> list[tuple[bool, str]]:
    """ADR 0042 B (#3586): (cleared, line) for each ``DEV_REPORT_BARS`` key ``exp`` sets, [] when it sets none.
    Read from the saved ``dev_stats``, ``dev_excess`` and ``dev_benchmark`` blocks (units at ``DEV_REPORT_BARS``); a
    missing block or value, a NaN or an infinity is a miss, never a pass and never an error."""
    promotion = exp.promotion if isinstance(exp.promotion, dict) else {}
    if not any(key in promotion for key in DEV_REPORT_BARS):
        return []
    block = {key: state.get(key) if isinstance(state.get(key), dict) else {}
             for key in ('dev_stats', 'dev_excess', 'dev_benchmark')}
    out = []
    if 'min_dev_excess_over_cash' in promotion:
        want = promotion['min_dev_excess_over_cash']
        cagr, rf = block['dev_stats'].get('cagr'), block['dev_excess'].get('rf_mean')
        if _finite(want) and _finite(cagr) and _finite(rf):
            got = cagr - rf
            out.append((got >= want, f'dev CAGR over T-bills {got:+.2%}/yr vs {want:+.2%} (min_dev_excess_over_cash)'))
        else:
            out.append((False, f'dev CAGR over T-bills not scored (dev_stats cagr {cagr!r}, dev_excess rf_mean '
                               f'{rf!r}) vs {want!r} (min_dev_excess_over_cash)'))
    if 'min_dev_sharpe_vs_benchmark' in promotion:
        want = promotion['min_dev_sharpe_vs_benchmark']
        sharpe, bench = block['dev_stats'].get('sharpe'), block['dev_benchmark'].get('sharpe')
        if _finite(want) and _finite(sharpe) and _finite(bench):
            out.append((sharpe - bench >= want, f'dev Sharpe {sharpe:.2f} vs {exp.benchmark} {bench:.2f} + {want:g} '
                                                '(min_dev_sharpe_vs_benchmark)'))
        else:
            out.append((False, f'dev Sharpe against {exp.benchmark} not scored (dev_stats sharpe {sharpe!r}, '
                               f'dev_benchmark sharpe {bench!r}) vs + {want!r} (min_dev_sharpe_vs_benchmark)'))
    return out


def verdict(exp: Experiment, state: dict) -> tuple[str, list[str]]:
    bar, h = exp.promotion, state['holdout']['stress']
    # ADR 0027: Sharpe, t and alpha are scored on returns above T-bills once the look carries them; a look recorded
    # before then keeps its raw-return statistics until ``rescore_excess`` adds them (no new look). Excess alpha is
    # raw alpha + rf x (beta - 1), so it would credit a beta above 1 with unfinanced leverage: alpha t is the lower
    # of the two, and the change can only tighten the gate.
    x = h.get('excess')
    raw_alpha_t = h.get('alpha_t') or 0
    sharpe, t, alpha_t, beta = ((x['sharpe'], x['t_stat'], min(raw_alpha_t, x.get('alpha_t') or 0), x.get('beta'))
                                if x else (h['sharpe'], h['t_stat'], raw_alpha_t, h.get('beta')))
    over = ' over T-bills' if x else ''
    checks = [
        ('dsr', *dev_bar_check(exp, state)),
        ('sharpe', sharpe >= bar['min_holdout_sharpe'], f"holdout Sharpe{over} {sharpe:.2f} vs {bar['min_holdout_sharpe']}"),
        ('t', t >= bar['min_holdout_t'], f"holdout t{over} {t:.2f} vs {bar['min_holdout_t']}"),
        ('dd', h['max_dd'] >= bar['max_holdout_dd'], f"holdout max DD {h['max_dd']:.1%} vs {bar['max_holdout_dd']:.0%}"),
        ('days', h['days'] >= bar['min_holdout_days'], f"holdout days {h['days']} vs {bar['min_holdout_days']}"),
        ('alpha', alpha_t >= bar['min_holdout_alpha_t'],
         f"holdout alpha t{over} {alpha_t:.2f} vs {bar['min_holdout_alpha_t']} (beta {beta or 0:.2f})"),
    ]
    failed = [(key, msg) for key, ok, msg in checks if not ok]
    single_look = state['holdout']['looks'] == 1
    if _funding_contaminated(state['holdout']):
        failed.append(('funding_source', 'holdout funding source changed; incomparable, contaminated evidence'))
    if not single_look:
        failed.append(('looks', f"holdout viewed {state['holdout']['looks']} times"))
    early = state['holdout'].get('early_look')
    if early:
        failed.append(('pinned_end', f"holdout viewed on {early.get('on')} before its pinned end "
                                     f"{early.get('pinned_end')}; contaminated"))
    if not failed:
        return 'PASS', [msg for _, _, msg in checks]
    if ([k for k, _ in failed] == ['alpha'] and alpha_t >= INCUBATION['min_alpha_t']
            and sharpe >= INCUBATION['min_holdout_sharpe']):
        return 'INCUBATE', [msg for _, msg in failed] + [
            f"incubation: {INCUBATION['allocation']:.0%} paper allocation; graduates after "
            f"{INCUBATION['forward_months_to_graduate']} months of positive forward results, killed at a "
            f"{INCUBATION['kill_drawdown']:.0%} sleeve drawdown"]
    return 'FAIL', [msg for _, msg in failed]


DEVELOP_BAR = 'develop bar'  # ``verdict_reason`` of an experiment stopped at development (#360)


def has_holdout_result(state: dict) -> bool:
    """Whether the results file holds a holdout look's result: a ``holdout`` with its stressed-cost run (``stress``),
    which ``holdout`` always writes and ``live.holdout_sharpe`` weights by. A PASS or INCUBATE without one can only
    come from a hand edit (``holdout_refusal`` refuses its look, #3608), so ``live.passing()`` does not trade it
    (#3635); the leaderboard still shows the saved verdict (``board_verdict``)."""
    h = state.get('holdout')
    return isinstance(h, dict) and isinstance(h.get('stress'), dict)


def board_verdict(exp: Experiment, state: dict) -> tuple[str, list[str], dict]:
    """(verdict, reasons, extra row fields) the leaderboard shows for a developed backtest experiment.

    Derived only; nothing is written to the results file. With a holdout, or a verdict already saved, the saved
    verdict and reasons are unchanged (DEVELOPED when none was saved). Without either, a selected configuration
    below the develop bar (``dev_bar_check``) is FAIL with ``verdict_reason`` 'develop bar', the observed DSR and
    the bar: by the pre-registered rule its holdout is never run, so it is not in progress (#360). At or above
    the bar it stays DEVELOPED, awaiting its one holdout look. Only a DEVELOPED row can change, and only to FAIL,
    so nothing becomes PASS or INCUBATE (``lab.trading.live`` reads the saved verdict). A DSR that is not an int or float
    (None, a string or a bool, from a hand-edited file) is left as saved rather than breaking the leaderboard. A
    float NaN is a float: it fails the gate's ``>=`` comparison, so it shows FAIL 'develop bar' (reason
    ``dev DSR nan vs <bar>``), as ``verdict`` would FAIL it after a holdout.

    ADR 0042 B (#3586), for a toml that sets ``DEV_REPORT_BARS``: the develop bar comes first. A missed one (a
    missing block or a DSR that is not a number included) shows FAIL 'develop bar' whatever was saved: with no
    holdout, or over a saved verdict or holdout that is not already FAIL (``verdict`` FAILs it on the same 'dsr'
    check, so the two agree); a saved FAIL keeps its own reasons. A cleared one shows the saved verdict, as before.
    """
    saved = state.get('verdict', 'DEVELOPED'), state.get('reasons', []), {}
    dsr = state.get('dev_dsr')
    looked = bool(state.get('holdout')) or 'verdict' in state
    if dev_report_bars(exp, state):
        if saved[0] == 'FAIL' and looked:
            return saved
    elif looked or isinstance(dsr, bool) or not isinstance(dsr, (int, float)):
        return saved
    ok, reason = dev_bar_check(exp, state)
    if ok:
        return saved
    why = ('stopped at development, holdout not run (pre-registered)' if not looked else
           f'missed at development (pre-registered), so the saved {saved[0]} does not stand')
    return 'FAIL', [reason, f'{DEVELOP_BAR}: {why}'], {
        'verdict_reason': DEVELOP_BAR, 'dev_bar': exp.promotion['min_dsr'],
        **{key: exp.promotion[key] for key in DEV_REPORT_BARS if key in exp.promotion}}


def reassess() -> dict[str, str]:
    """Recompute verdicts from stored holdout statistics (no new holdout look). Refused, before anything is written,
    when an experiment with a holdout breaks the registry gate (``gate_problems``)."""
    names = [name for name in list_experiments() if load_state(name).get('holdout')]
    refused = {name: problems for name in names if (problems := gate_problems(Experiment.load(name)))}
    if refused:
        raise SystemExit('reassess refused by the registry gate (#623): '
                         + '; '.join(f'{name}: {"; ".join(problems)}' for name, problems in refused.items()))
    out = {}
    for name in names:
        state = load_state(name)
        state['verdict'], state['reasons'] = verdict(Experiment.load(name), state)
        _save_state(name, state)
        out[name] = state['verdict']
    return out


STUDY_VERDICT = {'edge': 'PASS', 'no edge': 'FAIL', 'inconclusive': 'FAIL'}


def study_row(exp: 'Experiment') -> dict:
    """Leaderboard row of a Kalshi study experiment, read from its study's results file."""
    path = RESULTS / f'{exp.study}.json'
    res = json.loads(path.read_text()) if path.exists() else {}
    trials = trial_count(exp.name)
    hold = (res.get('holdout') or {}).get('selected') or {}
    reasons = [(res.get('summary') or {}).get('verdict_reason')]
    if hold.get('summary_line'):  # studies whose unit is not USD per contract (daily-return crypto studies)
        reasons.append(hold['summary_line'])
    elif hold:
        reasons.append(f"holdout: {hold.get('events')} independent events, net {hold.get('mean_pnl')} USD/contract "
                       f"after stressed costs, t {hold.get('t_event')} (event-clustered)")
    return {'experiment': exp.name, 'strategy': exp.strategy, 'hypothesis': exp.hypothesis, 'universe': exp.universe,
            'verdict': STUDY_VERDICT.get(res.get('verdict'), 'NOT_RUN'), 'reasons': [r for r in reasons if r],
            'trials': trials, 'selected': (res.get('rules') or {}).get('selected'),
            'holdout_t': hold.get('t_event') if hold.get('t_event') is not None else hold.get('t_stat'),
            'holdout_start': exp.holdout[0], 'benchmark': exp.benchmark, 'live': exp.live, 'notes': exp.notes,
            'kind': exp.kind, 'study': exp.study, 'stale': bool(res.get('contaminated'))}


def robustness_fields(exp: Experiment, state: dict, trials: list[dict]) -> dict:
    """The leaderboard's robustness diagnostics (#2700), computed from what is stored, never a new look or a bar:
    ``dev_neighbours`` (saved by develop, else from the experiment's trial rows of its current grid) and
    ``drawdown_bootstrap`` of the stressed holdout and development returns (``lab.research.robustness``), and
    (#3092) ``dev_grid_edge`` (saved by develop, else from the stored selection) and ``dev_random_entry`` (saved by
    develop only: None for an experiment not developed since). They are report-only, so one that raises is recorded on its own row (``None``, or the holdout's ``reason``) and never
    breaks the board or touches a verdict (#2715)."""
    near = state.get('dev_neighbours')
    if near is None and isinstance(state.get('selected'), dict):
        try:
            configs = {json.dumps(c, sort_keys=True, default=str) for c in exp.configs()}
            rows = [r for r in trials if r.get('experiment') == exp.name and isinstance(r.get('config'), dict)
                    and json.dumps(r['config'], sort_keys=True, default=str) in configs]
            near = robustness.grid_neighbours(exp.grid, rows).get(json.dumps(state['selected'], sort_keys=True,
                                                                             default=str))
        except Exception:  # report-only: no neighbours shown rather than no leaderboard
            near = None
    try:
        held = robustness.holdout_drawdown(state.get('holdout') or {}, RESULTS)
    except Exception as e:  # report-only: the reason is shown on the row rather than no leaderboard
        held = {'source': None, 'reason': f'{type(e).__name__}: {e}'[:200]}
    edge = state.get('dev_grid_edge')
    if edge is None and isinstance(state.get('selected'), dict):
        try:  # #3092: from the stored selection and the current grid, no new run
            edge = robustness.grid_edge(exp.grid, state['selected'])
        except Exception:  # report-only, as above
            edge = None
    return {'dev_neighbours': near, 'drawdown_bootstrap': {'holdout': held, 'dev': state.get('dev_drawdown')},
            'dev_grid_edge': edge, 'dev_random_entry': state.get('dev_random_entry')}


def leaderboard(write: bool = True) -> dict:
    """Every experiment's row; ``write`` (the default) also saves it to results/leaderboard.json."""
    from lab.research.studies import desk_reality_check as reality  # report-only luck hurdle (#2797); never a verdict
    rows, trials, luck = [], _trial_rows(), reality.board_targets()
    for name in list_experiments():
        try:  # one malformed spec is an ERROR row, not a broken leaderboard
            exp = Experiment.load(name)
        except Exception as e:
            rows.append({'experiment': name, 'verdict': 'ERROR', 'reasons': [f'{type(e).__name__}: {e}'[:200]]})
            continue
        problems = gate_problems(exp)
        if problems:  # refused by the tighten-only rules (#623): never shown with a verdict it could not earn
            rows.append({'experiment': name, 'verdict': 'ERROR',
                         'reasons': [f'refused by the registry gate: {p}' for p in problems]})
            continue
        if exp.kind != 'backtest':
            rows.append(study_row(exp))
            continue
        warnings = {'gate_warnings': w} if (w := gate_warnings(exp)) else {}
        s = load_state(name)
        if not s:
            rows.append({'experiment': name, 'verdict': 'NOT_RUN', **warnings})
            continue
        h = s.get('holdout', {})
        shown, reasons, extra = board_verdict(exp, s)
        rows.append({
            'experiment': name, 'strategy': s['strategy'], 'hypothesis': s['hypothesis'],
            'universe': s['universe'], 'verdict': shown, 'reasons': reasons,
            'trials': s['trials'], 'selected': s['selected'], 'dev_dsr': s['dev_dsr'], **extra,
            'dev_sharpe': s['dev_stats']['sharpe'], 'dev_cagr': s['dev_stats']['cagr'],
            'holdout_sharpe': h.get('stress', {}).get('sharpe'), 'holdout_cagr': h.get('stress', {}).get('cagr'),
            'holdout_excess_sharpe': (h.get('stress', {}).get('excess') or {}).get('sharpe'),
            'holdout_max_dd': h.get('stress', {}).get('max_dd'), 'holdout_t': h.get('stress', {}).get('t_stat'),
            'holdout_alpha': h.get('stress', {}).get('alpha_ann'), 'holdout_beta': h.get('stress', {}).get('beta'),
            'benchmark': s['benchmark'], 'benchmark_sharpe': h.get('benchmark', {}).get('sharpe'),
            'holdout_start': s['holdout_window'][0], 'holdout_end': h.get('stress', {}).get('end'),
            'equity': h.get('equity'), 'benchmark_equity': h.get('benchmark_equity'),
            'stale': s.get('holdout_stale', False), 'live': exp.live,
            'notes': exp.notes, **robustness_fields(exp, s, trials),
            'luck_hurdle': reality.board_field(name, shown, h.get('at'), luck), **warnings,
        })
    board = {'generated_at': _now(), 'experiments': rows,
             'total_trials': len(distinct_trials(trials))}
    if write:
        (RESULTS / 'leaderboard.json').write_text(json.dumps(board, indent=1, default=str) + '\n')
    return board
