"""U.S. Treasury auctions (free, official, tier 1: the Treasury's Fiscal Data API), so a rates read or a long-bond move
can name the supply behind it and how it was taken:

* ``upcoming``: the note, bond, TIPS and FRN auctions in the next ``AHEAD_DAYS`` (bills are counted, not listed), with
  the offering size once announced;
* ``recent``: each coupon auction of the last ``RECENT_DAYS`` with its high yield, bid-to-cover, the indirect (foreign
  and investor) and primary-dealer shares of the competitive award, each beside the average of that security's last
  ``PEERS`` auctions, and a word: 'strong' (more cover, fewer dealers), 'weak' (less cover, more dealers) or 'in line'.
  A dealer share well above its average means the street had to take what investors would not. The tail (high yield
  against the when-issued yield at 1 p.m.) needs the when-issued quote, which no free source serves: it is not computed.

``read()`` serves both (a failed read reads ``status: 'error'``); ``/api/auctions`` serves it and ``python -m
lab.macro.auctions`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

API = 'https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/'
PAGE = 'https://fiscaldata.treasury.gov/datasets/treasury-securities-auctions-data/'
COUPONS = ('Note', 'Bond', 'TIPS', 'FRN')
AHEAD_DAYS, RECENT_DAYS, PEERS, HISTORY_DAYS = 10, 14, 6, 800
COVER_BAND, SHARE_BAND = 0.1, 3.0  # bid-to-cover and dealer-share (points) moves that count as off the average
TIMEOUT = 30
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _url(dataset: str, filters: str, sort: str, size: int) -> str:
    return API + dataset + '?' + urllib.parse.urlencode({'filter': filters, 'sort': sort, 'page[size]': size}, safe=':,()')


def _get(url: str) -> list[dict]:
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode()).get('data') or []


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _amount(x) -> str | None:
    v = _num(x)
    return f'${v / 1e9:.0f}bn' if v else None


def upcoming(rows: list[dict], today: date) -> dict:
    """The coupon auctions in the next ``AHEAD_DAYS`` and a count of the bills."""
    end, coupons, bills = today + timedelta(days=AHEAD_DAYS), [], 0
    for r in rows or []:
        try:
            d = date.fromisoformat(r.get('auction_date') or '')
        except ValueError:
            continue
        if not today <= d <= end:
            continue
        if r.get('security_type') in COUPONS:
            coupons.append({'date': d.isoformat(), 'security': f"{r.get('security_term')} {r['security_type']}"
                            + (' (reopening)' if r.get('reopening') == 'Yes' else ''),
                            'size': _amount(r.get('offering_amt')), 'reopening': r.get('reopening') == 'Yes'})
        else:
            bills += 1
    return {'coupons': sorted(coupons, key=lambda c: c['date']), 'bills': bills}


def _shares(r: dict) -> tuple[float | None, float | None, float | None]:
    comp = _num(r.get('comp_accepted'))
    share = lambda k: round(100 * _num(r.get(k)) / comp, 1) if comp and _num(r.get(k)) is not None else None
    return _num(r.get('bid_to_cover_ratio')), share('indirect_bidder_accepted'), share('primary_dealer_accepted')


def _kind(r: dict) -> tuple[str, ...]:
    """A security's family: its original term and type, TIPS and FRNs apart from nominal notes of the same term."""
    flag = 'TIPS' if r.get('inflation_index_security') == 'Yes' else 'FRN' if r.get('floating_rate') == 'Yes' else None
    return (r.get('original_security_term') or r.get('security_term') or '?', r.get('security_type') or '?', *([flag] if flag else []))


