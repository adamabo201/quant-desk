"""Discovery grammar v1 (#614, #615): typed strategy expressions over the registered STRATEGIES.

Types, in the order an expression applies them:

* **Vote** (per asset and day, in {-1, 0, +1}): a *primitive*, the sign of the target weight of a registered
  ``lab.strategies.library`` STRATEGIES function at pre-declared parameters (``PRIMITIVES``).
* **Conviction** (per asset and day, in [-1, 1]): a *combiner* over votes. ``vote(P)``, one primitive;
  ``agree(k, m, [P1..Pm])``, +1 when at least k of the m votes are +1 and none is -1 (-1 symmetrically, else 0);
  ``rank_avg([P1..Pm])``, the mean of the votes' cross-sectional ranks scaled to [-1, 1].
* ``direction(long_only | long_short)``: long_only clips the conviction at 0.
* **Weights**: inverse-vol sizing, then ``vol_target(none | 0.10)`` and ``rebalance(5 | 21)``
  (``lab.research.discovery.compose``).

A candidate's canonical string fixes its meaning (``Candidate.canonical``); its id is the sha256 of that string. The
space (``space``) is every candidate, sorted by canonical string; ``draw`` takes a seeded sample of it, and
``manifest`` / ``verify_manifest`` freeze a draw so a campaign can be pre-registered and refused if anything changed.
Nothing here computes a price or a weight.
"""
from __future__ import annotations

import hashlib
import itertools
import json
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

GRAMMAR_VERSION = 'discovery-grammar-v1'


class GrammarError(ValueError):
    """An expression that is not a canonical discovery-grammar-v1 candidate."""


class ManifestError(ValueError):
    """A manifest that does not match its hash, its grammar or its seeded draw: the campaign must not run."""


@dataclass(frozen=True)
class Primitive:
    name: str                       # canonical, e.g. 'tsmom(63)'
    strategy: str                   # a lab.strategies.library STRATEGIES key
    params: tuple                   # ((key, value), ...) passed to the strategy; rebalance = 1 is added

    def kwargs(self) -> dict:
        return {**dict(self.params), 'rebalance': 1}


PRIMITIVES: dict[str, Primitive] = {p.name: p for p in (
    Primitive('tsmom(63)', 'tsmom_ls', (('lookback', 63), ('skip', 0))),
    Primitive('tsmom(126)', 'tsmom_ls', (('lookback', 126), ('skip', 0))),
    Primitive('tsmom(252)', 'tsmom_ls', (('lookback', 252), ('skip', 0))),
    Primitive('sma(100)', 'sma_trend_ls', (('window', 100), ('band', 0.0))),
    Primitive('sma(150)', 'sma_trend_ls', (('window', 150), ('band', 0.0))),
    Primitive('sma(200)', 'sma_trend_ls', (('window', 200), ('band', 0.0))),
    Primitive('mhtrend(21,63,252)', 'trend_multi_ls', (('horizons', (21, 63, 252)),)),
    Primitive('xsmom(126)', 'xs_momentum_ls', (('lookback', 126), ('skip', 21), ('quantile', 0.2),
                                               ('target_vol', None))),
    Primitive('xsmom(252)', 'xs_momentum_ls', (('lookback', 252), ('skip', 21), ('quantile', 0.2),
                                               ('target_vol', None))),
    Primitive('turning(252,21)', 'tsmom_turning_ls', (('slow', 252), ('fast', 21), ('rule', 'static'))),
)}

COMBINERS = ('vote', 'agree', 'rank_avg')
AGREE_K = {2: (2,), 3: (2, 3), 4: (3, 4)}   # strict majority to unanimity
RANK_AVG_M = (2, 3)
DIRECTIONS = ('long_only', 'long_short')
VOL_TARGETS = (None, 0.10)
REBALANCES = (5, 21)


def _vol_text(v: float | None) -> str:
    return 'none' if v is None else f'{v:.2f}'


