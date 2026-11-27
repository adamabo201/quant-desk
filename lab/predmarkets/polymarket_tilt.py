"""Polymarket macro directional tilt overlay.

Queries Polymarket's free public Gamma REST API for macro economic question clusters:
1. FOMC interest rate decision (hold / cut / hike distribution & expected policy shift);
2. US recession risk (recession-by-year probability);
3. Inflation / CPI expectation (median monthly forecast & trajectory);
4. Labor & jobs prints (if listed).

Synthesizes prediction market consensus into a directional tilt vector:
- ``macro_tilt``: 'expansionary' (risk-on tailwind), 'restrictive' (defensive posture), or 'neutral';
- ``macro_tilt_score``: continuous sentiment score [-1.0, +1.0];
- ``regime_label``: descriptive tag;
- Formatted summaries for desk brief and session summary.

Zero-cost, keyless public endpoints only.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone

from lab.predmarkets import polymacro
from lab.desk.sentiment import loads as enabled

GAMMA = 'https://gamma-api.polymarket.com'
EVENT_PAGE = 'https://polymarket.com/event/{}'

FED_SERIES = 'fomc'
CPI_SERIES = 'us-monthly-inflation'
RECESSION_SERIES = 'us-recession-by'
JOBS_SERIES = 'jobs-added'

TTL = 3600       # 1 hour cache
FAIL_TTL = 300   # 5 minute retry on failed request
_CACHE: dict[str, tuple[float, list[dict]]] = {}
_LOCK = threading.Lock()


def _get_json(url: str, timeout: int = 15) -> list[dict]:
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'polymarket-research-desk/macro-tilt', 'Accept': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _stamp(v) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None
    return t if t.tzinfo else None


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def market_mid(m: dict) -> float | None:
    """Best bid/ask mid or last trade price for a Polymarket outcome market."""
    if m.get('closed'):
        return None
    bid, ask = m.get('bestBid'), m.get('bestAsk')
    if bid is not None and ask is not None and float(ask) > 0:
        return round((float(bid) + float(ask)) / 2.0, 4)
    try:
        prices = json.loads(m.get('outcomePrices') or '[]')
        if prices:
            return float(prices[0])
    except (ValueError, IndexError, TypeError):
        pass
    return None


def fetch_series_events(series_slug: str, get=None) -> list[dict]:
    """Fetch open events for a series slug with in-memory caching."""
    getter = get or _get_json
    is_default = get is None

    if is_default:
        with _LOCK:
            hit = _CACHE.get(series_slug)
            if hit and (time.time() - hit[0] < TTL):
                return hit[1]

    url = f"{GAMMA}/events?series_slug={series_slug}&closed=false&limit=20"
    try:
        data = getter(url)
        events = [e for e in data if isinstance(e, dict)]
        age = 0
    except Exception:
        events = []
        age = TTL - FAIL_TTL

    if is_default:
        with _LOCK:
            _CACHE[series_slug] = (time.time() - age, events)
    return events


def parse_fed_rate_move(label: str) -> tuple[str, float]:
    """Extract side ('cut', 'hold', 'hike') and basis point delta from an FOMC market label."""
    s = (label or '').lower()
    if 'no change' in s:
        return 'hold', 0.0
    if '50+ bps decrease' in s or '50 bps decrease' in s or '>50 bps cut' in s:
        return 'cut', -50.0
    if '25 bps decrease' in s or '25 bps cut' in s:
        return 'cut', -25.0
    if 'decrease' in s or 'cut' in s:
        return 'cut', -25.0
    if '50+ bps increase' in s or '50 bps increase' in s or '>50 bps hike' in s:
        return 'hike', 50.0
    if '25 bps increase' in s or '25 bps hike' in s:
        return 'hike', 25.0
    if 'increase' in s or 'hike' in s:
        return 'hike', 25.0
    return 'unknown', 0.0


def extract_fed_expectations(events: list[dict], now: datetime) -> dict | None:
    """Extract Fed policy path probabilities from FOMC events."""
    if not events:
        return None
    # Pick nearest upcoming event
    valid = []
    for e in events:
        close = _stamp(e.get('endDate'))
        if close and close >= now:
            valid.append((close, e))
    target = min(valid, key=lambda x: x[0])[1] if valid else events[0]

    priced = []
    for m in target.get('markets') or []:
        p = market_mid(m)
        title = m.get('groupItemTitle')
        if p is not None and title:
            priced.append((title, p))

    total = sum(p for _, p in priced)
    if total <= 0:
        return None

    normalized = [(title, p / total) for title, p in priced]
    cut_p = sum(p for title, p in normalized if parse_fed_rate_move(title)[0] == 'cut')
    hold_p = sum(p for title, p in normalized if parse_fed_rate_move(title)[0] == 'hold')
    hike_p = sum(p for title, p in normalized if parse_fed_rate_move(title)[0] == 'hike')

    expected_change = sum(parse_fed_rate_move(title)[1] * p for title, p in normalized)

    # Determine fed tilt
    if cut_p >= 0.50 or (cut_p - hike_p) >= 0.25:
        tilt = 'dovish'
    elif hike_p >= 0.30 or (hike_p - cut_p) >= 0.25:
        tilt = 'hawkish'
    else:
        tilt = 'neutral'

    slug = target.get('slug') or ''
    return {
        'event_slug': slug,
        'title': target.get('title'),
        'url': EVENT_PAGE.format(slug),
        'close_at': target.get('endDate'),
        'cut_prob': round(cut_p, 3),
        'hold_prob': round(hold_p, 3),
        'hike_prob': round(hike_p, 3),
        'expected_rate_change_bp': round(expected_change, 1),
        'tilt': tilt,
    }


def extract_recession_risk(events: list[dict], now: datetime) -> dict | None:
    """Extract US recession probabilities from recession series."""
    if not events:
        return None
    candidates = []
    for e in events:
        m = next(iter(e.get('markets') or []), None)
        p = market_mid(m) if m else None
        if p is not None:
            close = _stamp(e.get('endDate'))
            candidates.append((close or now, p, e))

    if not candidates:
        return None

    # Sort nearest close first
    candidates.sort(key=lambda x: x[0])
    _, p, target = candidates[0]
    p = round(p, 3)

    if p < 0.20:
        level = 'low'
    elif p <= 0.40:
        level = 'elevated'
    else:
        level = 'high'

    slug = target.get('slug') or ''
    return {
        'question': target.get('title'),
        'prob': p,
        'risk_level': level,
        'url': EVENT_PAGE.format(slug),
        'close_at': target.get('endDate'),
    }


def extract_cpi_expectations(events: list[dict], now: datetime) -> dict | None:
    """Extract monthly inflation expectations (median MoM) from CPI series."""
    if not events:
        return None
    valid = []
    for e in events:
        close = _stamp(e.get('endDate'))
        if close and close >= now - polymacro.MATCH:
            valid.append((close, e))
    target = min(valid, key=lambda x: x[0])[1] if valid else events[0]

    priced = []
    for m in target.get('markets') or []:
        title = m.get('groupItemTitle')
        p = market_mid(m)
        if title and p is not None:
            priced.append((title, p))

    total = sum(p for _, p in priced)
    if total <= 0:
        return None

    scaled = [(label, p / total) for label, p in priced]
    central = polymacro.median(scaled)
    if central is None:
        # Fallback to top probability bucket bound
        top = max(scaled, key=lambda x: x[1])
        b = polymacro.bounds(top[0])
        central = b[1] if b and b[1] is not None else 0.25

    central = round(central, 3)
    if central <= 0.20:
        trajectory = 'cooling'
    elif central <= 0.35:
        trajectory = 'moderate'
    else:
        trajectory = 'hot'

    slug = target.get('slug') or ''
    return {
        'title': target.get('title'),
        'median_cpi_mom': central,
        'trajectory': trajectory,
        'url': EVENT_PAGE.format(slug),
        'close_at': target.get('endDate'),
    }


def compute_macro_tilt(
    fed: dict | None,
    recession: dict | None,
    cpi: dict | None,
) -> tuple[str, float, str]:
    """Compute composite directional tilt, continuous score [-1.0, 1.0], and regime label."""
    # 1. Fed contribution (weight 0.50): dovish easing = positive for equity risk; hawkish hike = negative
    fed_score = 0.0
    if fed:
        cut_p = fed.get('cut_prob', 0.0)
        hike_p = fed.get('hike_prob', 0.0)
        fed_score = (cut_p - hike_p)  # range ~ -1.0 to +1.0

    # 2. Recession contribution (weight 0.30): low recession = positive; high recession = negative
    rec_score = 0.0
    if recession:
        p = recession.get('prob', 0.15)
        # Neutral baseline around 15% probability; 50% recession = -1.0
        rec_score = max(-1.0, min(1.0, (0.15 - p) / 0.35))

    # 3. Inflation contribution (weight 0.20): cooling/moderate inflation = positive; hot = negative
    cpi_score = 0.0
    if cpi:
        traj = cpi.get('trajectory')
        if traj == 'cooling':
            cpi_score = 0.8
        elif traj == 'moderate':
            cpi_score = 0.3
        elif traj == 'hot':
            cpi_score = -0.8

    # Weights
    w_fed, w_rec, w_cpi = 0.50, 0.30, 0.20
    score = round(w_fed * fed_score + w_rec * rec_score + w_cpi * cpi_score, 2)
    score = max(-1.0, min(1.0, score))

    if score >= 0.25:
        tilt = 'expansionary'
        regime = 'Expansionary / Risk-On'
    elif score <= -0.25:
        tilt = 'restrictive'
        if cpi and cpi.get('trajectory') == 'hot' and recession and recession.get('risk_level') != 'low':
            regime = 'Stagflationary Warning'
        else:
            regime = 'Restrictive / Defensive'
    else:
        tilt = 'neutral'
        regime = 'Neutral / Baseline'

    return tilt, score, regime


def macro_tilt_overlay(now: datetime | None = None, get=None) -> dict:
    """Produce the complete Polymarket macro directional tilt overlay vector."""
    t = now or datetime.now(timezone.utc)

    fed_events = fetch_series_events(FED_SERIES, get=get)
    rec_events = fetch_series_events(RECESSION_SERIES, get=get)
    cpi_events = fetch_series_events(CPI_SERIES, get=get)

    fed = extract_fed_expectations(fed_events, t)
    recession = extract_recession_risk(rec_events, t)
    cpi = extract_cpi_expectations(cpi_events, t)

    tilt, score, regime = compute_macro_tilt(fed, recession, cpi)

    # Build concise bullet and summary line
    summary_parts = []
    if fed:
        summary_parts.append(f"Fed {int(fed['cut_prob'] * 100)}% cut")
    if recession:
        summary_parts.append(f"{int(recession['prob'] * 100)}% recession prob")
    if cpi:
        summary_parts.append(f"{cpi['median_cpi_mom']}% CPI median")

    summary_detail = ", ".join(summary_parts) if summary_parts else "macro indicators unavailable"
    summary_line = f"Polymarket Macro Tilt: {tilt.upper()} ({score:+.2f} score) | {summary_detail}"

    desk_brief_bullet = (
        f"- Polymarket Macro Tilt: {tilt.upper()} ({score:+.2f}). "
        f"Prediction markets signal {summary_detail}, aligning with {regime} bias."
    )

    return {
        'as_of': _iso(t),
        'macro_tilt': tilt,
        'macro_tilt_score': score,
        'regime_label': regime,
        'components': {
            'fed': fed,
            'recession': recession,
            'inflation': cpi,
        },
        'summary_line': summary_line,
        'desk_brief_bullet': desk_brief_bullet,
    }
