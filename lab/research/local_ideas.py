"""The local idea loop (ADR 0036): the owner PC's local model proposes experiments, the gate decides.

One run, nightly on the owner's PC (``ops/pc/research_local.sh ideas``, ``ops/pc/pc_loop.ps1``):

1. The model (Ollama, ``LAB_OLLAMA_MODEL``, qwen3:14b by default, free) reads the strategy library as templates
   (every committed spot backtest toml with its strategy's parameters and its result), the closed families and its
   own scored record (``lab/results/local_ideas.jsonl``), and proposes at most ``MAX_IDEAS`` new experiments. Its
   answer's JSON schema (``schema``) holds the guards its grammar can: a valid name, only that template's eligible
   symbols (its asset class, never its own), its strategy's numeric parameters, at most two of them a two-value
   grid. ``shape`` maps the grid to a table, drops a repeated symbol, keeps the grid over a fixed value of the same
   parameter and suffixes a taken name, recording each repair. Each raw answer is kept, bounded and pruned, in
   ``lab/results/local_ideas_raw.jsonl`` so a refusal can be traced to what the model wrote.
2. Deterministic checks refuse what breaks a rule (``problems``): an unknown template or parameter, more than
   ``MAX_CONFIGS`` configurations, a universe more than half the template's (a variant, not a new market), a symbol
   outside the template's asset class, a template whose strategy trades its own pinned symbols, a name that extends
   a PASS or INCUBATE experiment's, a closed family, a hypothesis that cites no paper, or one within ``SIMILAR``
   cosine of a committed or earlier hypothesis. Since #2286 a symbol must also be the kind its template trades and
   what the idea calls it (``symbol_problems``: SLB and PFE are not commodity ETFs), and a citation must resolve
   against the papers committed experiments cite (``bibliography``, ``unresolved``); both checks are offline.
   Since #2863 each symbol needs a close on ``registry.HISTORY`` (80%) of the development window's sessions
   (``history_problems``, from the data cache): MTUM and QUAL, listed 2013, were run on 1997-2001. Since #2672 a
   selection parameter (``SELECTION``: top-N) below the universe's size in no configuration is ``degenerate-grid``
   (``grid_problems``): two bond ETFs at top 3 were held 50/50 in every configuration and tested no momentum.
   Since #3057 a hypothesis naming crypto needs a coin or a coin ETF, and a spec (strategy, universe, fixed, grid)
   equal to a committed experiment's or an earlier idea's of the same run is a duplicate (``duplicate_problems``).
   Since #3464 a citation resolves only against a hand-made experiment that cites it and trades the idea's market
   (``market``, ``cited_markets``, ``off_market``): Liu & Tsyvinski (2021), cited only by crypto experiments, cited
   for bond or sector ETFs is ``citation-off-market`` (QUEUE rows 82, 84, 92 and 93). A template whose QUEUE.md row
   closed as a design failure with no holdout look (``design_failed``) seeds no new idea (row 93 started from 92's).
   Since #3495 the closed families are QUEUE.md's whole header and the owner's trend park (``CLOSED_FAMILIES``,
   named in the prompt), an overlay on a closed strategy is closed too, a toml the loop wrote is no template
   (``_loop_made``), and a symbol parameter the base strategy takes (risky = ["SPY"]) pins a template.
3. A survivor is pre-registered as ``lab/experiments/<name>.toml``: the template's windows, costs and benchmark,
   ``live = false``, the template (and its family) in ``trial_family`` so the DSR deflates by every trial behind it.
   It is ``registered`` the local day it is written (git's date for its commit); when the template's holdout sits on
   a spent window (ADR 0040, ``spent_windows.check``) its holdout is forward instead (``holdout_for``), so the gate
   does not refuse it.
   ``registry.develop`` runs it on the development window; every configuration is a trial in ``trials.jsonl``.
   The loop then registers it as a hand-made experiment is (#2310): its family is the rule ``loop_family`` checks
   (the golden test accepts no other), and the explore roster excludes it with ``explore.admission``'s reasons.
4. Every proposal, refused or run, is appended to ``local_ideas.jsonl``, which the next run's prompt shows the model:
   that is how it improves. An idea that meets its development bar gets a ``QUEUE.md`` row; its one holdout look
   is the weekly research loop's, after the research-review (AGENTS.md). This module never runs a holdout.
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from lab.data import loaders as data
from lab.research import registry
from lab.strategies.library import STRATEGIES

OLLAMA = os.environ.get('LAB_OLLAMA_URL', 'http://127.0.0.1:11434')
MODEL = os.environ.get('LAB_OLLAMA_MODEL', 'qwen3:14b')
EMBED_MODEL = os.environ.get('LAB_OLLAMA_EMBED', 'nomic-embed-text')
# WSL with mirrored networking (docs/operations/local-pc.md) reaches the Windows host's 127.0.0.1 directly; under the default
# NAT networking it cannot, but Windows' own curl.exe, run through WSL interop, can. The fallback runs only when the
# direct request cannot connect (a URLError): an HTTP error means Ollama answered and a timeout while it generates
# means it is busy, so both are raised as is rather than run a second time through curl.exe.
WINDOWS_CURL = Path('/mnt/c/Windows/System32/curl.exe')
NUM_CTX = 12288          # qwen3:14b's 9.3 GB plus this context fits the RTX 5070's 12 GB
# The grammar cannot hold uniqueItems: unpenalised, qwen3:14b looped on one symbol ("VZ" ten times) in 3 of 12
# dry-run proposals (2026-11-11, #2266). A repeat penalty stops that; at 1.5 over 256 tokens it also bent the
# numbers (a rebalance of -38, a band of 1461), so it is mild and short.
SAMPLING = {'temperature': 0.7, 'num_ctx': NUM_CTX, 'repeat_penalty': 1.2, 'repeat_last_n': 64}
MAX_IDEAS = 6
MAX_CONFIGS = 4
MAX_GRID = 2             # two-value grids: 2**MAX_GRID == MAX_CONFIGS
SIMILAR = 0.92
# Parameters that hold that many names of the universe (sector_momentum, sector_52w_high, sector_residual_momentum,
# sector_rs_ls, crypto_xsmom): at or above the universe's size the strategy holds every name and ranks nothing (#2672).
SELECTION = ('top',)
RAW_CHARS = 20000        # a raw answer kept for audit is cut to this many characters
RAW_KEEP = 60            # raw answers kept: about three weeks of nightly runs
SHOWN = 40               # memory rows the prompt shows
# The families lab/experiments/QUEUE.md closes (its header, #3495) and the owner's trend park (LEDGER 2026-11-21,
# #2805 item 6), held here once: tests/research/test_local_ideas.py pins that every family the header names has an
# entry and that the strategy of every member #3495 lists is closed. A closed strategy is never a template, nor an
# overlay on one (``OVERLAYS``, by its ``base``); a closed word is never in a hypothesis; the prompt names each family.
# Families only a study trades (Kalshi, Polymarket) have words only: the loop runs spot backtests.
CLOSED_FAMILIES = {
    'mean reversion': ({'ibs_reversion', 'rsi2', 'st_reversal_ls', 'low_52w_rebound', 'rsi_divergence'},
                       ('mean reversion', 'mean-reversion', 'reversal', 'rebound')),
    'calendar effects': ({'turn_of_month', 'halloween', 'pre_fomc', 'overnight'},
                         ('calendar', 'turn of the month', 'turn-of-month', 'halloween', 'seasonal', 'day of the week',
                          'overnight')),
    'single-stock long-short': ({'high52_ls', 'xs_momentum_ls', 'news_drift'}, ('single-stock long-short',)),
    'Kalshi taker scanners': (set(), ('kalshi',)),
    'Kalshi taker timing': (set(), ('kalshi',)),
    'Polymarket taker ideas': (set(), ('polymarket',)),
    'Single-index-vs-cash macro and sentiment switches': (
        {'credit_filter', 'net_liquidity', 'crypto_signal_equity', 'crypto_signal_equity_yahoo', 'options_sentiment',
         'vol_regime', 'vrp_timing', 'inflation_commodities', 'growth_trend', 'oil_shock', 'dollar_em',
         'copper_gold_duration', 'macro_momentum_duration', 'curve_duration', 'gold_real_rate', 'fed_stance',
         'vix_regime_ls'},
        ('market timing', 'credit spread', 'sentiment')),
    'Crypto on-chain and sentiment timing': (
        {'mvrv_valuation', 'network_growth', 'coinbase_premium', 'fear_greed_exit', 'us_m2', 'hash_ribbons',
         'stablecoin_supply'},
        ('on-chain', 'hash rate', 'stablecoin', 'fear and greed', 'mvrv')),
    'trend variants': ({'sma_trend', 'sma_trend_ls', 'tsmom', 'tsmom_ls', 'tsmom_turning_ls', 'golden_cross',
                        'high_52w_trend', 'kama_trend', 'macd_trend', 'crypto_trend', 'crypto_trend_basket'},
                       ('trend following', 'trend-following', 'time-series momentum', 'time series momentum',
                        'moving average', 'moving-average'))}
CLOSED_STRATEGIES = {s for strategies, _ in CLOSED_FAMILIES.values() for s in strategies}
CLOSED_WORDS = tuple(dict.fromkeys(w for _, words in CLOSED_FAMILIES.values() for w in words))
OVERLAYS = ('vol_managed', 'forecast_vol_managed')  # each trades its ``base`` strategy, scaled
DROPPED_KEYS = ('tier', 'allocation', 'allocation_rule', 'live')
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{3,48}$')
# The loop's notes, toml header and cohort `why` keep this module's pre-C10 path as written (#2231): a record format
# LOOP_NOTE parses back from the committed tomls, not a pointer to the file.
LOOP_NOTE = re.compile(r'^Proposed by the local model .+? on \d{4}-\d{2}-\d{2} from the template '
                       r'([a-z0-9][a-z0-9-]*) \(lab/local_ideas\.py')
YEAR = re.compile(r'\b(19[5-9]\d|20[0-2]\d)\b')
TICKER = re.compile(r'^[A-Z]{1,5}(/USD)?$')  # a symbol held in a strategy parameter (risky = "GLD")
GATED = ('PASS', 'INCUBATE')
PLACEHOLDER = re.compile(r'\(\s*authors?\b|\byear\s*\)', re.I)  # "(Author, 2023)": a template, not a citation
# A cited paper, as hypotheses write one: "Moskowitz, Ooi & Pedersen 2012", "Kaminski & Lo (2014)", "Clare et al. (2013)".
SURNAME = (r"(?:(?:[Dd]e|[Vv]an|[Vv]on)\s+)?[A-Z][A-Za-zÀ-ÿ'’\-]*[a-zà-ÿ][A-Za-zÀ-ÿ'’\-]*"
           r"(?:\s+(?:de|van|der|von|da|del|di|le|la)\s+[A-Z][A-Za-zÀ-ÿ'’\-]+)?")
CITE = re.compile(rf"({SURNAME}(?:(?:,\s*|,?\s+(?:&|and)\s+){SURNAME})*(?:\s+et\s+al\.?)?),?\s+\(?"
                  r"(19[5-9]\d|20[0-2]\d)\b")
KIND_LABEL = {'etf': 'ETFs', 'stock': 'single stocks', 'crypto': 'crypto', 'other': 'other series'}
# A QUEUE.md row's status as the research-review closes a design failure: "FAIL 2026-11-23 (design failure, holdout
# never looked at, #3460)" (rows 82, 84, 92 and 93).
QUEUE_ROW = re.compile(r'^\|\s*\d+\s*\|\s*([a-z0-9][a-z0-9-]*)\s*\|')
DESIGN_FAIL = re.compile(r'\bFAIL \d{4}-\d{2}-\d{2} \(design failure, holdout never looked at\b')


def memory_path() -> Path:
    return registry.RESULTS / 'local_ideas.jsonl'


def raw_path() -> Path:
    return registry.RESULTS / 'local_ideas_raw.jsonl'


def keep_raw(row: dict) -> None:
    """Append one raw model answer (cut to ``RAW_CHARS``) and keep only the last ``RAW_KEEP``."""
    path = raw_path()
    old = path.read_text().splitlines() if path.exists() else []
    row = {**row, 'raw': row['raw'][:RAW_CHARS], 'raw_chars': len(row['raw'])}
    lines = [line for line in old if line.strip()] + [json.dumps(row, sort_keys=True)]
    path.write_bytes(''.join(line + '\n' for line in lines[-RAW_KEEP:]).encode())


def queue_path() -> Path:
    return registry.EXPERIMENTS / 'QUEUE.md'


def roster_path() -> Path:
    from lab.explore import roster as explore
    return explore.ROSTER


def _crypto(symbol: str) -> bool:
    return symbol.endswith('-USD') or symbol.endswith('/USD')


def _numeric(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _params(strategy: str) -> dict:
    """The strategy's keyword parameters and their defaults (its first argument is the price panel)."""
    sig = inspect.signature(STRATEGIES[strategy])
    return {k: p.default for k, p in list(sig.parameters.items())[1:] if p.default is not inspect.Parameter.empty}


