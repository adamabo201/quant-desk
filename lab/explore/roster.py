"""Explore-tier rosters: loader, validator and luck benchmark (user decision 2026-09-28; lab/explore/PROTOCOL.md).

An explore cohort forward-trades FAIL, unrun or newly pre-registered strategies on paper or demo, even at an expected
loss, to learn how they behave while held. Its records are "exploration, not evidence". Nothing here reads or writes
``trials.jsonl``, the leaderboard or ``registry.verdict``, and no explore record changes a verdict, the gate or a live
allocation.

A member is promoted only by one new pre-registered experiment per cohort. Its forward holdout is at least 126 sessions
(the owner's decision, which lowers INCUBATE's entry holdout requirement from 250 to 126 days for explore promotions), and the
desk records it as reaching INCUBATE only, pending the owner's confirmation of that reading. The experiment's ``[promotion]``
table is ``promotion_override(N)``, so ``registry.verdict`` itself enforces the days, the INCUBATE cap and the cohort's
simulated t bar. The experiment is registered in the member's roster ``promotion`` table with its toml and pins its
holdout end, so its one look is at a date fixed in advance; every promotion-shaped spec must be registered. The roster
registration is a record, not the gate (section 4 of the protocol).

Offline and deterministic. The module reads committed files only: the roster, ``lab/experiments/*.toml``,
``lab/results/<name>.json``, and the daily engine's ``lab.strategies.library`` tables. It reads local git history to check a
promotion claim's recorded commits, where that history exists. Dates are arguments. It never reads the clock or the
network, and it writes nothing. ``merge_anchor_problems`` checks a claim against GitHub's record of the PR that merged
the promotion toml; its caller fetches that record.

- ``load(path)``: a roster (``lab/explore/cohort-*.toml``) or the sleeve cards (``lab/explore/sleeve-cards.toml``).
- ``admission()``: the mechanical admission rule over every committed spec, with the reasons each one is out.
- ``problems(roster, trading=False)``: every way a roster breaks the protocol. ``validate`` raises ``RosterError``
  listing them. ``trading=True`` is the check the explore trader passes before any order; it also refuses an unset or
  inconsistent start date.
- ``tradeable(roster)``: the members the trader may trade now (``readiness`` finds no blocker).
- ``card_problems(cards)``: the same checks for the PASS/INCUBATE strategy cards, which are not explore members.
- ``member_config(member)``: the only source of a member's strategy parameters for the explore trader.
- ``expected_max``, ``max_quantile`` and ``luck_table``: the best of N zero-edge members (normal approximation).
- ``promotion_t_bar``, ``promotion_override`` and ``simulated_t_bars``: the promotion bar, simulated for the registry's
  own holdout statistic (``hac_t_rows``, ``simulate_zero_edge_t``).
- ``forward_expectation`` and ``p_kill``: a card's model estimates (GBM at the holdout Sharpe and vol).
- ``equal_risk_sizes``, ``cohort_sizes``, ``max_long_gross`` and ``max_gross``: the decided sizing rule.

``python -m lab.explore.roster`` validates the committed roster and cards and prints the cohort and luck tables.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import subprocess
import tomllib
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import NormalDist

import numpy as np

from lab.calendars import nyse as nyse_calendar
from lab.paths import LAB

EXPLORE = LAB / 'explore'
EXPERIMENTS = LAB / 'experiments'
RESULTS = LAB / 'results'
ROSTER = EXPLORE / 'cohort-2026-10.toml'
CARDS = EXPLORE / 'sleeve-cards.toml'

SCHEMA = 1
LABEL = 'exploration, not evidence'
EARLY_SIGNAL = 'early signal'          # a close-executed member's signal, computed before the close (AGENTS.md)
COMPLETED_BARS = 'completed bars'      # next_open members decide on completed daily bars only
ADMISSION_RULE = 'mechanical-v1'
BOX_SESSIONS = 126                     # NYSE sessions from the start to the fixed review date (session 1 = start)
YEAR_SESSIONS = 252
BOX_YEARS = BOX_SESSIONS / YEAR_SESSIONS
BOX_STEPS = {'alpaca-explore': 126,    # daily marks over the box: NYSE sessions,
             'crypto-demo': 183}       # or UTC days (126 sessions span about 183 calendar days)
MODEL = 'GBM at the holdout Sharpe and vol, marked daily (model estimate)'
BAND = 0.90                            # two-sided band on the forward return over the box
TOLERANCE = 5e-5                       # derived card numbers are stored rounded to 4 decimals
TRADED_EXECUTION = ('next_open', 'close')  # 'legs' is unsupported live (lab.trading.live.strategy_targets)
GATED = ('PASS', 'INCUBATE')           # trade on the strategy account (or are validation references), never here
SOURCES = ('results', 'forward-only')
VENUES = {'alpaca-explore': 'stock', 'crypto-demo': 'crypto'}
COMPARATORS = ('cash', 'spy', 'passive-6040', 'passive-crypto')
ROLES = frozenset({'diversifier', 'hedge', 'regime flag', 'carry', 'momentum', 'mean reversion', 'seasonality',
                   'event', 'factor'})
CARD_FIELDS = ('mechanism', 'who_pays', 'works_when', 'fails_when', 'role', 'useful_for', 'learn')
HOLDOUT_FIELDS = ('start', 'end', 'days', 'sharpe', 't_stat', 'vol', 'cagr', 'max_dd', 'alpha_t', 'beta')
EXPECTED_FIELDS = ('sharpe', 'vol', 'years', 'steps', 'mean', 'median', 'band_lo', 'band_hi', 'p_loss', 'p_kill')
FROZEN_SPEC = {'universe': [], 'signal_symbols': [], 'proxies': {}, 'instrument': 'spot'}  # traded inputs, defaults
READINESS = ('ready', 'partial', 'recorder-needed', 'loader-needed', 'blocked')
PLAN_KINDS = ('backtest-first', 'forward-only')

# User decision 2026-09-28 on #507's proposals (AGENTS.md, explore tier). The validator refuses any other value, so a
# change needs a new decision and a change here, never a roster edit alone.
DECIDED = '2026-09-28'
MEMBER_KILL = -0.20                      # per member, from its peak; latched and flattened, only the user clears it
TIER_PAUSE = -0.10                       # a venue book 10% below its peak pauses new entries and adds
ACCOUNT_LONG_MAX = 1.0                   # long exposure of an account: at most 100%, no borrowing for longs
COHORT_LONG = {'alpaca-explore': 0.95,   # the explore account's cohort share; sizing detail within the decision:
               'crypto-demo': 1.0}       # the same-day AI sleeve trades 5% of the same account (AGENTS.md)
RESERVED = {'alpaca-explore': {'ai-same-day': 0.05}, 'crypto-demo': {}}
MEMBER_CAP = {'alpaca-explore': 0.10,    # at most 10% of the explore account per member
              'crypto-demo': 1.0}        # the crypto members split their own budget by equal risk
CRYPTO_BUDGET_ENV = 'EXPLORE_CRYPTO_BUDGET_USD'
CRYPTO_BUDGET_USD = 5000                 # separate from PERPS_BUDGET_USD
PROMOTION_TIER = 'INCUBATE'             # the rule in force (AGENTS.md, ADR 0007): never straight to PASS
PROMOTION_SESSIONS = 126                 # the owner's decision ("Faster: 126 days")
PROMOTION_FWER = 0.05                    # desk safeguard: family-wise error of the cohort's promotion bar (section 4)
DEFAULT_HOLDOUT_DAYS = 250               # registry.DEFAULT_PROMOTION's days and t (a test pins them; no registry
DEFAULT_HOLDOUT_T = 1.0                  # import here): a spec that lowers either is a promotion experiment
# The promotion bar (a desk safeguard added in QA of #507, not a user decision): the holdout t the registry's own
# statistic (lab.research.metrics.newey_west_t) must reach so that the chance any of N zero-edge members clears it is at most
# PROMOTION_FWER. T_BARS[N - 1] is the 0.95^(1/N) quantile of that statistic over T_BAR_SESSIONS iid N(0, 1) daily
# returns, simulated (simulated_t_bars: T_BAR_DRAWS draws, seed T_BAR_SEED): the upper end of its ±2 standard-error
# order-statistic band, rounded up to 0.01. The bar falls with the holdout's length, so the shortest allowed holdout's
# value applies to every length. Regenerate with ``simulated_t_bars()`` (about 25 seconds); never edit by hand.
T_BAR_SESSIONS = PROMOTION_SESSIONS
T_BAR_DRAWS = 20_000_000
T_BAR_SEED = 20260929
T_BAR_CHUNK = 100_000
T_BARS = (1.73, 2.07, 2.25, 2.38, 2.48, 2.56, 2.62, 2.67, 2.72, 2.77,   # N = 1 .. 10
          2.80, 2.84, 2.87, 2.90, 2.93, 2.95, 2.98, 3.00, 3.02, 3.04,   # N = 11 .. 20
          3.06, 3.08, 3.09, 3.11, 3.12, 3.14, 3.15, 3.17, 3.18, 3.19,   # N = 21 .. 30 (cohort 1: N = 27, 3.15)
          3.21, 3.22, 3.23, 3.24, 3.25, 3.26, 3.27, 3.28, 3.29, 3.30,   # N = 31 .. 40
          3.31, 3.32, 3.33, 3.34, 3.34, 3.35, 3.36, 3.37, 3.38, 3.38)   # N = 41 .. 50
# Cohort 1 (N = 27) from that run: estimate 3.1452, MC standard error 0.0019 (band 3.1414 to 3.1490), published 3.15,
# simulated family-wise error at 3.15 4.94%. The Šidák-normal bar it replaces, 2.8946, gives about 9.4% at 126 sessions.


def promotion_t_bar(n: int) -> float:
    """The holdout t a promotion experiment must reach in a cohort of ``n`` members (``T_BARS``). It is the value the
    promotion toml's ``[promotion] min_holdout_t`` carries, so ``registry.verdict`` enforces it."""
    if not 1 <= n <= len(T_BARS):
        raise ValueError(f'no simulated promotion bar for a cohort of {n}; extend T_BARS with simulated_t_bars()')
    return T_BARS[n - 1]