@dataclass(frozen=True)
class Candidate:
    combiner: str
    prims: tuple[str, ...]          # sorted, distinct primitive names
    k: int | None                   # agree only
    direction: str
    vol_target: float | None
    rebalance: int

    def __post_init__(self):
        if self.combiner not in COMBINERS:
            raise GrammarError(f'unknown combiner {self.combiner!r}')
        if not isinstance(self.prims, tuple) or not self.prims or any(p not in PRIMITIVES for p in self.prims):
            raise GrammarError(f'unknown primitive in {self.prims!r}')
        if list(self.prims) != sorted(set(self.prims)):
            raise GrammarError(f'primitives must be distinct and sorted: {self.prims!r}')
        m = len(self.prims)
        if self.combiner == 'vote' and (m != 1 or self.k is not None):
            raise GrammarError('vote takes one primitive and no k')
        if self.combiner == 'agree' and (m not in AGREE_K or self.k not in AGREE_K[m]):
            raise GrammarError(f'agree({self.k}, {m}) is not in the grammar')
        if self.combiner == 'rank_avg' and (m not in RANK_AVG_M or self.k is not None):
            raise GrammarError(f'rank_avg over {m} primitives is not in the grammar')
        if self.direction not in DIRECTIONS:
            raise GrammarError(f'unknown direction {self.direction!r}')
        if self.vol_target not in VOL_TARGETS:
            raise GrammarError(f'vol_target {self.vol_target!r} is not in the grammar')
        if self.rebalance not in REBALANCES or isinstance(self.rebalance, bool):
            raise GrammarError(f'rebalance {self.rebalance!r} is not in the grammar')

    @classmethod
    def make(cls, combiner: str, prims, k: int | None = None, direction: str = 'long_only',
             vol_target: float | None = None, rebalance: int = 21) -> 'Candidate':
        """A candidate from primitives in any order (sorted here, so equal sets give one canonical form)."""
        return cls(combiner, tuple(sorted(prims)), k, direction, vol_target, rebalance)

    @property
    def m(self) -> int:
        return len(self.prims)

    def combiner_text(self) -> str:
        if self.combiner == 'vote':
            return f'vote({self.prims[0]})'
        listed = ','.join(self.prims)
        if self.combiner == 'agree':
            return f'agree({self.k},{self.m},[{listed}])'
        return f'rank_avg([{listed}])'

    @property
    def canonical(self) -> str:
        return (f'rebalance({self.rebalance},vol_target({_vol_text(self.vol_target)},'
                f'direction({self.direction},{self.combiner_text()})))')

    @property
    def id(self) -> str:
        return candidate_id(self.canonical)


def candidate_id(expr: str) -> str:
    """The sha256 of a canonical expression string (UTF-8), hex."""
    return hashlib.sha256(expr.encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- parsing

def _call(text: str, name: str) -> list[str]:
    """The top-level comma-separated arguments of ``name(...)``; GrammarError if ``text`` is not that call."""
    if not (text.startswith(name + '(') and text.endswith(')')):
        raise GrammarError(f'expected {name}(...), got {text[:60]!r}')
    return _split(text[len(name) + 1:-1])


def _split(body: str) -> list[str]:
    out, depth, start = [], 0, 0
    for i, ch in enumerate(body):
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
            if depth < 0:
                raise GrammarError(f'unbalanced brackets in {body[:60]!r}')
        elif ch == ',' and depth == 0:
            out.append(body[start:i])
            start = i + 1
    if depth:
        raise GrammarError(f'unbalanced brackets in {body[:60]!r}')
    out.append(body[start:])
    return out


def _int(text: str) -> int:
    if not text.isdigit():
        raise GrammarError(f'expected an integer, got {text!r}')
    return int(text)


def parse(expr: str) -> Candidate:
    """The candidate a canonical string names. A string that is not exactly canonical (spacing, primitive order,
    '0.1' for '0.10', unknown names) is refused, so one candidate has one string and one id."""
    if not isinstance(expr, str):
        raise GrammarError(f'expected a string, got {type(expr).__name__}')
    rebalance, inner = _call(expr, 'rebalance')
    vol, inner = _call(inner, 'vol_target')
    direction, comb = _call(inner, 'direction')
    if vol not in ('none', '0.10'):
        raise GrammarError(f'vol_target {vol!r} is not in the grammar')
    if comb.startswith('vote('):
        args = _call(comb, 'vote')
        if len(args) != 1:
            raise GrammarError('vote takes one primitive')
        combiner, prims, k = 'vote', args, None
    elif comb.startswith('agree('):
        args = _call(comb, 'agree')
        if len(args) != 3:
            raise GrammarError('agree takes k, m and a list')
        k, m, listed = _int(args[0]), _int(args[1]), args[2]
        combiner, prims = 'agree', _list(listed)
        if len(prims) != m:
            raise GrammarError(f'agree says m = {m} but lists {len(prims)} primitives')
    elif comb.startswith('rank_avg('):
        args = _call(comb, 'rank_avg')
        if len(args) != 1:
            raise GrammarError('rank_avg takes one list')
        combiner, prims, k = 'rank_avg', _list(args[0]), None
    else:
        raise GrammarError(f'unknown combiner in {comb[:60]!r}')
    cand = Candidate(combiner, tuple(prims), k, direction, None if vol == 'none' else 0.10, _int(rebalance))
    if cand.canonical != expr:
        raise GrammarError(f'not canonical: {expr!r} (canonical: {cand.canonical!r})')
    return cand


def _list(text: str) -> list[str]:
    if not (text.startswith('[') and text.endswith(']')):
        raise GrammarError(f'expected a [list], got {text[:60]!r}')
    return _split(text[1:-1])


# ---------------------------------------------------------------- the space and seeded draws

def combiners() -> list[tuple[str, tuple[str, ...], int | None]]:
    names = sorted(PRIMITIVES)
    out = [('vote', (p,), None) for p in names]
    for m, ks in AGREE_K.items():
        out += [('agree', combo, k) for combo in itertools.combinations(names, m) for k in ks]
    for m in RANK_AVG_M:
        out += [('rank_avg', combo, None) for combo in itertools.combinations(names, m)]
    return out


@lru_cache(maxsize=1)
def space() -> tuple[str, ...]:
    """Every candidate's canonical string, sorted (the order ``draw`` indexes)."""
    return tuple(sorted(Candidate(c, prims, k, d, v, r).canonical
                        for c, prims, k in combiners()
                        for d in DIRECTIONS for v in VOL_TARGETS for r in REBALANCES))


def space_sha256() -> str:
    return hashlib.sha256('\n'.join(space()).encode('utf-8')).hexdigest()


def _seed(seed) -> int:
    if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)) or seed < 0:
        raise GrammarError(f'seed must be an int >= 0, not {seed!r}')
    return int(seed)