def _result(name: str) -> str:
    """A template's result in a few words, from its results file."""
    path = registry.RESULTS / f'{name}.json'
    if not path.exists():
        return 'unrun'
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return 'unreadable'
    holdout = doc.get('holdout') or {}
    if holdout.get('verdict'):
        return f"holdout {holdout['verdict']}"
    dsr = doc.get('dev_dsr')
    return f'dev DSR {dsr:.2f}' if _numeric(dsr) else 'unrun'


def design_failed() -> set[str]:
    """The experiments whose QUEUE.md row records a FAIL closed as a design failure, the holdout never looked at
    (#3464). The row is the signal: the research-review closes there and leaves the results file as developed."""
    path = queue_path()
    lines = path.read_text().splitlines() if path.exists() else []
    return {m.group(1) for line in lines for m in [QUEUE_ROW.match(line)] if m and DESIGN_FAIL.search(line)}


def closed(strategy: str, fixed: dict) -> bool:
    """``strategy``, or an overlay's ``base`` (its ``fixed`` value or default), is in a closed family."""
    if strategy in OVERLAYS:
        strategy = fixed.get('base', _params(strategy).get('base'))
    return strategy in CLOSED_STRATEGIES


def _loop_made(raw: dict) -> bool:
    """The toml ``raw`` is one this loop wrote: its hypothesis passed no person or research-review, and its two-symbol
    universes seeded 19 of the loop's first 62 proposals (bond-momentum-volmanaged-replication alone 13)."""
    return isinstance(raw.get('notes'), str) and bool(LOOP_NOTE.match(raw['notes']))


def templates() -> dict[str, dict]:
    """Every committed hand-made spot backtest toml a new idea may start from, with what the prompt and the checks
    need; never one of a closed family (``closed``), one the loop wrote (``_loop_made``) or one whose design failed
    its research-review (``design_failed``: row 93 was built on row 92's)."""
    out, failed = {}, design_failed()
    for path in sorted(registry.EXPERIMENTS.glob('*.toml')):
        if path.stem in failed:
            continue
        try:
            raw = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        strategy = raw.get('strategy')
        if (raw.get('kind', 'backtest') != 'backtest' or raw.get('instrument', 'spot') != 'spot'
                or strategy not in STRATEGIES or closed(strategy, raw.get('fixed') or {}) or _loop_made(raw)
                or not raw.get('universe')):
            continue
        try:
            if tomllib.loads(dumps(raw)) != raw:  # only tomls this module can copy faithfully
                continue
        except TypeError:
            continue
        out[path.stem] = {'raw': raw, 'strategy': strategy, 'universe': list(raw['universe']),
                          'params': _params(strategy), 'result': _result(path.stem),
                          'crypto': all(_crypto(s) for s in raw['universe'])}
    return out