def promotion_override(n: int) -> dict:
    """The promotion experiment's ``[promotion]`` table, exactly, for a cohort of ``n`` members.
    ``registry.Experiment.load`` merges it over ``DEFAULT_PROMOTION``, so ``registry.verdict`` (which ``live.passing``
    reads) enforces all three fields; the roster's claim is only a record.

    - ``min_holdout_days = 126`` is the owner's decision: it lowers INCUBATE's entry holdout requirement from 250 to 126 days.
    - ``min_holdout_alpha_t = inf`` makes the alpha check unpassable, so ``verdict()`` can return INCUBATE (its only
      branch with a failed check: alpha t >= ``INCUBATION['min_alpha_t']`` and Sharpe >=
      ``INCUBATION['min_holdout_sharpe']``) but never PASS.
    - ``min_holdout_t`` raises DEFAULT_PROMOTION's 1.0 to the cohort bar (``promotion_t_bar``).

    Every other DEFAULT_PROMOTION bar stays. Each field only raises a bar except the days, which is the decision."""
    return {'min_holdout_days': PROMOTION_SESSIONS, 'min_holdout_alpha_t': math.inf,
            'min_holdout_t': promotion_t_bar(n)}

# Readiness: what stops a member from trading now, derived from its strategy, config and venue. A blocker clears only by
# changing the code that derives it, once the missing piece exists (the trader, a data path, a venue).
ALT_DATA_STRATEGIES = frozenset({'news_drift', 'factor_score'})
NEXT_ROW_STRATEGIES = frozenset({'turn_of_month', 'pre_fomc'})
NOT_READY = {
    'alt-data': 'needs a production cache of alternative data (Benzinga news or SEC XBRL panels); an empty cache does '
                'not raise, it trades a wrong book',
    'next-row-calendar': 'its signal reads the next row of the price index, which a live panel does not have, so it '
                         'never enters; it needs the next NYSE session fed from lab/calendars/nyse.py',
    'exit-overlay': 'its config carries an ATR exit rule (exit_* keys); lab.trading.live.strategy_targets passes config keys '
                    'straight to the strategy, so the explore trader must split and apply the rule first',
    'venue-pending': 'the crypto demo-venue spot path is not built: venue census (W7a) and the Correction 3 '
                     'prerequisites',
}
EXIT_KEYS = frozenset({'exit_tp', 'exit_trigger', 'exit_atr_window', 'exit_trailing', 'exit_atr', 'exit_cooloff',
                       'exit_k'})  # lab.trading.exits.ExitRule.config_keys()
HALF_BOOK = frozenset({'xs_momentum_ls', 'high52_ls', 'st_reversal_ls', 'sector_rs_ls'})  # 0.5 of capital a side

# Admission reason codes: every one that applies is recorded, so an exclusion never depends on check order.
REASONS = {
    'study': 'not a daily-engine backtest (a study or diagnostic with its own module)',
    'no-holdout': 'no completed holdout look: unrun, so only a forward-only member with its own pre-registration',
    'contaminated': 'holdout looked at more than once, stale or funding-contaminated',
    'gated': 'PASS or INCUBATE: trades on the strategy account or is a validation reference, not explore',
    'not-fail': 'a holdout verdict other than FAIL',
    'legs': "'legs' execution is unsupported live",
    'perps': 'perpetual futures: a directional perps strategy must pass the research gate first (AGENTS.md)',
    'unroutable': 'the traded universe does not route to one explore venue',
    'unknown-strategy': 'the strategy is not registered in the daily engine',
}
_TICKER = re.compile(r'^[A-Z][A-Z0-9.]{0,6}$')  # a US equity/ETF symbol as lab.data.loaders and Alpaca write it
_SHA = re.compile(r'^[0-9a-f]{40}$')
_NORMAL = NormalDist()


