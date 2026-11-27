"""Cross-market implied-probability divergence: a prediction market's price against the same event implied by rates.

    implied_divergence.fomc_from_futures(...)  # FedWatch-style move probability from a 30-day fed funds future
    implied_divergence.scan(rows)              # every event priced both ways, ranked by the edge left after fees

Research tooling for ADR 0026 (prediction markets first, Polymarket data-only). An FOMC market on Kalshi
(``KXFEDDECISION``) or Polymarket and the fed funds futures strip price the same decision; when they disagree by more
than the fees to trade the prediction market, one of them is wrong, and the futures market is the deeper one. Pure:
the rows are passed in (a study reads them from its own receipted sources), and nothing is fetched or traded here.

FOMC probability from a 30-day fed funds future (CME FedWatch's method): the contract settles on the month's average
effective rate, ``100 - price``. With ``d1`` days of the month before the decision at ``r_pre`` and ``d2`` days after,
the implied post-meeting rate is ``(avg x (d1 + d2) - r_pre x d1) / d2``, and the probability of a move of ``step``
(25 bp) is ``(r_post - r_pre) / step``, clipped to [0, 1] in the move's direction. A meeting in the month's last week
leaves few ``d2`` days and an unstable estimate; FedWatch then uses the next month's contract, as ``next_month`` does
here (``r_post`` = that month's average when no meeting falls in it).

Divergence: ``gap = p_market - p_reference``; ``edge`` is what buying the cheap side of the prediction market at its
touch is worth after its fee (``lab.predmarkets.calibration.edge``-style, Kalshi's schedule or a Polymarket rate), taking the
reference as the true probability. ``flag`` when the edge exceeds ``min_edge`` (default 2 cents a contract).
"""
from __future__ import annotations

import calendar
import math
from datetime import date

from lab.predmarkets import kalshi

STEP = 0.25
MIN_EDGE = 0.02
MIN_POST_DAYS = 7


def _fee(price: float, venue: str, polymarket_bps: float = 0.0) -> float:
    if venue == 'kalshi':
        return kalshi.taker_fee(price, 1)
    if venue == 'polymarket':
        return 0.0 if polymarket_bps <= 0 else kalshi.ceil_fee(polymarket_bps / 1e4 * min(price, 1 - price))
    raise ValueError(f'unknown venue {venue!r}')


def implied_post_rate(avg_rate: float, r_pre: float, meeting: date) -> float | None:
    """The rate after a meeting on ``meeting`` implied by the month's average ``avg_rate`` (percent). The decision
    takes effect the day after the statement, so the meeting day itself counts at ``r_pre``."""
    days = calendar.monthrange(meeting.year, meeting.month)[1]
    d1 = meeting.day
    d2 = days - d1
    if d2 <= 0:
        return None
    return (avg_rate * days - r_pre * d1) / d2


def fomc_from_futures(price_this: float, r_pre: float, meeting: date, price_next: float | None = None,
                      step: float = STEP) -> dict:
    """Probabilities of a ``step`` hike and cut at ``meeting`` from the meeting month's future (``price_this``) or,
    with fewer than ``MIN_POST_DAYS`` days after the meeting, from the next month's (``price_next``)."""
    days_after = calendar.monthrange(meeting.year, meeting.month)[1] - meeting.day
    if days_after < MIN_POST_DAYS and price_next is not None:
        r_post, basis = 100 - price_next, 'next month future'
    else:
        r_post, basis = implied_post_rate(100 - price_this, r_pre, meeting), 'meeting month future'
    if r_post is None or not math.isfinite(r_post):
        return {'r_post': None, 'p_hike': None, 'p_cut': None, 'p_hold': None, 'basis': basis}
    move = (r_post - r_pre) / step
    p_hike, p_cut = min(max(move, 0.0), 1.0), min(max(-move, 0.0), 1.0)
    return {'r_post': round(r_post, 6), 'p_hike': round(p_hike, 6), 'p_cut': round(p_cut, 6),
            'p_hold': round(1 - p_hike - p_cut, 6), 'moves': round(move, 6), 'basis': basis}


def divergence(p_reference: float, bid: float | None, ask: float | None, venue: str = 'kalshi',
               polymarket_bps: float = 0.0, min_edge: float = MIN_EDGE) -> dict:
    """The prediction market's quote against ``p_reference`` (module doc): which side is cheap, by how much after
    the fee, and whether it clears ``min_edge``."""
    out = {'p_reference': p_reference, 'bid': bid, 'ask': ask, 'venue': venue, 'gap': None, 'side': None,
           'edge': None, 'flag': False}
    if p_reference is None or not (0 <= p_reference <= 1):
        return out | {'reason': 'no reference probability'}
    mid = (bid + ask) / 2 if bid is not None and ask is not None else None
    if mid is not None:
        out['gap'] = round(mid - p_reference, 6)
    cands = []
    if ask is not None and 0 < ask < 1:
        cands.append((p_reference - ask - _fee(ask, venue, polymarket_bps), 'yes'))
    if bid is not None and 0 < bid < 1:
        cands.append(((1 - p_reference) - (1 - bid) - _fee(1 - bid, venue, polymarket_bps), 'no'))
    if not cands:
        return out | {'reason': 'no quote'}
    edge, side = max(cands)
    return out | {'edge': round(edge, 6), 'side': side if edge > 0 else None, 'flag': edge > min_edge}


def scan(rows: list[dict], min_edge: float = MIN_EDGE) -> list[dict]:
    """Every row ``{event, venue, bid, ask, p_reference, ...}`` with its divergence, flagged first, then by edge."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = divergence(r.get('p_reference'), r.get('bid'), r.get('ask'), r.get('venue', 'kalshi'),
                       r.get('polymarket_bps', 0.0), min_edge)
        out.append({**{k: v for k, v in r.items() if k not in d}, **d})
    return sorted(out, key=lambda x: (not x['flag'], -(x['edge'] if x['edge'] is not None else -9)))


def cross_venue(kalshi_quote: tuple[float, float], polymarket_quote: tuple[float, float], polymarket_bps: float = 0.0) -> dict:
    """The same event on both prediction markets: buying YES on one and NO on the other locks in ``1 - cost`` when
    the two asks sum below 1 after both fees. ``locked`` per contract pair, ``None`` when no pairing pays."""
    (kb, ka), (pb, pa) = kalshi_quote, polymarket_quote
    legs = []
    if 0 < ka < 1 and 0 < pb < 1:  # YES on Kalshi at its ask, NO on Polymarket at 1 - its bid
        legs.append((1 - ka - (1 - pb) - _fee(ka, 'kalshi') - _fee(1 - pb, 'polymarket', polymarket_bps), 'yes kalshi / no polymarket'))
    if 0 < pa < 1 and 0 < kb < 1:
        legs.append((1 - pa - (1 - kb) - _fee(pa, 'polymarket', polymarket_bps) - _fee(1 - kb, 'kalshi'), 'yes polymarket / no kalshi'))
    if not legs:
        return {'locked': None, 'legs': None}
    best, name = max(legs)
    return {'locked': round(best, 6) if best > 0 else None, 'legs': name if best > 0 else None, 'best_raw': round(best, 6)}