def symbols(catalog: dict, crypto: bool) -> set[str]:
    """The symbols committed experiments of one asset class already trade: data the desk is known to load."""
    return {s for t in catalog.values() if t['crypto'] == crypto for s in t['universe']}


def identities(catalog: dict) -> dict[str, str]:
    """Each committed symbol's kind, 'etf', 'stock' or 'crypto' (#2286: the loop proposed SLB and PFE as commodity
    ETFs): an ETF in the desk's tables (``registry.ETFS``, ``intel.OVERVIEW``, ``book.ASSET_CLASS`` and
    ``book.CRYPTO_ETF``), a single stock in ``intel.BIG_NAMES``, and an unlisted symbol of a committed universe whose
    listed members are all of one kind (country ETFs beside EWJ, large caps beside PFE). Anything else is absent."""
    from lab.desk import book, intel
    known = {**dict.fromkeys(intel.BIG_NAMES, 'stock'),
             **dict.fromkeys(registry.ETFS | set(book.ASSET_CLASS) | set(book.CRYPTO_ETF)
                             | {s for group in intel.OVERVIEW.values() for s in group}, 'etf')}
    out = dict(known)
    for t in catalog.values():
        kinds = {known[s] for s in t['universe'] if s in known}
        for s in t['universe']:
            if _crypto(s):
                out[s] = 'crypto'
            elif len(kinds) == 1:
                out.setdefault(s, next(iter(kinds)))
    return out


def kinds(t: dict, ids: dict[str, str]) -> set[str]:
    """The kinds of template ``t``'s symbols: the only kinds a replication of it may trade."""
    return {ids.get(s, 'other') for s in t['universe']}


def market(universe: list[str], ids: dict[str, str]) -> set[str]:
    """The kinds a universe mostly trades (every kind tied for the most symbols): a coin ETF (IBIT) or a bare coin
    (BTC) counts as crypto, and ai-intraday-news' 97 stocks beside 40 ETFs make it a single-stock experiment."""
    from lab.desk import book
    coins = {s.split('/')[0] for s in data.CRYPTO}
    counts: dict[str, int] = {}
    for s in dict.fromkeys(universe):
        kind = 'crypto' if s in book.CRYPTO_ETF or s in coins else ids.get(s, 'other')
        counts[kind] = counts.get(kind, 0) + 1
    return {k for k, n in counts.items() if n == max(counts.values())}


def asset_words() -> list[tuple[re.Pattern, set[str]]]:
    """Asset classes a hypothesis may name, each with the symbols of the desk's tables that hold it: a group of
    ``intel.OVERVIEW`` or a class of ``book.ASSET_CLASS`` by its common words, and each cross-asset ETF of
    ``intel.OVERVIEW`` (commodities, rates and credit, FX, countries) by its display name. Equity sectors and styles
    are left out: "technology stocks" trade fine without XLK."""
    from lab.desk import book, intel
    ov, by_class = intel.OVERVIEW, lambda *cs: {s for s, c in book.ASSET_CLASS.items() if c in cs}  # noqa: E731
    groups = {r'commodit(?:y|ies)': set(ov['Commodities']) | by_class('Commods', 'Gold'),
              r'bonds?|treasur(?:y|ies)|credit': set(ov['Rates & credit']) | by_class('Rates', 'Credit'),
              r'currenc(?:y|ies)|foreign exchange': set(ov['Dollar & FX']),
              r'emerging': by_class('EM equity'), r'real estate|REITs?': by_class('REIT'),
              # #3057: a crypto momentum hypothesis was run on BIL and DBC
              r'crypto(?:currenc(?:y|ies)|s)?|bitcoin': (set(data.CRYPTO) | {s.replace('/', '-') for s in data.CRYPTO}
                                                         | set(book.CRYPTO_ETF))}
    out = [(re.compile(rf'\b(?:{w})\b', re.I), syms) for w, syms in groups.items()]
    for group in ('World', 'Commodities', 'Rates & credit', 'Dollar & FX'):
        for s, name in ov[group].items():
            term = re.sub(r'\s+\d.*$', '', name)  # 'Treasuries 1-3y' -> 'Treasuries'
            out.append((re.compile(rf'\b{re.escape(term)}s?\b', 0 if term.isupper() else re.I), {s}))
    return out


def symbol_problems(idea: dict, t: dict, catalog: dict) -> list[str]:
    """What the idea's symbols are against what it and its template call them (#2286): a kind the template does not
    trade, single stocks called ETFs, a named asset class none of its symbols holds."""
    ids, universe, out = identities(catalog), idea['universe'], []
    unknown = sorted(set(universe) - symbols(catalog, t['crypto']))
    if unknown:
        out.append(f"symbols outside the template's asset class or the desk's data: {', '.join(unknown)}")
    allowed = kinds(t, ids)
    wrong = sorted(s for s in set(universe) - set(unknown) if ids.get(s, 'other') not in allowed)
    if wrong:
        out.append(f"{', '.join(wrong)}: {' and '.join(sorted({KIND_LABEL[ids.get(s, 'other')] for s in wrong}))}, "
                   f"outside the template's asset class ({' and '.join(sorted(KIND_LABEL[k] for k in allowed))})")
    hypothesis = str(idea.get('hypothesis') or '')  # "why" may name the template's markets, not the idea's
    stocks = sorted(s for s in universe if ids.get(s) == 'stock')
    if stocks and re.search(r'\bETFs?\b', hypothesis):
        out.append(f"the hypothesis calls its symbols ETFs but {', '.join(stocks)} "
                   f"{'is a single stock' if len(stocks) == 1 else 'are single stocks'}")
    named = [(m.group(0), syms) for word, syms in asset_words() for m in [word.search(hypothesis)] if m]
    if named and not any(set(universe) & syms for _, syms in named):
        out.append(f"the hypothesis names {', '.join(dict.fromkeys(w.lower() for w, _ in named))} but none of "
                   f"{', '.join(universe)} holds it")
    return out


def spec_key(raw: dict) -> str:
    """What an experiment tests, whatever its name (#3057): its strategy, universe (as a set), fixed parameters and
    grid (each list as a set). Two tomls with one key run the same trials."""
    return json.dumps({'strategy': raw.get('strategy'), 'universe': sorted(map(str, raw.get('universe') or [])),
                       'fixed': raw.get('fixed') or {},
                       'grid': {k: sorted(v) if isinstance(v, list) else v for k, v in (raw.get('grid') or {}).items()}},
                      sort_keys=True, default=str)


def registered_specs() -> dict[str, str]:
    """``spec_key`` of every committed experiment toml, to the first name that holds it."""
    out: dict[str, str] = {}
    for path in sorted(registry.EXPERIMENTS.glob('*.toml')):
        try:
            raw = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        out.setdefault(spec_key(raw), path.stem)
    return out


def duplicate_problems(raw: dict, registered: dict[str, str]) -> list[str]:
    """The experiment document ``raw`` re-runs a registered experiment under another name (#3057: two names, one spec,
    identical trials, and the family deflation counted it twice)."""
    same = registered.get(spec_key(raw))
    return [f'the same strategy, universe, fixed parameters and grid as {same}: a duplicate, not a new test'] if same else []


def closes(syms: list[str]):
    """Daily closes of ``syms`` from the desk's data cache (the panel ``registry.develop`` loads next anyway)."""
    return data.panel(syms, 'close')