class RosterError(ValueError):
    """A roster or card file that breaks the protocol; ``problems`` lists every reason."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__('explore roster refused:\n- ' + '\n- '.join(self.problems))


# ---------------------------------------------------------------- files

def load(path: Path | str = ROSTER) -> dict:
    return tomllib.loads(Path(path).read_text())


def _results(name: str, results_dir: Path) -> dict | None:
    path = Path(results_dir) / f'{name}.json'
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text())
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def _spec(name: str, experiments_dir: Path) -> dict | None:
    path = Path(experiments_dir) / f'{name}.toml'
    try:
        return tomllib.loads(path.read_text()) if path.exists() else None
    except tomllib.TOMLDecodeError:
        return None


def _canon(value) -> str:
    """Exact comparison: key order ignored, types kept (1 and 1.0 differ, as they do to a strategy)."""
    return json.dumps(value, sort_keys=True)


def _date(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def frozen_spec(spec: dict) -> dict:
    """The traded inputs of a spec that the roster freezes beside its config."""
    return {key: spec.get(key, default) for key, default in FROZEN_SPEC.items()}


# ---------------------------------------------------------------- admission (mechanical-v1)

def venue_for(universe: list[str], crypto=None) -> str | None:
    """The explore venue a traded universe routes to: every symbol a US equity/ETF (the Alpaca explore account) or
    every symbol a crypto spot pair (demo venue). Mixed or unknown symbols route nowhere."""
    if crypto is None:
        from lab.data.loaders import CRYPTO as crypto
    if not universe:
        return None
    if all(s in crypto for s in universe):
        return 'crypto-demo'
    if all(isinstance(s, str) and _TICKER.match(s) for s in universe):
        return 'alpaca-explore'
    return None


def admission(experiments_dir: Path = EXPERIMENTS, results_dir: Path = RESULTS) -> dict[str, dict]:
    """Every committed spec under the mechanical admission rule: ``{name: {'reasons': [...], 'verdict', 'strategy',
    'execution', 'venue', 'kind'}}``. Empty ``reasons`` means admitted, which requires the verdict to be FAIL. The rule
    reads executability and governance only, never holdout performance. Choosing members on the already-seen holdout
    is the cherry-pick the luck benchmark warns about."""
    from lab.strategies.library import EXECUTION  # the daily engine's registry: imports pandas, still offline
    from lab.data.loaders import CRYPTO
    out = {}
    for path in sorted(Path(experiments_dir).glob('*.toml')):
        name, spec = path.stem, tomllib.loads(path.read_text())
        state = _results(name, results_dir) or {}
        kind = spec.get('kind', 'backtest')
        strategy = spec.get('strategy')
        execution = EXECUTION.get(strategy)
        venue = venue_for(spec.get('universe') or [], CRYPTO)
        reasons = []
        if kind != 'backtest':
            reasons.append('study')
        else:
            hold = state.get('holdout') or {}
            if not hold or 'selected' not in state or 'verdict' not in state:
                reasons.append('no-holdout')
            else:
                if (hold.get('looks') != 1 or state.get('holdout_stale') or hold.get('funding_source_contaminated')
                        or (hold.get('funding_comparison') or {}).get('status') == 'incomparable'
                        or hold.get('early_look')):  # a forced look before a pinned end stays contaminated (#653)
                    reasons.append('contaminated')
                if state['verdict'] in GATED:
                    reasons.append('gated')
                elif state['verdict'] != 'FAIL':
                    reasons.append('not-fail')
                elif any(r.get('old_verdict') in GATED for r in hold.get('rescored') or []):
                    reasons.append('rescored')  # ADR 0027 moved a seen PASS/INCUBATE to FAIL: never an explore pick
            if execution is None:
                reasons.append('unknown-strategy')
            elif execution not in TRADED_EXECUTION:
                reasons.append('legs')
            if spec.get('instrument', 'spot') != 'spot':
                reasons.append('perps')
            if venue is None:
                reasons.append('unroutable')
        out[name] = {'reasons': reasons, 'verdict': state.get('verdict'), 'strategy': strategy,
                     'execution': execution, 'venue': venue, 'kind': kind}
    return out


# ---------------------------------------------------------------- luck benchmark

_GRID_STEP = 1e-3
_GRID_HALF = 10_000  # z in [-10, 10]


@lru_cache(maxsize=1)
def _grid() -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...], tuple[int, ...]]:
    zs = tuple(i * _GRID_STEP for i in range(-_GRID_HALF, _GRID_HALF + 1))
    pdf = tuple(math.exp(-z * z / 2) / math.sqrt(2 * math.pi) for z in zs)
    cdf = tuple(0.5 * math.erfc(-z / math.sqrt(2)) for z in zs)
    simpson = tuple(1 if i in (0, 2 * _GRID_HALF) else (4 if i % 2 else 2) for i in range(2 * _GRID_HALF + 1))
    return zs, pdf, cdf, simpson


@lru_cache(maxsize=None)
def expected_max(n: int) -> float:
    """E[max of n independent standard normals] = ∫ z · n φ(z) Φ(z)^(n-1) dz (Simpson's rule on [-10, 10], step 0.001).

    Each zero-edge member's t-statistic after T sessions is about N(0, 1), so this is the t the best of n
    zero-edge members shows by luck alone, whatever T is. The registry's HAC t has heavier tails over a short holdout
    (about twice the normal tail beyond 2.9 at 126 sessions), which is why the promotion bar is simulated instead."""
    if n < 1:
        raise ValueError('n must be at least 1')
    zs, pdf, cdf, weights = _grid()
    total = sum(w * z * p * c ** (n - 1) for z, p, c, w in zip(zs, pdf, cdf, weights))
    return n * total * _GRID_STEP / 3


def max_quantile(n: int, q: float = 0.95) -> float:
    """The q-quantile of the max of n independent standard normals: P(max ≤ x) = Φ(x)^n, so x = Φ⁻¹(q^(1/n))."""
    if n < 1 or not 0 < q < 1:
        raise ValueError('n >= 1 and 0 < q < 1')
    return _NORMAL.inv_cdf(q ** (1 / n))


def hac_t_rows(x: np.ndarray) -> np.ndarray:
    """``lab.research.metrics.newey_west_t`` of each row of ``x``, vectorized: the same Bartlett kernel and lag rule
    (int(4·(n/100)^(2/9))), and 0 for fewer than 20 returns or a non-positive variance."""
    x = np.asarray(x, dtype=float)
    draws, n = x.shape
    if n < 20:
        return np.zeros(draws)
    lags = int(4 * (n / 100) ** (2 / 9))
    mean = x.mean(axis=1)
    dev = x - mean[:, None]
    var = np.einsum('ij,ij->i', dev, dev) / n
    for k in range(1, lags + 1):
        var += 2 * (1 - k / (lags + 1)) * np.einsum('ij,ij->i', dev[:, k:], dev[:, :-k]) / n
    out = np.zeros(draws)
    ok = var > 0
    out[ok] = mean[ok] / np.sqrt(var[ok] / n)
    return out


def simulate_zero_edge_t(sessions: int = T_BAR_SESSIONS, draws: int = T_BAR_DRAWS, seed: int = T_BAR_SEED,
                         chunk: int = T_BAR_CHUNK) -> np.ndarray:
    """The registry's holdout t of ``draws`` zero-edge holdouts of ``sessions`` iid N(0, 1) daily returns (seeded;
    the chunk size does not change the draws)."""
    rng = np.random.default_rng(seed)
    out = np.empty(draws)
    for i in range(0, draws, chunk):
        c = min(chunk, draws - i)
        out[i:i + c] = hac_t_rows(rng.standard_normal((c, sessions)))
    return out


def simulated_t_bars(ns=None, sessions: int = T_BAR_SESSIONS, draws: int = T_BAR_DRAWS, seed: int = T_BAR_SEED,
                     fwer: float = PROMOTION_FWER) -> dict[int, dict]:
    """For each cohort size N: the 1 − fwer quantile of the best of N independent zero-edge holdout t-statistics, which
    is the (1 − fwer)^(1/N) quantile of one (``estimate``), its ±2 standard-error order-statistic band (``lo``, ``hi``;
    ranks D·p ± 2·√(D·p·(1 − p))), the Monte Carlo standard error (hi − lo) / 4, the published ``bar`` (``hi`` rounded
    up to 0.01) and the simulated family-wise error at that bar. One simulation serves every N."""
    ts = np.sort(simulate_zero_edge_t(sessions, draws, seed))
    at = lambda rank: float(ts[min(draws - 1, max(0, math.ceil(rank) - 1))])  # noqa: E731
    out = {}
    for n in ns or range(1, 51):
        level = (1 - fwer) ** (1 / n)
        half = 2 * math.sqrt(draws * level * (1 - level))
        lo, estimate, hi = at(draws * level - half), at(draws * level), at(draws * level + half)
        bar = math.ceil(round(hi * 100, 9)) / 100
        tail = (draws - int(np.searchsorted(ts, bar, side='left'))) / draws
        out[n] = {'estimate': estimate, 'lo': lo, 'hi': hi, 'se': (hi - lo) / 4, 'bar': bar,
                  'fwer_at_bar': 1 - (1 - tail) ** n}
    return out


def luck_table(ns=range(5, 21), sessions=(63, 126, 252)) -> list[dict]:
    """One row per cohort size n: the best zero-edge member's expected t and its 95th percentile, and the annualised
    Sharpe those t-statistics equal after T sessions (Sharpe = t · √(252 / T), on 252-session years)."""
    rows = []
    for n in ns:
        e, q = expected_max(n), max_quantile(n)
        rows.append({'n': n, 'expected_t': e, 'q95_t': q,
                     'sharpe': {t: e * math.sqrt(YEAR_SESSIONS / t) for t in sessions},
                     'sharpe_q95': {t: q * math.sqrt(YEAR_SESSIONS / t) for t in sessions}})
    return rows


# ---------------------------------------------------------------- card numbers (model estimates)

def _cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


KILL_GRID = 400  # drawdown cells; the answer is unchanged to 4 decimals at 1,600


@lru_cache(maxsize=None)
def p_kill(sharpe: float, vol: float, years: float = BOX_YEARS, kill: float = MEMBER_KILL,
           steps: int = BOX_SESSIONS) -> float:
    """P(the member's NAV falls ``-kill`` below its running peak on some daily mark within the box), for log NAV a
    random walk with drift (sharpe·vol − vol²/2) and annual vol ``vol``, marked ``steps`` times (a model estimate).

    Exact for that model up to the grid: the drawdown D = peak − log NAV is a Markov chain, D' = max(0, D − ΔX), and
    its distribution is carried over ``KILL_GRID`` cells, with absorption at ln(1/(1 + kill)). Deterministic (no
    sampling)."""
    if vol <= 0 or years <= 0 or steps < 1 or not -1 < kill < 0:
        raise ValueError('vol, years and steps must be positive and kill in (-1, 0)')
    dt = years / steps
    m = (sharpe * vol - vol * vol / 2) * dt
    s = vol * math.sqrt(dt)
    n = KILL_GRID
    h = -math.log(1 + kill) / (n - 0.5)  # cell j >= 1 is [(j - 1/2)h, (j + 1/2)h); absorbed at (n - 1/2)h
    g = np.array([_cdf(((d + 0.5) * h + m) / s) for d in range(-n, n + 1)])  # P(−ΔX < (d + 1/2)h)
    i, j = np.arange(n)[:, None], np.arange(n)[None, :]
    move = g[j - i + n] - g[j - i - 1 + n]
    move[:, 0] = g[n - np.arange(n)]            # to the peak: D + (−ΔX) below h/2, the reflection at 0 included
    absorb = 1 - g[2 * n - 1 - np.arange(n)]    # past the kill
    p, dead = np.zeros(n), 0.0
    p[0] = 1.0
    for _ in range(steps):
        dead += float(p @ absorb)
        p = p @ move
    return min(1.0, max(0.0, dead))


def forward_expectation(sharpe: float, vol: float, years: float = BOX_YEARS, kill: float = MEMBER_KILL,
                        steps: int = BOX_SESSIONS, band: float = BAND) -> dict:
    """A member's own NAV over the box if its forward Sharpe equals ``sharpe`` at annual vol ``vol``. These are model
    estimates for a geometric Brownian motion with arithmetic drift μ = sharpe·vol:

    - ``mean``: the expected simple return, exp(μ·τ) − 1.
    - ``median`` and the ``band``: exp((μ − σ²/2)·τ ± z·σ√τ) − 1, with volatility drag.
    - ``p_loss``: Φ(−(sharpe − σ/2)·√τ), the chance the NAV ends the box below its start. Under zero edge it is above
      0.5, because of the drag.
    - ``p_kill``: see ``p_kill``, from the peak, on daily marks.

    Fat tails, autocorrelation and the upward bias of a selected config's holdout Sharpe are ignored. Rounded to 4
    decimals."""
    if vol <= 0 or years <= 0 or not -1 < kill < 0:
        raise ValueError('vol and years must be positive and kill in (-1, 0)')
    mu, sd = sharpe * vol, vol * math.sqrt(years)
    z = _NORMAL.inv_cdf(0.5 + band / 2)
    centre = (mu - vol * vol / 2) * years
    return {'sharpe': round(sharpe, 4), 'vol': round(vol, 4), 'years': round(years, 4), 'steps': steps,
            'mean': round(math.expm1(mu * years), 4), 'median': round(math.expm1(centre), 4),
            'band_lo': round(math.expm1(centre - z * sd), 4), 'band_hi': round(math.expm1(centre + z * sd), 4),
            'p_loss': round(_cdf(-(sharpe - vol / 2) * math.sqrt(years)), 4),
            'p_kill': round(p_kill(sharpe, vol, years, kill, steps), 4)}


# ---------------------------------------------------------------- sizing (user decision 2026-09-28)

def max_long_gross(strategy: str, config: dict) -> float:
    """A member's maximum long exposure per unit of its capital, read from its strategy code: 0.5 for the dollar-neutral
    quantile and sector books (0.5 of capital a side), vol_carry's ``weight``, and 1.0 for every other strategy, whose
    long weights sum to at most 1 (``tests/explore/test_explore_roster.py`` checks each on synthetic prices)."""
    if strategy == 'vol_carry':
        return float(config.get('weight', 0.3))
    if strategy in HALF_BOOK and not config.get('long_only'):
        return 0.5
    return 1.0


def max_gross(strategy: str, config: dict) -> float:
    """A member's maximum gross exposure (long plus short) per unit of capital: vol_carry's weight, else 1.0 (every
    long/short book is capped at gross 1)."""
    return float(config.get('weight', 0.3)) if strategy == 'vol_carry' else 1.0


def equal_risk_sizes(vols: dict[str, float], long_gross: dict[str, float], budget: float = 1.0,
                     cap: float = 1.0) -> dict[str, float]:
    """Each member's share of its venue account is r / vol, so every member contributes the same annual vol r, capped
    at ``cap``. r is set so that the worst-case long exposure, Σ size · max long gross, equals ``budget``. Capped
    members free room for the others (water-filling). Sizes are floored to 4 decimals, so the sum never exceeds the
    budget after rounding."""
    names = sorted(vols)
    if not names:
        return {}
    capped: set[str] = set()
    r = 0.0
    while True:
        free = [n for n in names if n not in capped]
        if not free:
            break
        room = budget - sum(cap * long_gross[n] for n in capped)
        r = room / sum(long_gross[n] / vols[n] for n in free)
        over = {n for n in free if r / vols[n] > cap}
        if not over:
            break
        capped |= over
    return {n: math.floor((cap if n in capped else r / vols[n]) * 1e4 + 1e-9) / 1e4 for n in names}


def _member_vol(m: dict, results_dir: Path) -> float | None:
    if m.get('source') == 'forward-only':
        return (m.get('prior') or {}).get('vol')
    return (((_results(m.get('experiment', ''), results_dir) or {}).get('holdout') or {}).get('stress') or {}).get('vol')


def cohort_sizes(roster: dict, results_dir: Path = RESULTS) -> dict[str, float | None]:
    """The size the decided rule gives every member: equal risk within its venue, at most ``MEMBER_CAP``, worst-case
    long exposure ``COHORT_LONG`` of the venue account (95% of the explore account, since the same-day AI sleeve holds
    the other 5%). Vol is the holdout's (a forward-only member's prior); the long bound comes from ``max_long_gross``,
    never from the roster."""
    out: dict[str, float | None] = {}
    for venue in VENUES:
        ms = [m for m in roster.get('member') or [] if m.get('venue') == venue and m.get('experiment')]
        vols = {m['experiment']: _member_vol(m, results_dir) for m in ms}
        good = {n: v for n, v in vols.items() if isinstance(v, (int, float)) and v > 0}
        longs = {m['experiment']: max_long_gross(m.get('strategy'), m.get('config') or {}) for m in ms}
        out |= {n: None for n in vols if n not in good}
        out |= equal_risk_sizes(good, {n: longs[n] for n in good}, COHORT_LONG[venue], MEMBER_CAP[venue])
    return out


# ---------------------------------------------------------------- readiness

def readiness(member: dict) -> list[str]:
    """What stops a member from trading now (``NOT_READY`` codes, sorted): empty means ready."""
    config = member.get('config') or {}
    out = []
    if member.get('strategy') in ALT_DATA_STRATEGIES:
        out.append('alt-data')
    if member.get('strategy') in NEXT_ROW_STRATEGIES:
        out.append('next-row-calendar')
    if EXIT_KEYS & set(config):
        out.append('exit-overlay')
    if member.get('venue') == 'crypto-demo':
        out.append('venue-pending')
    return sorted(out)


def tradeable(roster: dict) -> list[dict]:
    """The members the explore trader may trade now. A member that is not ready keeps its size in cash."""
    return [m for m in roster.get('member') or [] if not readiness(m)]


# ---------------------------------------------------------------- calendar

def is_session(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in nyse_calendar.HOLIDAYS


def review_date(start: date, sessions: int = BOX_SESSIONS) -> date:
    """The fixed review date: session number ``sessions``, counting ``start`` as session 1 (lab/calendars/nyse.py).
    Raises if the calendar does not cover the whole box."""
    if not nyse_calendar.covers(start) or not is_session(start):
        raise ValueError(f'{start} is not a covered NYSE session')
    d, n = start, 1
    while n < sessions:
        d += timedelta(days=1)
        if not nyse_calendar.covers(d):
            raise ValueError(f'lab/calendars/nyse.py ends before session {sessions} from {start}')
        n += is_session(d)
    return d


# ---------------------------------------------------------------- git evidence for promotion claims

def blob_sha(data: bytes) -> str:
    """The git blob id of ``data`` (what ``git hash-object`` prints), computed without git."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def _git(path: Path, *args: str) -> str | None:
    try:
        run = subprocess.run(['git', '-C', str(path.parent), *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return run.stdout.strip() if run.returncode == 0 else None


def first_commit(path: Path) -> tuple[str, dict | None]:
    """Local git history of ``path``: ('ok', {'sha', 'at', 'blob', 'parents_at'}) for the commit that first added it
    (``parents_at``: its parents' committer dates), ('untracked', None) in a full history without such a commit, or
    ('unavailable', None). The last case covers no git, no repository, or a shallow clone (CI checks out 2 commits,
    and the production image has no history). Commit dates are set by whoever commits, so this is a record, not
    proof; ``merge_anchor_problems`` checks the dates GitHub sets."""
    if _git(path, 'rev-parse', '--is-shallow-repository') != 'false':
        return 'unavailable', None
    log = _git(path, 'log', '--diff-filter=A', '--format=%H %cI', '--', path.name)
    if not log:
        return 'untracked', None
    sha, at = log.splitlines()[-1].split(' ', 1)
    blob = _git(path, 'rev-parse', f'{sha}:./{path.name}')
    parents = (_git(path, 'log', '-1', '--format=%P', sha) or '').split()
    return 'ok', {'sha': sha, 'at': at, 'blob': blob,
                  'parents_at': [_git(path, 'log', '-1', '--format=%cI', p) for p in parents]}


def _instant(value) -> datetime | None:
    """An ISO timestamp with a zone (git's %cI, GitHub's merged_at) as an aware datetime; None otherwise."""
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def merge_anchor_problems(claim: dict, pull: dict, contents: dict, experiments_dir: Path = EXPERIMENTS) -> list[str]:
    """A promotion claim against GitHub's record of the PR that merged its toml into develop. The caller fetches both
    (W5c's release check and QA; this module never reads the network):

    - ``pull``: ``gh api repos/<owner>/<repo>/pulls/<toml_pr>``;
    - ``contents``: ``gh api 'repos/<owner>/<repo>/contents/lab/experiments/<name>.toml?ref=<merge_commit_sha>'``,
      whose ``sha`` is the toml's blob id at the merge.

    GitHub sets ``merged_at`` and the merge commit on its side, unlike a commit's dates, so this is the evidence that
    the toml, override included, was merged before its holdout began and is unchanged since (``problems`` checks the
    current file against the recorded blob)."""
    out = []
    name = claim.get('experiment')
    spec = _spec(name, experiments_dir) if name else None
    first = _date(((spec or {}).get('holdout') or [None])[0])
    merged = _instant(pull.get('merged_at'))
    if pull.get('number') != claim.get('toml_pr') or (pull.get('base') or {}).get('ref') != 'develop':
        out.append(f'{name}: GitHub PR {pull.get("number")} is not the recorded toml_pr {claim.get("toml_pr")} into '
                   'develop')
    if merged is None or merged != _instant(claim.get('toml_merged_at')) \
            or pull.get('merge_commit_sha') != claim.get('toml_merge_commit'):
        out.append(f'{name}: GitHub says merged_at {pull.get("merged_at")} and merge commit '
                   f'{pull.get("merge_commit_sha")}; the claim records {claim.get("toml_merged_at")} and '
                   f'{claim.get("toml_merge_commit")}')
    if merged is None or first is None or not merged.astimezone(timezone.utc).date() < first:
        out.append(f'{name}: merged into develop at {pull.get("merged_at")}, not before its holdout start {first}')
    if contents.get('sha') != claim.get('toml_blob'):
        out.append(f'{name}: GitHub has {name}.toml at the merge commit as blob {contents.get("sha")}; the claim '
                   f'records {claim.get("toml_blob")}')
    return out


# ---------------------------------------------------------------- validation

def _card_problems(where: str, card) -> list[str]:
    if not isinstance(card, dict):
        return [f'{where}: card missing']
    out = []
    for field in CARD_FIELDS:
        value = card.get(field)
        if field == 'role':
            roles = value if isinstance(value, list) else []
            if not roles or not all(isinstance(r, str) for r in roles):
                out.append(f'{where}: card field role missing (a list from {sorted(ROLES)})')
            elif set(roles) - ROLES:
                out.append(f'{where}: card role {sorted(set(roles) - ROLES)} not in {sorted(ROLES)}')
        elif not isinstance(value, str) or not value.strip():
            out.append(f'{where}: card field {field} missing')
    return out


def _expected_problems(where: str, entry: dict, sharpe, vol, steps: int, key: str = 'expected') -> list[str]:
    got = entry.get(key)
    if not isinstance(got, dict):
        return [f'{where}: {key} block missing']
    if not isinstance(sharpe, (int, float)) or not isinstance(vol, (int, float)) or vol <= 0:
        return [f'{where}: no Sharpe/vol to derive {key} from']
    want = forward_expectation(sharpe, vol, BOX_YEARS, MEMBER_KILL, steps)
    bad = [f for f in EXPECTED_FIELDS
           if not isinstance(got.get(f), (int, float)) or abs(got[f] - want[f]) > TOLERANCE]
    if got.get('model') != MODEL:
        bad.append('model')
    return [f'{where}: {key} {bad} differ from forward_expectation ({want}, model "{MODEL}")'] if bad else []


def _copied_problems(where: str, entry: dict, state: dict) -> list[str]:
    """The fields a member or card copies verbatim from its results json."""
    out = []
    if _canon(entry.get('config')) != _canon(state.get('selected')):
        out.append(f'{where}: config differs from its results json selected {_canon(state.get("selected"))}')
    for field, source in (('hypothesis', 'hypothesis'), ('strategy', 'strategy'), ('verdict', 'verdict'),
                          ('gate_reasons', 'reasons')):
        if entry.get(field) != state.get(source):
            out.append(f'{where}: {field} differs from its results json {source}')
    stress = (state.get('holdout') or {}).get('stress') or {}
    hold = entry.get('holdout')
    if not isinstance(hold, dict) or any(hold.get(f) != stress.get(f) for f in HOLDOUT_FIELDS):
        out.append(f'{where}: holdout block differs from its results json holdout.stress {HOLDOUT_FIELDS}')
    return out


_LIVE_LINE = re.compile(rb'^([ \t]*live[ \t]*=[ \t]*)(true|false)([^\r\n]*)(\r?\n|\Z)', re.M)
_BLOB = re.compile(r'[0-9a-f]{40}')


def live_only_origin(data: bytes, first: str) -> bytes | None:
    """The spec bytes whose git blob id is ``first``, rebuilt from ``data`` by undoing one ``live`` line (deleting it,
    or flipping its value), or ``data`` itself when its blob is ``first``; None when no such edit gives that blob.
    No git and no network: the explore trader runs where there is no history (PROTOCOL.md section 3, #2913)."""
    if blob_sha(data) == first:
        return data
    for line in _LIVE_LINE.finditer(data):
        head, tail = data[:line.start()], data[line.end():]
        flipped = b'false' if line[2] == b'true' else b'true'
        for old in (head + tail, head + line[1] + flipped + line[3] + line[4] + tail):
            if blob_sha(old) == first:
                return old
    return None


def _repin_problems(where: str, m: dict, name: str, data: bytes) -> list[str]:
    """A re-pinned spec (``first_spec_blob``: the blob first registered) may differ from it in its top-level ``live``
    switch only. The old spec is rebuilt from the new one (``live_only_origin``), both are parsed, and they must be
    equal apart from ``live``; a spec that cannot be rebuilt or read is refused (fail closed)."""
    if 'first_spec_blob' not in m:
        return []
    first = m['first_spec_blob']
    refreeze = 'a genuine re-freeze retires the member or keeps it forward-only (PROTOCOL.md section 3)'
    if not isinstance(first, str) or not _BLOB.fullmatch(first):
        return [f'{where}: first_spec_blob must be a 40-hex git blob id, not {_canon(first)}']
    old = live_only_origin(data, first)
    if old is None:
        return [f'{where}: re-pinned spec lab/experiments/{name}.toml is not its first blob {first} with only one '
                f'`live` line changed (old blob not rebuilt without git); {refreeze}']
    try:
        before, after = (tomllib.loads(text.decode('utf-8')) for text in (old, data))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return [f'{where}: re-pinned spec lab/experiments/{name}.toml or its first blob {first} cannot be read '
                f'({error}); {refreeze}']
    before.pop('live', None)
    after.pop('live', None)
    if json.dumps(before, sort_keys=True, default=repr) != json.dumps(after, sort_keys=True, default=repr):
        return [f'{where}: re-pinned spec lab/experiments/{name}.toml changes more than `live` against its first '
                f'blob {first}; {refreeze}']
    return []


def _frozen_problems(where: str, m: dict, name: str, experiments_dir: Path, state: dict | None) -> list[str]:
    """The traded inputs frozen beside the config:

    - the spec as registered: its git blob id (``spec_blob``), so any spec edit also needs a roster edit; a re-pin
      after a ``live``-only edit keeps the first blob in ``first_spec_blob`` (``_repin_problems``);
    - the spec's universe, signal symbols, proxies and instrument, equal to the roster's;
    - the spec's ``[fixed]`` table: every key in the frozen config with the same value, since a key the config lacks
      would change the rule if anything read the spec's parameters (the trader reads ``member_config`` only);
    - the results json's universe."""
    path = Path(experiments_dir) / f'{name}.toml'
    spec = _spec(name, experiments_dir)
    if spec is None:
        return [f'{where}: no committed spec to freeze its traded inputs from']
    out = []
    blob = blob_sha(path.read_bytes())
    if m.get('spec_blob') != blob:
        out.append(f'{where}: spec lab/experiments/{name}.toml is not the registered one (blob {blob}, registered '
                   f'{m.get("spec_blob")}); a roster PR must retire the member or keep it forward-only as frozen')
    out += _repin_problems(where, m, name, path.read_bytes())
    for key, value in frozen_spec(spec).items():
        if _canon(m.get(key, FROZEN_SPEC[key])) != _canon(value):
            out.append(f'{where}: {key} differs from its spec (frozen {_canon(m.get(key))}, spec {_canon(value)})')
    config = m.get('config') if isinstance(m.get('config'), dict) else {}
    fixed = spec.get('fixed') if isinstance(spec.get('fixed'), dict) else {}
    for key, value in sorted(fixed.items()):
        if key not in config or _canon(config[key]) != _canon(value):
            out.append(f'{where}: spec [fixed] {key} = {_canon(value)} is not in the frozen config '
                       f'({_canon(config.get(key))})')
    if state and state.get('universe') is not None and _canon(state['universe']) != _canon(m.get('universe')):
        out.append(f'{where}: universe differs from its results json')
    return out


def member_config(member: dict) -> dict:
    """A member's strategy parameters for the explore trader: a copy of the roster's frozen ``config``, which equals its
    results json ``selected``. The trader builds weights from this and the roster's traded inputs only, never from a
    spec's ``[fixed]`` or ``grid`` (``live.passing`` merges those, which is why the spec is frozen too)."""
    return json.loads(json.dumps(member['config']))


def _pointer(spec: str, root: Path):
    """'lab/results/x.json#a.b' -> the value at a.b of that committed JSON file (None if absent)."""
    path, _, keys = spec.partition('#')
    try:
        value = json.loads((root / path).read_text())
    except (OSError, ValueError):
        return None
    for key in keys.split('.') if keys else []:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _cohort_override(n: int) -> tuple[dict | None, list[str]]:
    try:
        return promotion_override(n), []
    except ValueError as error:
        return None, [f'promotion: {error}']


def _promotion_rule_problems(roster: dict, n: int) -> list[str]:
    rule = roster.get('promotion') or {}
    out = []
    if (rule.get('tier'), rule.get('min_forward_sessions'), rule.get('decided'), rule.get('by')) != \
            (PROMOTION_TIER, PROMOTION_SESSIONS, DECIDED, 'user'):
        out.append(f'promotion must be tier "{PROMOTION_TIER}" after at least {PROMOTION_SESSIONS} forward sessions, '
                   f'decided = "{DECIDED}" by = "user"')
    if not rule.get('pass_route'):
        out.append('promotion.pass_route must say PASS comes through incubation graduation and the normal gate')
    want, found = _cohort_override(n)
    if want is None:
        return out + found
    if not isinstance(rule.get('override'), dict) or _canon(rule['override']) != _canon(want):
        out.append(f'promotion.override must be exactly {want} (126 days; alpha bar inf so verdict() can return '
                   f'INCUBATE, never PASS; the simulated t bar for a cohort of {n})')
    if (rule.get('cohort_n'), rule.get('fwer')) != (n, PROMOTION_FWER):
        out.append(f'promotion needs cohort_n = {n} and fwer = {PROMOTION_FWER} (the bar holds the family-wise chance '
                   f'that any of {n} zero-edge members clears it at {PROMOTION_FWER:.0%})')
    return out


def _spec_configs(spec: dict) -> list[dict]:
    """The configurations a spec's develop tries, as ``registry.Experiment.configs``: each grid point over [fixed]."""
    grid = spec.get('grid') if isinstance(spec.get('grid'), dict) else {}
    fixed = spec.get('fixed') if isinstance(spec.get('fixed'), dict) else {}
    keys = sorted(grid)
    return [{**fixed, **dict(zip(keys, combo))} for combo in itertools.product(*(grid[k] for k in keys))] \
        or [dict(fixed)]


def _tests_member(spec: dict, m: dict) -> bool:
    """Whether a spec tests the member exactly as frozen: its strategy, its one configuration and its traded inputs,
    types and order included (what a promotion registration requires)."""
    configs = _spec_configs(spec)
    return (spec.get('kind', 'backtest') == 'backtest' and spec.get('strategy') == m.get('strategy')
            and len(configs) == 1 and _canon(configs[0]) == _canon(m.get('config'))
            and _canon(frozen_spec(spec)) == _canon({k: m.get(k, d) for k, d in FROZEN_SPEC.items()}))


def _loose(value):
    """A form of a rule's parameters that ignores list order and int/float type, to recognise a member's rule however
    it is spelled: lists sorted, numbers as floats (booleans kept)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, dict, list, tuple)):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _loose(v) for k, v in value.items()}
    return sorted((_loose(v) for v in value), key=_canon)


def _is_member_rule(spec: dict, m: dict) -> bool:
    """Whether a spec runs a member's frozen rule, compared loosely (``_loose``): same strategy, one configuration and
    the same traded inputs, whatever their order or number types."""
    configs = _spec_configs(spec)
    return (spec.get('kind', 'backtest') == 'backtest' and spec.get('strategy') == m.get('strategy')
            and len(configs) == 1 and _canon(_loose(configs[0])) == _canon(_loose(m.get('config')))
            and _canon(_loose(frozen_spec(spec))) == _canon(_loose({k: m.get(k, d) for k, d in FROZEN_SPEC.items()})))


def _promotion_shape(spec: dict, members: list[dict]) -> list[str]:
    """Why a spec is a promotion experiment (empty if it is not): it runs a member's frozen rule, carries the explore
    alpha cap (``min_holdout_alpha_t = inf``), or its [promotion] lowers the holdout days or t below
    DEFAULT_PROMOTION."""
    promotion = spec.get('promotion') if isinstance(spec.get('promotion'), dict) else {}
    why = []
    if any(_is_member_rule(spec, m) for m in members):
        why.append("runs a member's frozen rule")
    if promotion.get('min_holdout_alpha_t') == math.inf:
        why.append('carries the explore alpha cap')
    days = promotion.get('min_holdout_days', DEFAULT_HOLDOUT_DAYS)
    t = promotion.get('min_holdout_t', DEFAULT_HOLDOUT_T)
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (days, t)) \
            or days < DEFAULT_HOLDOUT_DAYS or t < DEFAULT_HOLDOUT_T:
        why.append(f'lowers the holdout days or t below DEFAULT_PROMOTION ({DEFAULT_HOLDOUT_DAYS}, {DEFAULT_HOLDOUT_T})')
    return why


def _promotion_experiment_problems(roster: dict, experiments_dir: Path, results_dir: Path) -> list[str]:
    """Every committed promotion experiment, registered or not, since ``registry.verdict`` scores a toml whatever the
    roster says. Any spec other than a member's own that is promotion-shaped (``_promotion_shape``) must be registered
    by exactly one member's ``promotion`` table, which ``_promotion_problems`` then checks in full; an unregistered one
    is refused, and so is a holdout result for it. A member registers at most one (its table is single), so there is
    one promotion experiment per member per cohort. #516 is the registry's own guard for other overrides."""
    members = [m for m in roster.get('member') or [] if m.get('experiment')]
    own = {m['experiment'] for m in members}
    registered: dict[str, list[str]] = {}
    for m in members:
        claim = m.get('promotion')
        if isinstance(claim, dict) and claim.get('experiment'):
            registered.setdefault(claim['experiment'], []).append(m['experiment'])
    out = [f'promotion experiment {name}: registered by {len(by)} members {by}; one member each'
           for name, by in registered.items() if len(by) > 1]
    for path in sorted(Path(experiments_dir).glob('*.toml')):
        if path.stem in own or path.stem in registered:
            continue
        try:
            spec = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError:
            continue
        why = _promotion_shape(spec, members)
        if not why:
            continue
        where = f'promotion experiment {path.stem}'
        out.append(f"{where}: {' and '.join(why)}, but no member's promotion table registers it; a promotion "
                   'experiment is registered in the roster in the same PR as its toml')
        if ((_results(path.stem, results_dir) or {}).get('holdout')):
            out.append(f'{where}: has a holdout result without a registration; it cannot count')
    return out


RECORD_KEYS = ('toml_first_commit', 'toml_first_commit_at', 'toml_merged_at', 'toml_merge_commit')


def _promotion_problems(where: str, m: dict, roster: dict, experiments_dir: Path, results_dir: Path) -> list[str]:
    """A member's ``promotion`` table: the registration of its one promotion experiment under the user's rule
    (2026-09-28), made in the same PR as the toml, and later the record of its one look. The gate itself is
    ``registry.verdict`` on the toml's ``[promotion]`` table; this checks the registration and the record.

    The registration (``tier``, ``experiment``, ``toml_pr``, ``toml_blob``) needs a new experiment:
    - whose ``[promotion]`` table is exactly ``promotion_override(N)``, unchanged since (the file hashes to
      ``toml_blob``);
    - that tests the member's frozen strategy, config and traded inputs, exactly;
    - whose holdout is pinned, ``holdout = [start, end]``: forward from the cohort start, and ending on an NYSE session
      at least 126 sessions on, so the one look is at a date fixed in advance.

    Once the experiment has a holdout result, the record must also carry the merge (``toml_merged_at``,
    ``toml_merge_commit``, which ``merge_anchor_problems`` checks against GitHub) and first commit, with the merge
    before the holdout start; the result must be one look ending at the pinned end, never PASS, and an INCUBATE must
    clear the cohort bar. A FAIL is a valid record: the member is not promoted.

    The commit evidence is a record, not proof: blob ids and commit dates can be written by whoever commits, and CI's
    shallow clone has no history. Wherever full history exists, the recorded commits, dates and blob must match it, the
    first commit must not be dated before its parents, and the merge commit must hold the toml at the recorded blob
    and be dated before the holdout start. GitHub's merged_at is the binding evidence."""
    claim = m.get('promotion')
    if claim is None:
        return []
    if not isinstance(claim, dict):
        return [f'{where}: promotion registration must be a table']
    out = []
    if claim.get('tier') != PROMOTION_TIER:
        out.append(f'{where}: promotion claim skips the rule: explore promotes only to {PROMOTION_TIER}; PASS comes '
                   'through incubation graduation and the normal gate')
    name = claim.get('experiment')
    if not name or name == m.get('experiment'):
        return out + [f"{where}: promotion needs a new pre-registered experiment, not the member's own ({name!r})"]
    path = Path(experiments_dir) / f'{name}.toml'
    if not path.exists():
        return out + [f'{where}: promotion experiment lab/experiments/{name}.toml is not committed']
    data = path.read_bytes()
    spec = tomllib.loads(data.decode())
    want, found = _cohort_override(len(roster.get('member') or []))
    out += found
    if want is not None and _canon(spec.get('promotion')) != _canon(want):
        out.append(f'{where}: {name} [promotion] must be exactly {want}; it is {spec.get("promotion")}')
    if type(claim.get('toml_pr')) is not int or claim['toml_pr'] < 1 or not _SHA.match(str(claim.get('toml_blob'))):
        out.append(f'{where}: the registration must record toml_pr (the PR that adds the toml) and toml_blob')
    elif claim['toml_blob'] != blob_sha(data):
        out.append(f'{where}: {name}.toml changed since it was registered (blob {blob_sha(data)}, recorded '
                   f'{claim["toml_blob"]})')
    if not _tests_member(spec, m):
        out.append(f"{where}: promotion experiment {name} must test the member's frozen strategy, config and inputs")
    window = spec.get('holdout') if isinstance(spec.get('holdout'), list) else []
    first = _date(window[0]) if window else None
    end = _date(window[1]) if len(window) == 2 else None
    start = _date(roster.get('start'))
    if start is None or first is None or first < start:
        out.append(f'{where}: promotion holdout must be a forward window starting on or after the cohort start')
    if first is not None and end is None:
        out.append(f'{where}: {name} must pin its holdout end in advance: holdout = [start, end] (one look, at the end)')
    elif first is not None:
        try:
            shortest = review_date(first, PROMOTION_SESSIONS)
        except ValueError as error:
            out.append(f'{where}: {name} holdout start {error}')
        else:
            if end < shortest or not nyse_calendar.covers(end) or not is_session(end):
                out.append(f'{where}: {name} holdout end {end} must be an NYSE session at least {PROMOTION_SESSIONS} '
                           f'sessions from {first} (on or after {shortest})')
    state = _results(name, results_dir) or {}
    if 'selected' in state and _canon(state['selected']) != _canon(m.get('config')):
        out.append(f"{where}: promotion experiment {name} selected {_canon(state['selected'])}, not the member's frozen "
                   'config')
    hold = state.get('holdout') or {}
    if hold or any(key in claim for key in RECORD_KEYS):
        out += _record_problems(where, name, claim, path, first)
    if hold:
        stress = hold.get('stress') or {}
        if state.get('verdict') not in (PROMOTION_TIER, 'FAIL') or hold.get('looks') != 1:
            out.append(f"{where}: promotion experiment {name} has verdict {state.get('verdict')!r} after "
                       f"{hold.get('looks')} looks; it must be one look, {PROMOTION_TIER} or FAIL")
        if end is None or _date(stress.get('end')) != end:
            out.append(f'{where}: the holdout result ends {stress.get("end")}, not at the pinned end {end}: the one '
                       'look is taken at the pinned end')
        days, t = stress.get('days'), stress.get('t_stat')
        if state.get('verdict') == PROMOTION_TIER:
            if not isinstance(days, int) or days < PROMOTION_SESSIONS:
                out.append(f'{where}: promotion holdout has {days} sessions; INCUBATE needs at least '
                           f'{PROMOTION_SESSIONS} forward')
            if want is not None and (not isinstance(t, (int, float)) or t < want['min_holdout_t']):
                out.append(f'{where}: promotion holdout t {t} is below the cohort bar {want["min_holdout_t"]}')
    return out


def _record_problems(where: str, name: str, claim: dict, path: Path, first: date | None) -> list[str]:
    """The merge and first-commit record of a registered promotion toml (required once it has a result)."""
    recorded_at, merged_at = _instant(claim.get('toml_first_commit_at')), _instant(claim.get('toml_merged_at'))
    if not all(_SHA.match(str(claim.get(key))) for key in ('toml_first_commit', 'toml_merge_commit', 'toml_blob')) \
            or recorded_at is None or merged_at is None:
        return [f'{where}: the record must carry toml_first_commit, toml_first_commit_at, toml_merged_at and '
                'toml_merge_commit (timestamps with their zone) once the experiment has a result']
    out = []
    if first is None or not merged_at.astimezone(timezone.utc).date() < first:
        out.append(f'{where}: the toml must be merged into develop before its holdout starts (UTC date): merged '
                   f'{claim["toml_merged_at"]}, holdout from {first}')
    if merged_at < recorded_at:  # so the first commit predates the holdout too
        out.append(f'{where}: recorded merge {claim["toml_merged_at"]} is before the first commit '
                   f'{claim["toml_first_commit_at"]}')
    status, history = first_commit(path)
    if status == 'untracked':
        out.append(f'{where}: {name}.toml has no commit in this history')
    elif status == 'ok':
        if (history['sha'], _instant(history['at']), history['blob']) != \
                (claim['toml_first_commit'], recorded_at, claim['toml_blob']):
            out.append(f'{where}: git history disagrees with the claim: first commit {history}')
        parents = [_instant(at) for at in history['parents_at']]
        if any(p is None or p > _instant(history['at']) for p in parents):
            out.append(f'{where}: {name}.toml first commit is dated {history["at"]}, before its parent '
                       f'{history["parents_at"]}; commit dates are set by the committer, so it looks backdated')
        merge = claim['toml_merge_commit']
        if _git(path, 'rev-parse', f'{merge}:./{path.name}') != claim['toml_blob']:
            out.append(f'{where}: merge commit {merge} is not in this history with {name}.toml at the recorded blob')
        merge_at = _instant(_git(path, 'log', '-1', '--format=%cI', merge))
        if merge_at is None or first is None or not merge_at.astimezone(timezone.utc).date() < first:
            out.append(f'{where}: merge commit {merge} is dated {merge_at}, not before the holdout start {first}')
    return out


def problems(roster: dict, *, trading: bool = False, experiments_dir: Path = EXPERIMENTS,
             results_dir: Path = RESULTS) -> list[str]:
    """Every protocol breach in ``roster``; empty means valid. ``trading=True`` also requires the start date the
    explore trader's first release sets, a start after registration on a covered NYSE session, and the review date
    126 sessions on."""
    from lab.strategies.library import EXECUTION, STRATEGIES
    out = []
    root = LAB.parent
    if roster.get('schema') != SCHEMA:
        out.append(f'schema must be {SCHEMA}')
    if roster.get('label') != LABEL:
        out.append(f'label must be "{LABEL}"')
    if roster.get('admission') != ADMISSION_RULE:
        out.append(f'admission must be "{ADMISSION_RULE}"')
    if roster.get('box_sessions') != BOX_SESSIONS:
        out.append(f'box_sessions must be {BOX_SESSIONS}')
    registered = _date(roster.get('registered'))
    if registered is None:
        out.append('registered must be an ISO date (the roster commit day)')
    rules = roster.get('rules') or {}
    if rules.get('member_kill') != MEMBER_KILL:
        out.append(f'rules.member_kill must be {MEMBER_KILL} (user decision {DECIDED})')
    if rules.get('tier_pause') != TIER_PAUSE:
        out.append(f'rules.tier_pause must be {TIER_PAUSE} (user decision {DECIDED})')
    if rules.get('sizing') != 'equal-risk':
        out.append('rules.sizing must be "equal-risk"')
    if (rules.get('decided'), rules.get('by')) != (DECIDED, 'user'):
        out.append(f'rules must record decided = "{DECIDED}" and by = "user"')
    members = roster.get('member') or []
    out += _promotion_rule_problems(roster, len(members))
    out += _promotion_experiment_problems(roster, experiments_dir, results_dir)

    # start and review: placeholders until the explore trader's first release PR sets them
    start, review = roster.get('start', ''), roster.get('review', '')
    if start or review or trading:
        s, r = _date(start), _date(review)
        if s is None or len(str(start)) != 10:
            out.append('start is unset: the explore trader\'s first release PR sets it; no order before it is set'
                       if not start else f'start {start!r} is not an ISO date')
        else:
            if registered and s <= registered:
                out.append(f'start {s} must be after registration {registered} (pre-registration comes first)')
            try:
                want = review_date(s)
            except ValueError as error:
                out.append(f'start {s}: {error}')
            else:
                if r != want:
                    out.append(f'review must be {want}, session {BOX_SESSIONS} from start {s} (got {review!r})')

    comparators = roster.get('comparators') or {}
    if sorted(comparators) != sorted(COMPARATORS):
        out.append(f'comparators must be exactly {list(COMPARATORS)}')
    for key, comp in comparators.items():
        weights = (comp or {}).get('weights')
        if weights is not None and abs(sum(weights.values()) - 1) > 1e-9:
            out.append(f'comparator {key}: weights must sum to 1')
        if not (comp or {}).get('what'):
            out.append(f'comparator {key}: say what it is')

    budgets = roster.get('budgets') or {}
    for venue in VENUES:
        budget = budgets.get(venue) or {}
        reserved = budget.get('reserved', {})
        if budget.get('max_long_gross') != COHORT_LONG[venue] or reserved != RESERVED[venue]:
            out.append(f'budgets.{venue}: max_long_gross must be {COHORT_LONG[venue]} with reserved {RESERVED[venue]} '
                       f'(user decision {DECIDED}; the same-day AI sleeve trades 5% of the explore account)')
        if (budget.get('max_long_gross') or 0) + sum((reserved or {}).values()) > ACCOUNT_LONG_MAX + 1e-12:
            out.append(f'budgets.{venue}: cohort long exposure plus reserved sleeves is over {ACCOUNT_LONG_MAX:.0%} '
                       'of the account (no borrowing for longs)')
        if budget.get('member_cap') != MEMBER_CAP[venue]:
            out.append(f'budgets.{venue}.member_cap must be {MEMBER_CAP[venue]} (user decision {DECIDED})')
    crypto = budgets.get('crypto-demo') or {}
    if (crypto.get('budget_env'), crypto.get('budget_usd')) != (CRYPTO_BUDGET_ENV, CRYPTO_BUDGET_USD):
        out.append(f'budgets.crypto-demo must be {CRYPTO_BUDGET_ENV} = {CRYPTO_BUDGET_USD}, separate from '
                   f'PERPS_BUDGET_USD (user decision {DECIDED})')

    if not members:
        out.append('no members')
    admitted = admission(experiments_dir, results_dir)
    sizes = cohort_sizes(roster, results_dir)
    seen_names, seen_ids, gross = set(), set(), {v: 0.0 for v in VENUES}
    for i, m in enumerate(members):
        name = m.get('experiment')
        where = f'member {m.get("id") or i} ({name})'
        if not name:
            out.append(f'{where}: experiment missing')
            continue
        if name in seen_names:
            out.append(f'{where}: duplicate member {name}')
        if m.get('id') in seen_ids or not m.get('id'):
            out.append(f'{where}: missing or duplicate id')
        seen_names.add(name)
        seen_ids.add(m.get('id'))
        source = m.get('source')
        if source not in SOURCES:
            out.append(f'{where}: source must be one of {SOURCES}')
            continue
        state = _results(name, results_dir)
        steps = BOX_STEPS.get(m.get('venue'), BOX_SESSIONS)
        if source == 'results':
            if not state or not (state.get('holdout') or {}).get('stress'):
                out.append(f'{where}: no results json with a holdout (a forward-only member freezes its own config)')
                continue
            out += _copied_problems(where, m, state)
            out += _frozen_problems(where, m, name, experiments_dir, state)
            verdict = admitted.get(name)
            if verdict is None:
                out.append(f'{where}: no committed spec lab/experiments/{name}.toml')
            elif verdict['reasons'] or verdict['verdict'] != 'FAIL':
                out.append(f'{where}: not admitted by {ADMISSION_RULE}: {verdict["reasons"] or verdict["verdict"]}')
            venue = (verdict or {}).get('venue')
            stress = state['holdout']['stress']
            out += _expected_problems(where, m, stress.get('sharpe'), stress.get('vol'), steps)
            avg_long = stress.get('avg_long')
        else:  # forward-only: parameters frozen here, zero-edge prior, no holdout to copy
            if state and state.get('holdout'):
                out.append(f'{where}: has a results json holdout; admit it from results, do not re-freeze it')
            if not isinstance(m.get('config'), dict) or not m['config']:
                out.append(f'{where}: a forward-only member freezes a non-empty config in the roster')
            if not isinstance(m.get('hypothesis'), str) or not m['hypothesis'].strip():
                out.append(f'{where}: hypothesis missing')
            if m.get('strategy') not in STRATEGIES:
                out.append(f'{where}: strategy {m.get("strategy")!r} is not registered in the daily engine')
            if _date(m.get('frozen')) is None:
                out.append(f'{where}: frozen (the date its parameters were frozen) missing')
            venue = venue_for(m.get('universe') or [])
            if venue is None:
                out.append(f'{where}: universe does not route to an explore venue')
            prior = m.get('prior') or {}
            if prior.get('sharpe') != 0.0 or not prior.get('source'):
                out.append(f'{where}: a forward-only prior is zero edge (prior.sharpe = 0.0) with a vol source')
            out += _expected_problems(where, m, 0.0, prior.get('vol'), steps)
            avg_long = None
        execution = EXECUTION.get(m.get('strategy'))
        if m.get('execution') != execution or execution not in TRADED_EXECUTION:
            out.append(f'{where}: execution must be the engine\'s {execution!r} and one of {TRADED_EXECUTION}')
        want_signal = EARLY_SIGNAL if execution == 'close' else COMPLETED_BARS
        if m.get('signal') != want_signal:
            out.append(f'{where}: signal must be "{want_signal}"')
        if m.get('venue') not in VENUES or m.get('venue') != venue:
            out.append(f'{where}: venue must be {venue!r} (stock -> alpaca-explore, crypto -> crypto-demo)')
        if m.get('early_evidence'):
            value = _pointer(m['early_evidence'], root)
            if not isinstance(value, (int, float)):
                out.append(f'{where}: early_evidence {m["early_evidence"]} does not resolve to a number')
            elif state:
                out += _expected_problems(where, m, value, state['holdout']['stress'].get('vol'), steps,
                                          'expected_early')
        if m.get('kill') != MEMBER_KILL:
            out.append(f'{where}: kill must be the cohort rule {MEMBER_KILL}')
        if m.get('comparator') not in COMPARATORS:
            out.append(f'{where}: comparator must be one of {COMPARATORS}')
        elif (m['comparator'] == 'passive-crypto') != (m.get('venue') == 'crypto-demo') and m['comparator'] != 'cash':
            out.append(f'{where}: comparator {m["comparator"]} does not match its asset class')
        want_long = max_long_gross(m.get('strategy'), m.get('config') or {})
        if m.get('max_long_gross') != want_long:
            out.append(f'{where}: max_long_gross must be {want_long}, read from its strategy code')
        if isinstance(avg_long, (int, float)) and avg_long > want_long + 1e-6:
            out.append(f'{where}: holdout average long exposure {avg_long} is above the code bound {want_long}')
        size = m.get('size')
        if not isinstance(size, (int, float)) or size <= 0 or size != sizes.get(name):
            out.append(f'{where}: size {size} differs from the equal-risk rule ({sizes.get(name)})')
        if isinstance(size, (int, float)) and size > MEMBER_CAP.get(m.get('venue'), 1.0) + 1e-12:
            out.append(f'{where}: size {size} above the venue member cap {MEMBER_CAP.get(m.get("venue"))}')
        if isinstance(size, (int, float)) and m.get('venue') in gross:
            gross[m['venue']] += size * want_long
        blockers = readiness(m)
        if m.get('ready') is not (not blockers) or sorted(m.get('not_ready') or []) != blockers:
            out.append(f'{where}: ready must be {not blockers} with not_ready {blockers}')
        out += _card_problems(where, m.get('card'))
        out += _promotion_problems(where, m, roster, experiments_dir, results_dir)
    for venue, total in gross.items():
        if total > COHORT_LONG[venue] + 1e-9:
            out.append(f'{venue}: worst-case long exposure {total:.4f} is over the cohort share {COHORT_LONG[venue]:.0%} '
                       'of the account')

    # every spec whose holdout was seen by registration day is accounted for, in or out, with the rule's reasons
    excluded = {e.get('experiment'): e for e in roster.get('excluded') or []}
    for name in set(excluded) & seen_names:
        out.append(f'{name}: listed both as a member and as excluded')
    for name, e in excluded.items():
        verdict = admitted.get(name)
        if verdict is None:
            out.append(f'excluded {name}: no committed spec')
        elif not verdict['reasons']:
            out.append(f'excluded {name}: {ADMISSION_RULE} admits it; admission is mechanical')
        elif sorted(e.get('reasons') or []) != sorted(verdict['reasons']):
            out.append(f'excluded {name}: reasons {e.get("reasons")} differ from {ADMISSION_RULE} {verdict["reasons"]}')
        if not e.get('why'):
            out.append(f'excluded {name}: say why in plain words')
    for name, verdict in admitted.items():
        if name in seen_names or name in excluded:
            continue
        seen_by = _date((((_results(name, results_dir) or {}).get('holdout') or {}).get('at') or ''))
        if verdict['kind'] != 'backtest' or seen_by is None or (registered and seen_by > registered):
            continue  # a study, or a spec whose holdout came after registration: a later cohort's question
        out.append(f'{name}: holdout seen by registration but neither a member nor excluded')

    for plan in roster.get('planned') or []:
        where = f'planned {plan.get("source")}'
        if not plan.get('source') or plan.get('kind') not in PLAN_KINDS or plan.get('readiness') not in READINESS:
            out.append(f'{where}: needs source, kind in {PLAN_KINDS} and readiness in {READINESS}')
        if _date(plan.get('roster_by')) is None or not plan.get('data') or not plan.get('gate'):
            out.append(f'{where}: needs roster_by (ISO date), data and gate')
    return out


def validate(roster: dict | None = None, *, trading: bool = False, **dirs) -> dict:
    """``roster`` (default: the committed cohort) if it passes ``problems``; else ``RosterError``. The explore trader
    calls ``validate(trading=True)`` before any order, then trades ``tradeable(roster)`` only."""
    roster = load() if roster is None else roster
    found = problems(roster, trading=trading, **dirs)
    if found:
        raise RosterError(found)
    return roster


def card_problems(cards: dict, *, experiments_dir: Path = EXPERIMENTS, results_dir: Path = RESULTS) -> list[str]:
    """The PASS/INCUBATE strategy cards (Correction 10 of docs/state/2026-09-28-program.md (in git history)): one card per gated
    backtest, fields copied from its results json. These are not explore members; the cards only explain them."""
    out = []
    if cards.get('schema') != SCHEMA:
        out.append(f'schema must be {SCHEMA}')
    admitted = admission(experiments_dir, results_dir)
    want = {n for n, v in admitted.items() if 'gated' in v['reasons']}
    listed = [c.get('experiment') for c in cards.get('sleeve') or []]
    if len(listed) != len(set(listed)):
        out.append('duplicate cards')
    if set(listed) != want:
        out.append(f'cards must cover exactly the PASS/INCUBATE backtests {sorted(want)}; got {sorted(set(listed))}')
    for c in cards.get('sleeve') or []:
        name = c.get('experiment')
        where = f'sleeve {name}'
        state = _results(name, results_dir) if name else None
        spec = _spec(name, experiments_dir) if name else None
        if not state or spec is None:
            out.append(f'{where}: no results json or spec')
            continue
        out += _copied_problems(where, c, state)
        if c.get('live') != spec.get('live', True):
            out.append(f'{where}: live differs from its spec')
        stress = state['holdout']['stress']
        venue = venue_for(spec.get('universe') or [])
        out += _expected_problems(where, c, stress.get('sharpe'), stress.get('vol'), BOX_STEPS.get(venue, BOX_SESSIONS))
        if c.get('comparator') not in COMPARATORS:
            out.append(f'{where}: comparator must be one of {COMPARATORS}')
        out += _card_problems(where, c.get('card'))
    return out


# ---------------------------------------------------------------- report

def cohort_rows(roster: dict) -> list[dict]:
    """One row per member for tables: id, experiment, verdict, holdout Sharpe, role, P(loss), comparator, size."""
    return [{'id': m['id'], 'experiment': m['experiment'], 'verdict': m.get('verdict', 'forward-only'),
             'venue': m['venue'], 'signal': m['signal'], 'sharpe': m['expected']['sharpe'],
             'role': ', '.join(m['card']['role']), 'p_loss': m['expected']['p_loss'],
             'p_kill': m['expected']['p_kill'], 'comparator': m['comparator'], 'size': m['size'],
             'ready': m['ready'], 'not_ready': m.get('not_ready') or []}
            for m in roster.get('member') or []]


def main() -> int:
    roster, cards = load(ROSTER), load(CARDS)
    found = problems(roster) + card_problems(cards)
    print(f'{ROSTER.relative_to(LAB.parent)}: {"valid" if not found else "REFUSED"} ({LABEL})')
    for p in found:
        print('  -', p)
    print('\nid   experiment                      venue           signal          SR     P(loss) P(kill) size    ready  role')
    for r in cohort_rows(roster):
        ready = 'yes' if r['ready'] else ','.join(r['not_ready'])
        print(f"{r['id']:4} {r['experiment']:31} {r['venue']:15} {r['signal']:15} {r['sharpe']:6.3f} "
              f"{r['p_loss']:7.3f} {r['p_kill']:7.3f} {r['size']:.4f}  {ready:6} {r['role']}")
    n = len(roster.get('member') or [])
    try:
        bar = f'{promotion_t_bar(n):.2f} (simulated for the registry holdout t at {T_BAR_SESSIONS} sessions)'
    except ValueError as error:
        bar = str(error)
    print(f'\npromotion bar for cohort N = {n}: holdout t >= {bar}')
    print('luck benchmark, normal approximation: best of N zero-edge members')
    print('N    E[max t]  q95 t   Sharpe@63  Sharpe@126  Sharpe@252')
    for row in luck_table(sorted(set(range(5, 21)) | {n})):
        s = row['sharpe']
        print(f"{row['n']:<4} {row['expected_t']:8.3f} {row['q95_t']:7.3f} {s[63]:10.3f} {s[126]:11.3f} {s[252]:11.3f}")
    return 1 if found else 0


if __name__ == '__main__':
    raise SystemExit(main())