def draw(n: int, seed: int) -> list[str]:
    """N distinct candidates, in draw order: ``numpy.random.default_rng(seed).choice(len(space), n, replace=False)``
    indexes the sorted space. The same (n, seed, grammar, numpy) gives the same list."""
    full = space()
    if isinstance(n, bool) or not isinstance(n, (int, np.integer)) or not 1 <= n <= len(full):
        raise GrammarError(f'n must be an int in 1..{len(full)}, not {n!r}')
    idx = np.random.default_rng(_seed(seed)).choice(len(full), size=int(n), replace=False)
    return [full[int(i)] for i in idx]


# ---------------------------------------------------------------- manifests

def _digest(body: dict) -> str:
    text = json.dumps({k: v for k, v in body.items() if k != 'sha256'}, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def manifest(n: int, seed: int) -> dict:
    """The frozen draw: grammar version, seed, N, the space's size and hash, every candidate's id and canonical
    expression in draw order, and ``sha256`` over all of that (canonical JSON). A campaign commits this before it
    runs; ``verify_manifest`` refuses it if any part changed."""
    body = {'grammar': GRAMMAR_VERSION, 'seed': _seed(seed), 'n': int(n), 'space_size': len(space()),
            'space_sha256': space_sha256(), 'numpy': np.__version__,
            'candidates': [{'id': candidate_id(e), 'expr': e} for e in draw(n, seed)]}
    body['sha256'] = _digest(body)
    return body


def verify_manifest(m: dict, expected_sha256: str | None = None, redraw: bool = True) -> list[Candidate]:
    """The manifest's candidates, or ManifestError when:

    - its recomputed hash differs from its ``sha256`` field, or from ``expected_sha256`` (the hash a toml pinned);
    - its grammar version, space size or space hash is not this grammar's;
    - a candidate's id is not the sha256 of its expression, an expression is not canonical, an id repeats, or the
      count is not N;
    - ``redraw`` and the seeded draw of (N, seed) is no longer exactly this list (e.g. a different numpy).
    """
    if not isinstance(m, dict):
        raise ManifestError('a manifest is a dict')
    need = {'grammar', 'seed', 'n', 'space_size', 'space_sha256', 'candidates', 'sha256'}
    if not need <= set(m):
        raise ManifestError(f'manifest lacks {sorted(need - set(m))}')
    if _digest(m) != m['sha256']:
        raise ManifestError(f"manifest hash mismatch: recorded {m['sha256']}, recomputed {_digest(m)}")
    if expected_sha256 is not None and m['sha256'] != expected_sha256:
        raise ManifestError(f"manifest hash mismatch: pinned {expected_sha256}, manifest {m['sha256']}")
    if m['grammar'] != GRAMMAR_VERSION:
        raise ManifestError(f"grammar {m['grammar']!r}, this code is {GRAMMAR_VERSION!r}")
    if m['space_size'] != len(space()) or m['space_sha256'] != space_sha256():
        raise ManifestError('the grammar space changed since the manifest was written')
    entries = m['candidates']
    if not isinstance(entries, list) or len(entries) != m['n']:
        raise ManifestError(f"manifest lists {len(entries) if isinstance(entries, list) else '?'} candidates, "
                            f"n = {m['n']}")
    out, seen = [], set()
    for e in entries:
        try:
            cand = parse(e['expr'])
        except (GrammarError, KeyError, TypeError) as error:
            raise ManifestError(f'bad candidate {e!r}: {error}') from None
        if e.get('id') != candidate_id(e['expr']):
            raise ManifestError(f"candidate id {e.get('id')!r} is not the sha256 of {e['expr']!r}")
        if e['id'] in seen:
            raise ManifestError(f"candidate {e['id']} repeats")
        seen.add(e['id'])
        out.append(cand)
    if redraw and [e['expr'] for e in entries] != draw(m['n'], m['seed']):
        raise ManifestError('the seeded draw no longer reproduces this manifest')
    return out