def history_problems(raw: dict, closes: Callable = closes) -> list[str]:
    """Universe symbols of the experiment document ``raw`` with a close (their own or their proxy's) on under
    ``registry.HISTORY`` of its development window's sessions, the sessions on which any loaded series has a close
    (#2863: MTUM and QUAL, listed 2013, on a 1997-2001 window ran two one-day trials at Sharpe 0). It fails closed:
    no price data, no experiment."""
    start, end = raw['dev'][0], raw['dev'][1]
    universe, proxies = list(raw['universe']), dict(raw.get('proxies') or {})
    loaded = list(dict.fromkeys(universe + [p for s, p in proxies.items() if s in universe]
                                + [b for b in [raw.get('benchmark')] if b and b != registry.EQUAL_WEIGHT]))
    try:
        frame = closes(loaded).loc[start:end]
    except Exception as e:  # noqa: BLE001 (fail closed on any loader error)
        return [f'price history not checked ({type(e).__name__}: {e}): refusing']
    sessions = registry.window_sessions(frame, start, end)
    covered = {}
    for s in universe:
        have = frame[s].notna()
        if s in proxies:
            have = have | frame[proxies[s]].notna()
        covered[s] = registry.coverage(have, sessions)
    short = [s for s in universe if covered[s] < registry.HISTORY]
    if not short:
        return []
    return [f"{', '.join(short)} {'has' if len(short) == 1 else 'have'} closes on under {registry.HISTORY:.0%} of the "
            f"development window {start} to {end} ({', '.join(f'{s} {covered[s]:.0%}' for s in short)}): too "
            'little history to test them there']


def grid_problems(raw: dict) -> list[str]:
    """A selection parameter (``SELECTION``) of the experiment document ``raw`` at or above its universe's size in
    every configuration, its grid's, its ``fixed`` value's or the strategy's default (#2672: bond-momentum-replication
    and sector-momentum-replication-bonds held both of two bond ETFs 50/50 at top 3, so their grids tested no
    ranking, and both met the develop bar on a plain bond hold). Offline."""
    params, fixed, grid = _params(raw['strategy']), dict(raw.get('fixed') or {}), dict(raw.get('grid') or {})
    n, out = len(raw['universe']), []
    for k in SELECTION:
        if k not in params:
            continue
        values = grid.get(k) or [fixed.get(k, params[k])]
        if all(_numeric(v) and v >= n for v in values):
            shown = ' or '.join(str(v) for v in values)
            out.append(f"degenerate-grid: {k} is {shown} in every configuration, not below the {n}-symbol universe "
                       f"({', '.join(raw['universe'])}), so each configuration holds every symbol and ranks none")
    return out


def _handmade() -> list[dict]:
    """The committed experiments with a hypothesis that a person wrote: the loop's own tomls are left out, as
    hand-made hypotheses passed a person and the research-review, the loop's (#2286: "Liu and Teng, 2017") did not."""
    out = []
    for path in sorted(registry.EXPERIMENTS.glob('*.toml')):
        try:
            raw = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        text, notes = raw.get('hypothesis'), raw.get('notes')
        if isinstance(text, str) and not (isinstance(notes, str) and LOOP_NOTE.match(notes)):
            out.append(raw)
    return out


def _cited(text: str) -> list[tuple[str, int]]:
    return list(dict.fromkeys((m.group(1), int(m.group(2))) for m in CITE.finditer(text)))


def cited_markets(catalog: dict) -> dict[tuple[str, int], set[str]]:
    """Each paper hand-made experiments cite (authors as written, year) with the markets (``market``) of the
    experiments that cite it: the markets where the desk knows it documents an effect (#3464)."""
    ids, out = identities(catalog), {}
    for raw in _handmade():
        universe = raw.get('universe')
        traded = market([s for s in universe if isinstance(s, str)], ids) if isinstance(universe, list) else set()
        for paper in _cited(raw['hypothesis']):
            out.setdefault(paper, set()).update(traded)
    return out


def bibliography() -> list[tuple[str, int]]:
    """The papers hand-made experiments cite (authors as written, year)."""
    return list(dict.fromkeys(paper for raw in _handmade() for paper in _cited(raw['hypothesis'])))


def _names(authors: str) -> set[str]:
    return {n.lower() for n in re.findall(SURNAME, authors)}


def _cites(cited: tuple[str, int], paper: tuple[str, int]) -> bool:
    """A citation names a paper when the years match and the paper names every surname the citation gives."""
    return cited[1] == paper[1] and _names(cited[0]) <= _names(paper[0])


def unresolved(hypothesis: str, papers: list[tuple[str, int]]) -> list[str]:
    """The hypothesis' citations no paper of ``papers`` resolves (``_cites``). The repo has no free DOI or SSRN
    lookup, and a well-formed id a 14B model wrote proves nothing without one, so the desk's bibliography is what a
    citation resolves against (#2286)."""
    return [f'{a} ({y})' for a, y in _cited(hypothesis) if not any(_cites((a, y), p) for p in papers)]


def off_market(hypothesis: str, papers: dict[tuple[str, int], set[str]], traded: set[str]) -> list[str]:
    """The hypothesis' citations that resolve, but only against experiments trading another market than ``traded``
    (#3464: Liu & Tsyvinski 2021, a crypto paper, was cited for bond and sector ETF momentum), each with the markets
    its citing experiments trade."""
    out = []
    for a, y in _cited(hypothesis):
        found = [kinds for p, kinds in papers.items() if _cites((a, y), p)]
        if found and not any(kinds & traded for kinds in found):
            where = ' and '.join(sorted({KIND_LABEL[k] for kinds in found for k in kinds})) or 'no listed market'
            out.append(f'{a} ({y}) is cited only by experiments trading {where}')
    return out


def read_memory() -> list[dict]:
    path = memory_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _record(row: dict) -> str:
    if row.get('status') == 'refused':
        return f"{row.get('name')} (from {row.get('template')}): refused, {row.get('reason')}"
    if row.get('status') == 'error':
        return f"{row.get('name')} (from {row.get('template')}): error, {row.get('reason')}"
    met = 'MET the bar' if row.get('bar_met') else 'below the bar'
    return (f"{row.get('name')} (from {row.get('template')}, {', '.join(row.get('universe') or [])}): dev DSR "
            f"{row.get('dev_dsr')}, Sharpe {row.get('dev_sharpe')}, {met} {row.get('bar')}")


SYSTEM = """You are the idea generator of a paper-trading research desk. You propose new pre-registered experiments
that a strict research gate will test on a development window. Every configuration you propose counts as a trial
and raises the bar for every later one, so propose few, well-founded ideas.
Rules:
- Start from one TEMPLATE below (its strategy code, windows and costs are reused); "template" is the
  template's NAME, the first column of TEMPLATES, never a strategy name. Keep its strategy; propose a NEW
  universe from the template's ELIGIBLE symbols (its asset class, never one of its FORBIDDEN own symbols): a
  replication of the published effect in another market. Parameter-only changes of a template are refused.
- universe: 2 to 12 DIFFERENT symbols, each listed once; if fewer than 2 eligible symbols fit the effect,
  choose another template. Each symbol is what its ticker is, never what its letters suggest: a template that
  trades ETFs takes ETFs only, one that trades single stocks single stocks only, and an asset class the hypothesis
  names (commodities, emerging markets, bonds, gold) must be held by its symbols (SLB and PFE are single stocks, not
  commodity ETFs; EMR is Emerson Electric, not emerging markets).
- "fixed": only the template strategy's parameter names, each a number; leave out what keeps its default.
  "grid": at most 2 entries, each a parameter not in "fixed" with two different numbers to test (4
  configurations at most). Prefer the literature's defaults; windows and rebalance periods are positive
  numbers of sessions.
- The hypothesis is one sentence naming the economic effect, the paper from PAPERS that documented THAT effect
  with its surnames and four-digit year in brackets, and why it should hold in the new universe after costs;
  "citation" repeats those surnames and that year. A paper not in PAPERS is refused, and so is one
  cited for a market it is not listed under; a famous paper about a different effect discredits the idea.
- Never an idea of a CLOSED FAMILY below: its templates are left out, its words refused.
- name: lowercase words joined by hyphens, 4-48 characters, not an existing experiment name, and never a PASS
  or INCUBATE experiment's name with a suffix (no "etf-sma-trend-replication").
- Never a template whose strategy has a symbol parameter (risky = "GLD", safe = "BIL"): it trades that symbol
  whatever universe you give it.
- Learn from YOUR RECORD: never repeat a refused reason; a template whose replications stayed far below the bar is
  a dead direction; build on what came closest."""


