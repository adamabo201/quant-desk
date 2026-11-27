"""``marketdata.health[]`` of /api/system: one row per mainnet data feed, ``{venue, last_quote_at, rate_headroom,
errors_1h}`` plus ``requests_1m``, ``rate_limit_per_min``, ``error``, ``blocked``, ``expected`` and ``note``.

* ``last_quote_at``: the newest fresh quote of the venue in the latest cross-venue snapshot, else the last successful
  request to its hosts; null when neither exists.
* ``rate_headroom``: 1 − (our requests to the venue in the last minute / its documented public limit per IP). The
  limits below are conservative request counts per minute (a weighted limit is divided by the heaviest weight we use).
  Null for feeds that go through their own clients (Alpaca, Kalshi): their requests are not counted here.
* ``errors_1h``: failed requests to the venue's hosts in the last hour (null when not counted, as above).
* ``blocked``: why the venue's hosts are in backoff, e.g. ``HTTP 451 (region block?)``. Binance and Bybit mainnet refuse
  production's region (HTTP 451 and 403); that is reported here as it is, not hidden.
* ``expected``: whether the feed is expected to quote here, so a null ``last_quote_at`` is a gap to flag only when it
  is true (critic round 3, rank 25). Every feed is expected except Kalshi while no cross-venue snapshot has a row for
  it: Kalshi is priced by the Kalshi scanners through their own client (lab/scanners/engine.py), not by the cross-venue
  snapshot, and ``HOSTS`` names no Kalshi host, so its row has no time of its own. That row says why in ``note``
  (``NOT_EXPECTED``); ``note`` is null on every other row. A snapshot with a Kalshi row (its quote, or the error of a
  read it tried) makes the row expected again, so a failing Kalshi read in the snapshot is never hidden.
Counts cover this process since it started (a deploy resets them).
"""
from __future__ import annotations

import time

from lab.marketdata import VENUES, host_stats, iso, parse_ms

HOSTS = {'www.okx.com': 'okx', 'api.binance.com': 'binance', 'fapi.binance.com': 'binance', 'api.bybit.com': 'bybit',
         'api.exchange.coinbase.com': 'coinbase', 'api.kraken.com': 'kraken', 'futures.kraken.com': 'kraken',
         'api.hyperliquid.xyz': 'hyperliquid'}
# Public REST limits per IP, in requests per minute, taken conservatively from each venue's API documentation:
# OKX 20 per 2 s per market-data endpoint; Binance 6000 weight/min (our heaviest call, depth, weighs up to 5);
# Bybit 600 per 5 s; Coinbase Exchange 10 per s; Kraken spot about 1 per s; Hyperliquid 1200 weight/min (our
# heaviest call, metaAndAssetCtxs, weighs 20).
LIMIT_PER_MIN = {'okx': 600, 'binance': 1200, 'bybit': 7200, 'coinbase': 600, 'kraken': 60, 'hyperliquid': 60}
COUNTED = frozenset(LIMIT_PER_MIN)
# Feeds the cross-venue snapshot is not expected to quote, and why (``expected: false`` until a snapshot has a row
# for one).
NOT_EXPECTED = {'kalshi': 'priced by the Kalshi scanners, not the cross-venue snapshot'}


def rows(snaps: dict | None = None, now: float | None = None) -> list[dict]:
    now = now or time.time()
    stats = host_stats(now)
    quote_at: dict[str, int] = {}
    row_error: dict[str, str] = {}
    named: set[str] = set()  # venues a snapshot has a row for: a quote, or the error of a read it tried
    for snap in (snaps or {}).values():
        for r in snap.get('rows') or []:
            named.add(r.get('venue'))
            t = parse_ms(r.get('ts'))
            if t and not r.get('error') and r.get('mid') is not None:
                quote_at[r['venue']] = max(quote_at.get(r['venue'], 0), t)
            elif r.get('error'):
                row_error.setdefault(r['venue'], r['error'])
    out = []
    for venue in VENUES:
        hosts = [s for h, s in stats.items() if HOSTS.get(h) == venue]
        counted = venue in COUNTED
        used = sum(s['requests_1m'] for s in hosts)
        ok_at = max((s['ok_at'] for s in hosts if s['ok_at']), default=None)
        last = max(hosts, key=lambda s: s['error_at'] or 0, default=None)
        blocked = next((s['blocked'] for s in hosts if s['blocked']), None)
        expected = venue not in NOT_EXPECTED or venue in named
        out.append({'venue': venue,
                    'last_quote_at': iso(quote_at[venue]) if venue in quote_at else (iso(ok_at * 1000) if ok_at else None),
                    'rate_headroom': round(max(0.0, 1 - used / LIMIT_PER_MIN[venue]), 3) if counted else None,
                    'errors_1h': sum(s['errors_1h'] for s in hosts) if counted else None,
                    'requests_1m': used if counted else None, 'rate_limit_per_min': LIMIT_PER_MIN.get(venue),
                    'error': (last['error'] if last and last['error_at'] and last['error_at'] >= (ok_at or 0) else None)
                    if counted else row_error.get(venue), 'blocked': blocked,
                    'expected': expected, 'note': None if expected else NOT_EXPECTED[venue]})
    return out
