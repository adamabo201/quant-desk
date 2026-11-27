"""A discovery-grammar candidate becomes target weights (#614, #615).

Built only from registered STRATEGIES outputs and the ``lab.strategies.library`` sizing helpers (``_inverse_vol``,
``_vol_scale``, ``_every``); no new signal logic and nothing is registered as a strategy. Every step uses closes up to
day t for the target of day t (the backtester applies the execution lag):

1. each primitive's vote: the sign of its STRATEGIES target weight at rebalance = 1 (``Panel.vote``, cached, so a
   campaign computes each primitive once per panel);
2. the combiner: ``vote``, ``agree`` (k of m, no dissent) or ``rank_avg`` (mean centered cross-sectional rank);
3. ``direction``: long_only clips the conviction at 0;
4. sizing: conviction x 63-day inverse vol / the sum of the inverse vols of the assets that have one (gross <= 1);
5. ``vol_target``: ``_vol_scale(close, w, target, 63, max_gross=1.0)`` when set;
6. ``rebalance``: ``_every(w, days)``.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import STRATEGIES, _every, _inverse_vol, _vol_scale

from lab.research.discovery import grammar

VOL_WINDOW = 63
MAX_GROSS = 1.0


def primitive_vote(prices: dict, name: str) -> pd.DataFrame:
    """The primitive's vote per asset and day: sign of the registered strategy's target weight, 0 where undefined."""
    prim = grammar.PRIMITIVES[name]
    close = prices['close']
    w = STRATEGIES[prim.strategy](prices, **prim.kwargs())
    w = w.reindex(index=close.index, columns=close.columns)
    return np.sign(w).fillna(0.0)


def centered_rank(votes: pd.DataFrame) -> pd.DataFrame:
    """Each row's cross-sectional rank scaled to [-1, 1]: 2 (rank - 1) / (n - 1) - 1, average ranks for ties, n the
    assets with a value; 0 when n < 2 (and for all-tied rows, by construction)."""
    rank = votes.rank(axis=1, method='average')
    n = votes.notna().sum(axis=1)
    out = (2 * (rank - 1)).div((n - 1).where(n > 1), axis=0) - 1
    return out.fillna(0.0)


def agree(votes: list[pd.DataFrame], k: int) -> pd.DataFrame:
    """+1 where at least k votes are +1 and none is -1; -1 where at least k are -1 and none is +1; else 0."""
    pos = sum((v > 0).astype(int) for v in votes)
    neg = sum((v < 0).astype(int) for v in votes)
    out = np.where((pos >= k) & (neg == 0), 1.0, np.where((neg >= k) & (pos == 0), -1.0, 0.0))
    return pd.DataFrame(out, index=votes[0].index, columns=votes[0].columns)


def rank_avg(ranks: list[pd.DataFrame]) -> pd.DataFrame:
    return sum(ranks) / len(ranks)


def direction(conviction: pd.DataFrame, mode: str) -> pd.DataFrame:
    if mode == 'long_only':
        return conviction.clip(lower=0.0)
    if mode == 'long_short':
        return conviction
    raise grammar.GrammarError(f'unknown direction {mode!r}')


class Panel:
    """One price panel with its primitives' votes, ranks and inverse vols, each computed once."""

    def __init__(self, prices: dict):
        self.prices = prices
        self.close = prices['close']
        self.iv = _inverse_vol(self.close, VOL_WINDOW)
        self._votes: dict[str, pd.DataFrame] = {}
        self._ranks: dict[str, pd.DataFrame] = {}

    def vote(self, name: str) -> pd.DataFrame:
        if name not in self._votes:
            self._votes[name] = primitive_vote(self.prices, name)
        return self._votes[name]

    def rank(self, name: str) -> pd.DataFrame:
        if name not in self._ranks:
            self._ranks[name] = centered_rank(self.vote(name))
        return self._ranks[name]


def conviction(cand: grammar.Candidate, panel: Panel) -> pd.DataFrame:
    if cand.combiner == 'vote':
        return panel.vote(cand.prims[0])
    if cand.combiner == 'agree':
        return agree([panel.vote(p) for p in cand.prims], cand.k)
    return rank_avg([panel.rank(p) for p in cand.prims])


def target_weights(cand: grammar.Candidate | str, panel: Panel) -> pd.DataFrame:
    """The candidate's target weights on the panel's dates and symbols (gross <= 1)."""
    if isinstance(cand, str):
        cand = grammar.parse(cand)
    conv = direction(conviction(cand, panel), cand.direction)
    iv = panel.iv
    raw = (conv * iv).div(iv.sum(axis=1).replace(0.0, np.nan), axis=0).fillna(0.0)
    if cand.vol_target is not None:
        raw = _vol_scale(panel.close, raw, cand.vol_target, VOL_WINDOW, MAX_GROSS)
    return _every(raw, cand.rebalance)