def _tunable(t: dict) -> dict:
    """The template strategy's numeric parameters: the only names an idea may set."""
    return {k: v for k, v in t['params'].items() if _numeric(v)}


def _floor(default) -> int | None:
    """The lowest value a parameter may take: 0 when its default is not negative (a window, a rebalance period,
    a 0/1 flag), none otherwise."""
    return 0 if _numeric(default) and default >= 0 else None


def pinned(t: dict) -> dict:
    """The template strategy's symbol parameters with the values it runs (risky = "GLD", safe = "BIL") when its whole
    universe is those symbols, else none. Such a strategy trades its parameters' symbols whatever the universe, so a
    replication on other symbols re-runs the template (gold-real-rate-timing-replication-2, #2310). A strategy that
    only filters on one (sector momentum's market = "SPY") trades its universe and stays a template."""
    values = {**t['params'], **t.get('raw', {}).get('fixed', {})}
    held = {k: [v] if isinstance(v, str) else list(v) for k, v in values.items() if isinstance(v, (str, list, tuple))}
    pins = {k: v for k, v in values.items() if k in held and held[k] and all(isinstance(x, str) and TICKER.match(x)
                                                                             for x in held[k])}
    return pins if pins and set(t['universe']) <= {x for k in pins for x in held[k]} else {}


def gated() -> set[str]:
    """Committed experiments whose saved verdict is PASS or INCUBATE: a new idea's name never extends theirs, or it
    reads as a variant of a traded sleeve (etf-sma-trend-replication, #2310)."""
    out = set()
    for path in registry.EXPERIMENTS.glob('*.toml'):
        try:
            verdict = json.loads((registry.RESULTS / f'{path.stem}.json').read_text()).get('verdict')
        except (OSError, ValueError, AttributeError):
            continue
        if verdict in GATED:
            out.add(path.stem)
    return out


def eligible(catalog: dict, t: dict) -> list[str]:
    """The symbols a replication of template ``t`` may use: its asset class's and its kinds' (ETFs for an ETF
    template, never a single stock), never the template's own."""
    ids = identities(catalog)
    allowed = kinds(t, ids)
    return sorted(s for s in symbols(catalog, t['crypto']) - set(t['universe']) if ids.get(s, 'other') in allowed)


def min_universe(t: dict) -> int:
    """The fewest symbols a replication of template ``t`` needs: one more than its selection parameter (``SELECTION``,
    its fixed value or default), else 2. Two-symbol universes under top 3 were 4 of the loop's refusals (#2672) and
    2 of its 5 on 2026-11-24 (#3514); the schema now asks for enough symbols to rank."""
    values = {**t['params'], **t.get('raw', {}).get('fixed', {})}
    top = [values[k] for k in SELECTION if k in values and _numeric(values[k])]
    return max([2] + [int(v) + 1 for v in top])


def usable(catalog: dict) -> dict[str, dict]:
    """The templates an idea can start from: at least 2 eligible symbols and no symbol parameter it trades whatever
    the universe (``pinned``). The others are refused by ``problems`` anyway; leaving them out of the prompt and the
    schema keeps the prompt inside ``NUM_CTX`` with room for ``MAX_IDEAS`` answers (#2593)."""
    return {name: t for name, t in catalog.items() if len(eligible(catalog, t)) >= min_universe(t) and not pinned(t)}


def prompt(catalog: dict, memory: list[dict], n: int) -> str:
    ids = identities(catalog)
    lines = ['TEMPLATES (name | strategy(parameter=default) | FORBIDDEN: its own symbols, "as X" when the same as '
             "template X's | trades | result):"]
    seen: dict[tuple, str] = {}
    for name, t in usable(catalog).items():
        params = ', '.join(f'{k}={v}' for k, v in _tunable(t).items())
        trades = ' and '.join(sorted(KIND_LABEL[k] for k in kinds(t, ids)))
        own = tuple(t['universe'])
        forbidden = f'as {seen[own]}' if len(own) > 3 and own in seen else ' '.join(own)
        seen.setdefault(own, name)
        lines.append(f"- {name} | {t['strategy']}({params}) | {forbidden} | {trades} | {t['result']}")
    every = {s for t in catalog.values() for s in t['universe']}
    for kind, label in KIND_LABEL.items():
        listed = sorted(s for s in every if ids.get(s, 'other') == kind)
        if listed:
            lines.append(f'ELIGIBLE SYMBOLS of a template that trades {label}, minus its FORBIDDEN ones: '
                         + ' '.join(listed))
    papers = cited_markets(catalog)
    lines.append('PAPERS (the only citations the checks accept, each only for an idea trading a market it is listed '
                 'under; cite one by these surnames and year):')
    lines.extend(f'- for {label}: ' + '; '.join(f'{a} {y}' for (a, y), kinds in papers.items() if kind in kinds)
                 for kind, label in KIND_LABEL.items()
                 if kind != 'other' and any(kind in kinds for kinds in papers.values()))  # 'other': no template
    lines.append('CLOSED FAMILIES (lab/experiments/QUEUE.md; never propose one): ' + '; '.join(CLOSED_FAMILIES)
                 + '. Refused words: ' + ', '.join(CLOSED_WORDS))
    shown = memory[-SHOWN:]
    lines.append(f'YOUR RECORD ({len(memory)} proposals so far; the last {len(shown)}):')
    lines.extend(f'- {_record(r)}' for r in shown) if shown else lines.append('- none yet')
    lines.append(f'Propose {n} new experiments as JSON.')
    return '\n'.join(lines)


def schema(catalog: dict, n: int) -> dict:
    """The answer's JSON schema (Ollama structured outputs), holding every guard its grammar can: one branch per
    template, whose name matches ``NAME``, whose citation has a year ``YEAR`` accepts, whose universe holds 2-12 of
    only its eligible symbols, whose ``fixed`` only its strategy's numeric names (never negative unless the default
    is) and whose ``grid`` at most ``MAX_GRID`` of them with two values each (at most ``MAX_CONFIGS``
    configurations). Ollama's grammar ignores ``uniqueItems`` (``SAMPLING``'s repeat penalty works against repeats
    instead), a number's ``minimum`` and any comparison of ``fixed`` with ``grid``: ``shape`` repairs what it can
    and ``problems`` still checks every rule."""
    def number(v) -> dict:
        out = {'type': 'integer' if isinstance(v, int) else 'number'}
        low = _floor(v)
        return out if low is None else {**out, 'minimum': low}

    def branch(name: str, t: dict) -> dict:
        tunable = _tunable(t)
        grid = {'anyOf': [{'type': 'object', 'additionalProperties': False, 'required': ['parameter', 'values'],
                           'properties': {'parameter': {'const': k},
                                          'values': {'type': 'array', 'minItems': 2, 'maxItems': 2,
                                                     'items': number(v)}}}
                          for k, v in tunable.items()]}
        return {'type': 'object', 'additionalProperties': False,
                'required': ['name', 'template', 'hypothesis', 'citation', 'universe', 'fixed', 'grid', 'why'],
                'properties': {
                    'name': {'type': 'string', 'pattern': NAME.pattern}, 'template': {'const': name},
                    'hypothesis': {'type': 'string', 'minLength': 80},
                    'citation': {'type': 'object', 'additionalProperties': False, 'required': ['authors', 'year'],
                                 'properties': {'authors': {'type': 'string', 'minLength': 3, 'maxLength': 80},
                                                'year': {'type': 'integer', 'minimum': 1950, 'maximum': 2029}}},
                    'universe': {'type': 'array', 'minItems': min_universe(t), 'maxItems': 12, 'uniqueItems': True,
                                 'items': {'enum': eligible(catalog, t)}},
                    'fixed': {'type': 'object', 'additionalProperties': False,
                              'properties': {k: number(v) for k, v in tunable.items()}},
                    'grid': {'type': 'array', 'maxItems': MAX_GRID, 'items': grid} if tunable
                    else {'type': 'array', 'maxItems': 0},
                    'why': {'type': 'string'}}}
    branches = [branch(name, t) for name, t in usable(catalog).items()]
    return {'type': 'object', 'required': ['ideas'], 'additionalProperties': False,
            'properties': {'ideas': {'type': 'array', 'minItems': 1, 'maxItems': n, 'items': {'anyOf': branches}}}}