def results(rows: list[dict], today: date) -> list[dict]:
    """Each coupon auction of the last ``RECENT_DAYS`` against its security's previous ``PEERS`` auctions."""
    rows = sorted((r for r in rows or [] if r.get('security_type') in COUPONS and _num(r.get('bid_to_cover_ratio')) is not None),
                  key=lambda r: r.get('auction_date') or '')
    out = []
    for i, r in enumerate(rows):
        try:
            d = date.fromisoformat(r['auction_date'])
        except (KeyError, ValueError):
            continue
        if d < today - timedelta(days=RECENT_DAYS):
            continue
        kind = _kind(r)
        peers = [p for p in rows[:i] if _kind(p) == kind][-PEERS:]
        cover, indirect, dealers = _shares(r)
        avg = lambda j: (round(sum(v) / len(v), 2) if (v := [x for x in (_shares(p)[j] for p in peers) if x is not None]) else None)
        a_cover, a_indirect, a_dealers = avg(0), avg(1), avg(2)
        word = 'in line'
        if cover is not None and a_cover is not None and dealers is not None and a_dealers is not None:
            if cover <= a_cover - COVER_BAND and dealers >= a_dealers + SHARE_BAND:
                word = 'weak'
            elif cover >= a_cover + COVER_BAND and dealers <= a_dealers - SHARE_BAND:
                word = 'strong'
        out.append({'date': d.isoformat(), 'security': ' '.join(kind) + (' (reopening)' if r.get('reopening') == 'Yes' else ''),
                    'size': _amount(r.get('offering_amt')), 'high_yield': _num(r.get('high_yield')),
                    'bid_to_cover': cover, 'indirect_pct': indirect, 'dealer_pct': dealers,
                    'peers': len(peers), 'avg_bid_to_cover': a_cover, 'avg_indirect_pct': a_indirect, 'avg_dealer_pct': a_dealers,
                    'verdict': word if peers else 'no history', 'cusip': r.get('cusip')})
    return sorted(out, key=lambda x: x['date'], reverse=True)


def text(row: dict) -> str:
    """One recent auction in words."""
    hy = f"{row['high_yield']:.3f}%" if row.get('high_yield') is not None else 'n/a'
    cover = f"{row['bid_to_cover']:.2f}" if row.get('bid_to_cover') is not None else 'n/a'
    return (f"{row['date']} {row['security']}: high yield {hy}, bid-to-cover {cover} "
            f"(last {row['peers']} avg {row['avg_bid_to_cover']}), dealers {row['dealer_pct']}% (avg {row['avg_dealer_pct']}%); "
            f"{row['verdict']}")


def read(fetch=None, now: datetime | None = None) -> dict:
    """GET /api/auctions: the coupon auctions ahead and the recent results against their history (cached unless
    ``fetch`` is given)."""
    cached, fetch = fetch is None, fetch or (lambda url: _get(url))
    now = now or datetime.now(timezone.utc)
    today = now.date()

    def load():
        out = {'at': now.isoformat(timespec='seconds'), 'source': 'U.S. Treasury, Fiscal Data (auctions)', 'tier': 1,
               'url': PAGE, 'note': 'Tails are not computed: the when-issued yield is not served by a free source.'}
        try:
            out['upcoming'] = upcoming(fetch(_url('upcoming_auctions', f'auction_date:gte:{today}', 'auction_date', 100)),
                                       today)
            since = today - timedelta(days=HISTORY_DAYS)
            out['recent'] = results(fetch(_url('auctions_query', f'auction_date:gte:{since},security_type:in:({",".join(COUPONS)})',
                                               'auction_date', 1000)), today)
            out['status'] = 'ok'
        except Exception as e:
            out.update(status='error', error=type(e).__name__)
        return out
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('auctions')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    with _LOCK:
        _CACHE['auctions'] = (time.time() - (0 if value['status'] == 'ok' else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """The recent coupon results and the coupon supply ahead, in words, for the brief."""
    if not r or r.get('status') != 'ok':
        return []
    out = [text(x) for x in (r.get('recent') or [])[:3]]
    ahead = (r.get('upcoming') or {}).get('coupons') or []
    if ahead:
        out.append('Coupon auctions ahead: ' + '; '.join(f"{c['date']} {c['security']}" + (f" {c['size']}" if c['size'] else '')
                                                       for c in ahead[:5]))
    return out


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