def shape(idea: dict, taken: set[str] = frozenset()) -> dict:
    """The schema's ``grid`` list made the experiment's ``grid`` table (an older ``parameters`` answer split into
    ``fixed`` and ``grid``), and repairs that keep the idea's template, markets, tested values and hypothesis: a
    taken name gets the first free ``-2``.. suffix, a repeated symbol is dropped, a grid of one distinct value is
    fixed, a fixed value of a gridded parameter gives way to its grid. Each repair is listed in ``repaired``;
    everything else (a parameter gridded twice included) is left for ``problems`` to judge."""
    out, repaired = dict(idea), []
    name = out.get('name')
    if isinstance(name, str) and NAME.match(name) and name in taken:
        free = next(f'{name}-{i}' for i in range(2, len(taken) + 3) if f'{name}-{i}' not in taken)
        if NAME.match(free):
            out['name'] = free
            repaired.append(f'name {name} taken: {free}')
    grid = out.get('grid')
    if isinstance(grid, list):
        entries = [g for g in grid if isinstance(g, dict)]
        names = [g.get('parameter') for g in entries]
        if len(entries) == len(grid) and all(isinstance(n, str) for n in names) and len(set(names)) == len(names):
            out['grid'] = {g['parameter']: g.get('values') for g in entries}
        else:  # a malformed or repeated entry: left for problems, never merged
            out['grid'] = {'(malformed grid)': grid}
        out['fixed'] = dict(out['fixed']) if isinstance(out.get('fixed'), dict) else out.get('fixed') or {}
        for k, v in list(out['grid'].items()):
            if isinstance(v, list) and len(v) == 2 and all(_numeric(x) for x in v) and v[0] == v[1]:
                del out['grid'][k]
                out['fixed'][k] = v[0]
                repaired.append(f'grid {k} had one distinct value: fixed')
            elif isinstance(out['fixed'], dict) and k in out['fixed']:
                del out['fixed'][k]
                repaired.append(f'{k} both fixed and in the grid: the grid kept')
    params = out.pop('parameters', None)
    if isinstance(params, dict):
        out['fixed'], out['grid'] = {}, {}
        for k, v in params.items():
            if isinstance(v, list) and v and all(_numeric(x) for x in v) and len(set(v)) == 1:
                out['fixed'][k] = v[0]
                repaired.append(f'grid {k} had one distinct value: fixed')
            else:
                out['grid' if isinstance(v, list) else 'fixed'][k] = v
    citation, hypothesis = out.pop('citation', None), out.get('hypothesis')
    if (isinstance(citation, dict) and isinstance(hypothesis, str) and not YEAR.search(hypothesis)
            and isinstance(citation.get('authors'), str) and citation['authors'].strip()
            and not PLACEHOLDER.search(f"({citation['authors']})")
            and isinstance(citation.get('year'), int) and YEAR.fullmatch(str(citation['year']))):
        out['hypothesis'] = f"{hypothesis.rstrip().rstrip('.')} ({citation['authors'].strip()}, {citation['year']})."
        repaired.append('the citation appended to the hypothesis')
    universe = out.get('universe')
    if (isinstance(universe, list) and all(isinstance(s, str) for s in universe)
            and len(set(universe)) < len(universe)):
        out['universe'] = list(dict.fromkeys(universe))
        repaired.append('a repeated symbol dropped')
    if repaired:
        out['repaired'] = repaired
    return out


def _post(path: str, payload: dict, timeout: int = 900) -> dict:
    body = json.dumps(payload).encode()
    try:
        req = urllib.request.Request(OLLAMA + path, body, {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError:
        if not WINDOWS_CURL.exists():
            raise
    out = subprocess.run([str(WINDOWS_CURL), '-sS', '-m', str(timeout), OLLAMA + path, '-d', '@-'],
                         input=body, capture_output=True, timeout=timeout + 30, check=True)
    return json.loads(out.stdout)


def ollama_chat(system: str, user: str, fmt: dict) -> str:
    doc = _post('/api/chat', {'model': MODEL, 'stream': False, 'think': False, 'format': fmt,
                              'options': SAMPLING,
                              'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]})
    return doc['message']['content']


def ollama_embed(texts: list[str]) -> list[list[float]]:
    return _post('/api/embed', {'model': EMBED_MODEL, 'input': texts})['embeddings']


def _cosine(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def configs(idea: dict) -> int:
    return math.prod(len(v) for v in idea['grid'].values()) if idea['grid'] else 1


def problems(idea: dict, catalog: dict, taken: set[str]) -> list[str]:
    """Every rule the idea breaks; empty when it may be pre-registered. Similarity is checked separately."""
    out = []
    name, template = idea.get('name', ''), idea.get('template', '')
    if not isinstance(name, str) or not NAME.match(name):
        out.append('name must be 4-48 lowercase letters, digits and hyphens')
    elif name in taken:
        out.append(f'{name} already exists')
    else:
        under = sorted(g for g in gated() if name.startswith(f'{g}-'))
        if under:
            out.append(f'{name} extends the name of {under[-1]} ({"/".join(GATED)}): name a replication after its '
                       'own market, never a gated sleeve')
    t = catalog.get(template)
    if t is None:
        return out + [f'template {template!r} is not one of the templates']
    pins = pinned(t)
    if pins:
        out.append(f"{template}'s strategy {t['strategy']} trades its own "
                   f"{', '.join(f'{k}={v}' for k, v in sorted(pins.items()))} whatever the universe: a replication "
                   'there re-runs the template')
    fixed, grid = idea.get('fixed') or {}, idea.get('grid') or {}
    if not isinstance(fixed, dict) or not isinstance(grid, dict):
        return out + ['fixed and grid must be tables']
    unknown = sorted((set(fixed) | set(grid)) - set(t['params']))
    if unknown:
        out.append(f"{template}'s strategy {t['strategy']} has no parameter {', '.join(unknown)}")
    if set(fixed) & set(grid):
        out.append('a parameter is both fixed and in the grid')
    low = sorted(k for k, vs in [*((k, [v]) for k, v in fixed.items()), *grid.items()]
                 if k in t['params'] and _floor(t['params'][k]) is not None and isinstance(vs, list)
                 and any(_numeric(v) and v < _floor(t['params'][k]) for v in vs))
    if low:
        out.append(f"{', '.join(low)} negative, its default is not")
    if not all(_numeric(v) for v in fixed.values()) or not all(
            isinstance(vs, list) and vs and all(_numeric(v) for v in vs) for vs in grid.values()):
        out.append('parameter values must be finite numbers, grid values non-empty lists of them')
    elif configs({'grid': grid}) > MAX_CONFIGS:
        out.append(f'{configs({"grid": grid})} configurations; at most {MAX_CONFIGS}')
    universe = idea.get('universe') or []
    if not isinstance(universe, list) or not 2 <= len(universe) <= 12 or len(set(universe)) != len(universe):
        out.append('universe must be 2-12 distinct symbols')
    else:
        out.extend(symbol_problems(idea, t, catalog))
        shared = len(set(universe) & set(t['universe']))
        if shared > len(universe) // 2:
            out.append(f"{shared} of {len(universe)} symbols are the template's: a variant, not a new market")
    hypothesis = idea.get('hypothesis') or ''
    if not isinstance(hypothesis, str) or len(hypothesis) < 80:
        out.append('the hypothesis must be one full sentence (80+ characters)')
    elif not YEAR.search(hypothesis):
        out.append('the hypothesis cites no paper (author and year)')
    elif PLACEHOLDER.search(hypothesis):
        out.append('the hypothesis cites a placeholder ("Author", "Year"), not a paper')
    elif not CITE.search(hypothesis):
        out.append('the hypothesis cites no paper by its authors and year')
    else:
        missing = unresolved(hypothesis, bibliography())
        if missing:
            out.append(f"citation {'; '.join(missing)} does not resolve: no committed experiment cites that paper "
                       '(cite one of PAPERS)')
        elif isinstance(universe, list) and universe and all(isinstance(s, str) for s in universe):
            traded = market(universe, identities(catalog))
            wrong = off_market(hypothesis, cited_markets(catalog), traded)
            if wrong:
                out.append(f"citation-off-market: {'; '.join(wrong)}, not "
                           f"{' and '.join(sorted(KIND_LABEL[k] for k in traded))} (cite a paper of PAPERS for this "
                           'market)')
    text = f"{name} {hypothesis}".lower()
    closed = [w for w in CLOSED_WORDS if w in text]
    if closed:
        out.append(f'closed family ({closed[0]})')
    return out


def dumps(raw: dict) -> str:
    """A toml for the flat-scalar, list and one-level-table documents experiments use (TypeError otherwise)."""
    def value(v) -> str:
        if isinstance(v, bool):
            return 'true' if v else 'false'
        if isinstance(v, (int, float)):
            if isinstance(v, float) and not math.isfinite(v):
                return ('inf' if v > 0 else '-inf') if not math.isnan(v) else 'nan'
            return repr(v)
        if isinstance(v, str):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v):
            return '[' + ', '.join(value(x) for x in v) + ']'
        raise TypeError(f'cannot write {type(v).__name__}')
    head = [f'{k} = {value(v)}' for k, v in raw.items() if not isinstance(v, dict)]
    tables = []
    for k, v in raw.items():
        if isinstance(v, dict):
            if any(isinstance(x, dict) for x in v.values()):
                raise TypeError(f'nested table [{k}]')
            tables.append(f'\n[{k}]\n' + ''.join(f'{json.dumps(kk) if not re.match(r"^[A-Za-z0-9_-]+$", kk) else kk} '
                                                  f'= {value(x)}\n' for kk, x in v.items()))
    return '\n'.join(head) + '\n' + ''.join(tables)


def family(template: str, raw: dict) -> list[str]:
    """The ``trial_family`` of an idea from ``template`` (its toml ``raw``): the template's family and the template."""
    return list(dict.fromkeys(list(raw.get('trial_family', [])) + [template]))


def loop_family(name: str) -> list[str] | None:
    """The family this loop gives the committed toml ``name``, when its notes say the loop wrote it; else None. The
    golden test (tests/research/test_registry_tightening.py) holds a loop toml to exactly this, as it holds a hand-made one to
    its DECLARED_FAMILIES entry (#2310)."""
    try:
        notes = tomllib.loads((registry.EXPERIMENTS / f'{name}.toml').read_text()).get('notes', '')
        found = LOOP_NOTE.match(notes) if isinstance(notes, str) else None
        if not found:
            return None
        template = found.group(1)
        return family(template, tomllib.loads((registry.EXPERIMENTS / f'{template}.toml').read_text()))
    except (OSError, tomllib.TOMLDecodeError):
        return None


def register_exclusion(name: str, model: str, today: str) -> bool:
    """Append the explore roster's ``[[excluded]]`` entry for the loop's new toml ``name``, with the reasons the
    mechanical admission rule gives it (``no-holdout`` for a spec that never had its look), so every committed spec
    stays accounted for (#2310). Nothing is written when the roster is missing, already names it, or admission would
    admit it (a person decides that). The explore trader validates the roster before any order: a wrong entry stops
    it, it never adds a member."""
    from lab.explore import roster as explore
    path = roster_path()
    if not path.exists():
        return False
    roster = tomllib.loads(path.read_text())
    if any(e.get('experiment') == name for e in roster.get('excluded') or []):
        return False
    reasons = (explore.admission(registry.EXPERIMENTS, registry.RESULTS).get(name) or {}).get('reasons')
    if not reasons:
        return False
    why = (f'Proposed by the local idea loop ({model}, ADR 0036), pre-registered {today} after this roster and '
           'registered by lab/local_ideas.py (#2310). Its one holdout look, if it meets its development bar, belongs '
           'to the weekly research loop after the research-review; never an explore member of this cohort.')
    entry = (f'\n[[excluded]]\nexperiment = {json.dumps(name)}\nreasons = {json.dumps(sorted(reasons))}\n'
             f'why = {json.dumps(why)}\n')
    path.write_bytes((path.read_text().rstrip('\n') + '\n' + entry).encode())
    return True


FORWARD_MARGIN = 15  # sessions past min_holdout_days, for holidays the NYSE calendar does not list yet and data gaps


def forward_end(start: date, sessions: int) -> date:
    """The first day by which ``sessions`` NYSE sessions after ``start`` (inclusive) have passed, plus FORWARD_MARGIN;
    weekdays less ``lab.calendars.nyse`` closures, so a crypto panel (every day a row) has more."""
    from lab.calendars import nyse
    day, n = start, 0
    while True:
        if day.weekday() < 5 and day.isoformat() not in nyse.HOLIDAYS:
            n += 1
            if n >= sessions + FORWARD_MARGIN:
                return day
        day += timedelta(days=1)


def holdout_for(raw: dict, name: str, today: str) -> list[str]:
    """The holdout of a loop idea registered ``today`` from the template toml ``raw``: the template's own when the
    spent-window rule (ADR 0040) lets a new toml use it, else a forward one, from ``today`` to a pinned end long
    enough for its ``min_holdout_days``. The rule decides, with every look recorded so far (``spent_windows.check``)."""
    from lab.research import spent_windows
    held = list(raw['holdout'])
    rule = registry.SPENT_WINDOW_RULE_FROM
    if not rule:
        return held
    draft = SimpleNamespace(name=name, kind=raw.get('kind', 'backtest'), registered=today,
                            holdout=(held[0], held[1] if len(held) > 1 else None))
    if not spent_windows.check(draft, today=date.fromisoformat(today), rule_from=rule):
        return held
    start = max(date.fromisoformat(today), date.fromisoformat(rule))
    days = (raw.get('promotion') or {}).get('min_holdout_days', registry.DEFAULT_PROMOTION['min_holdout_days'])
    return [start.isoformat(), forward_end(start, int(days)).isoformat()]


def spec(idea: dict, t: dict, model: str, today: str) -> dict:
    """The new experiment's toml document: the template's windows, costs and benchmark, the idea's universe and
    parameters, never live, deflated with the template's family; registered ``today``, with a forward holdout when the
    template's is on a spent window (``holdout_for``)."""
    raw = {k: v for k, v in t['raw'].items() if k not in DROPPED_KEYS}
    raw['registered'] = today
    if raw.get('holdout'):
        raw['holdout'] = holdout_for(t['raw'], idea['name'], today)
    raw['hypothesis'] = idea['hypothesis']
    raw['universe'] = list(idea['universe'])
    raw['live'] = False
    raw['trial_family'] = family(idea['template'], t['raw'])
    raw['notes'] = (f"Proposed by the local model {model} on {today} from the template {idea['template']} "
                    f"(lab/local_ideas.py, ADR 0036); its citation is a paper a committed experiment cites, but "
                    f"that it documents this effect is unverified until the research-review checks it. "
                    f"Why: {idea.get('why', '')}".strip())
    raw['fixed'] = {**{k: v for k, v in t['raw'].get('fixed', {}).items() if k not in idea['grid']}, **idea['fixed']}
    raw['grid'] = {k: list(v) for k, v in idea['grid'].items()}
    if 'proxies' in raw:
        raw['proxies'] = {s: p for s, p in raw['proxies'].items() if s in raw['universe']}
    return raw


def add_queue_row(name: str, hypothesis: str, template: str, venue: str, note: str) -> None:
    """Append an open row to QUEUE.md's table, numbered after its last row."""
    path = queue_path()
    lines = path.read_text().split('\n')
    rows = [i for i, line in enumerate(lines) if re.match(r'^\| \d+ \|', line)]
    if not rows:
        return
    number = int(lines[rows[-1]].split('|')[1]) + 1
    cell = lambda s: s.replace('|', '/').replace('\n', ' ')  # noqa: E731
    lines.insert(rows[-1] + 1, f'| {number} | {name} | {cell(hypothesis)} | {venue} | {cell(note)} | open |')
    path.write_bytes('\n'.join(lines).encode())


def run(n: int = MAX_IDEAS, *, chat: Callable[[str, str, dict], str] = ollama_chat,
        embed: Callable[[list[str]], list[list[float]]] | None = ollama_embed,
        develop: Callable[..., dict] = registry.develop, dry_run: bool = False, model: str = MODEL,
        now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone().date().isoformat()  # the local date git gives the commit (spent_windows.first_commit)
    catalog, memory, registered = templates(), read_memory(), registered_specs()
    taken = {p.stem for p in registry.EXPERIMENTS.glob('*.toml')} | {r.get('name') for r in memory}
    answer = chat(SYSTEM, prompt(catalog, memory, n), schema(catalog, n))
    if not dry_run and isinstance(answer, str):
        keep_raw({'at': now.isoformat(timespec='seconds'), 'model': model, 'raw': answer})
    try:
        ideas = json.loads(answer).get('ideas', [])
    except (TypeError, ValueError, AttributeError, KeyError) as e:
        print(f'the model answered no valid JSON: {e}', file=sys.stderr)
        return []
    ideas = [i for i in ideas if isinstance(i, dict)][:n]
    known: list[list[float]] = []
    if embed and ideas:
        corpus = [t['raw'].get('hypothesis', '') for t in catalog.values()] + [r.get('hypothesis', '') for r in memory]
        corpus = [h for h in corpus if h]
        try:
            known = embed(corpus) if corpus else []
        except Exception as e:  # fail closed: no similarity check, no new experiment
            print(f'embeddings unavailable ({e}); refusing every idea', file=sys.stderr)
            embed, known = None, None
    rf = None
    rows = []
    for idea in ideas:
        idea = shape(idea, taken)
        row ={'at': now.isoformat(timespec='seconds'), 'model': model, 'name': idea.get('name'),
               'template': idea.get('template'), 'hypothesis': idea.get('hypothesis'),
               'universe': idea.get('universe'), 'fixed': idea.get('fixed'), 'grid': idea.get('grid')}
        if idea.get('repaired'):
            row['repaired'] = idea['repaired']
        why = problems(idea, catalog, taken)
        if not why and known is None:
            why = ['embeddings unavailable: similarity not checked']
        if not why and known:
            vec = embed([idea['hypothesis']])[0]
            close = max(_cosine(vec, k) for k in known)
            row['similarity'] = round(close, 3)
            if close >= SIMILAR:
                why = [f'hypothesis {close:.2f} cosine to a committed or earlier one (limit {SIMILAR})']
        if why:
            rows.append({**row, 'status': 'refused', 'reason': '; '.join(why)})
            continue
        t = catalog[idea['template']]
        doc = spec(idea, t, model, today)
        blocked = duplicate_problems(doc, registered) or grid_problems(doc) or history_problems(doc, closes=closes)
        if blocked:
            rows.append({**row, 'status': 'refused', 'reason': '; '.join(blocked)})
            continue
        registered.setdefault(spec_key(doc), idea['name'])  # a second idea of this run with this spec is a duplicate
        if dry_run:
            rows.append({**row, 'status': 'valid (dry run)'})
            continue
        taken.add(idea['name'])
        path = registry.EXPERIMENTS / f"{idea['name']}.toml"
        path.write_bytes((f"# Pre-registered {today} by the local idea loop (lab/local_ideas.py, ADR 0036).\n"
                          + dumps(doc)).encode())
        exp = registry.Experiment.load(idea['name'])
        if getattr(exp, 'refused', None):
            path.unlink()  # refused at load: nothing ran, no trial exists
            rows.append({**row, 'status': 'refused', 'reason': '; '.join(exp.refused)})
            continue
        if rf is None:
            try:
                rf = registry._tbill()
            except Exception:
                rf = False
        try:
            s = develop(idea['name'], rf=rf if rf is not False else None)
        except (Exception, SystemExit) as e:  # the toml stays: develop may have written trials
            rows.append({**row, 'status': 'error', 'reason': f'{type(e).__name__}: {e}'[:300]})
            register_exclusion(idea['name'], model, today)
            continue
        register_exclusion(idea['name'], model, today)
        bar = exp.promotion['min_dsr']
        dsr = s.get('dev_dsr')
        met = _numeric(dsr) and dsr >= bar
        rows.append({**row, 'status': 'dev', 'trials': s.get('trials'), 'selected': s.get('selected'),
                     'dev_dsr': round(dsr, 4) if _numeric(dsr) else None,
                     'dev_sharpe': round(s.get('dev_stats', {}).get('sharpe', float('nan')), 3), 'bar': bar,
                     'bar_met': bool(met)})
        if met:
            venue = 'Alpaca paper (crypto: demo venues)' if t['crypto'] else 'Alpaca paper'
            add_queue_row(idea['name'], idea['hypothesis'], idea['template'], venue,
                          f"local model {today}: dev DSR {dsr:.2f} >= {bar} (from {idea['template']}); needs the "
                          'research-review, then its one holdout')
    if not dry_run and rows:
        with memory_path().open('ab') as f:
            f.write(''.join(json.dumps(r, sort_keys=True) + '\n' for r in rows).encode())
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.research.local_ideas', description=__doc__.split('\n')[0])
    ap.add_argument('--ideas', type=int, default=MAX_IDEAS, choices=range(1, MAX_IDEAS + 1))
    ap.add_argument('--dry-run', action='store_true', help='propose and check only; write nothing')
    args = ap.parse_args(argv)
    rows = run(args.ideas, dry_run=args.dry_run)
    for r in rows:
        detail = f"dsr={r['dev_dsr']} bar_met={r['bar_met']}" if r['status'] == 'dev' else r.get('reason') or ''
        print(f"{r.get('name')!s:34} {r['status']:16} {detail}")
    print(f'{len(rows)} proposals, {sum(r["status"] == "dev" for r in rows)} developed, '
          f'{sum(bool(r.get("bar_met")) for r in rows)} met the bar')
    return 0


if __name__ == '__main__':
    sys.exit(main())
