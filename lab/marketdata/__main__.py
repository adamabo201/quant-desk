"""Read-only market-data checks (mainnet public data; nothing is placed, cancelled or signed).

    python -m lab.marketdata cross BTC ETH [--json]        cross-venue snapshot
    python -m lab.marketdata quote okx BTC/USDT:USDT       one quote (and funding, for a perp)
    python -m lab.marketdata readiness [venue ...] [--live] production-readiness checklist (docs/architecture/venues.md)
"""
from __future__ import annotations

import argparse
import json
import sys

from lab.marketdata import VENUES, funding, kind_of, quote
from lab.marketdata import cross as cross_mod


def _f(x, fmt='{:,.2f}'):
    return fmt.format(x) if isinstance(x, (int, float)) else '—'


def print_cross(snap: dict, out=sys.stdout) -> None:
    print(f"{snap['symbol']}  index {_f(snap['index'])} (median of {snap['index_n']} spot mids, USD)  "
          f"USDT/USD {_f(snap['usdt_usd'], '{:.5f}')}  spot range {_f(snap['spot_range_bp'])} bp  "
          f"funding range {_f(snap['funding_range_8h_bp'], '{:.3f}')} bp/8h "
          f"({snap['funding_high'] or '—'} high, {snap['funding_low'] or '—'} low)", file=out)
    print(f"  {'venue':<12}{'kind':<6}{'mid':>14}{'spread bp':>11}{'size bid/ask':>22}{'fund bp/8h':>12}{'basis bp':>10}{'age s':>8}  flag",
          file=out)
    for r in snap['rows']:
        size = f"{_f(r['bid_size'], '{:.4g}')}/{_f(r['ask_size'], '{:.4g}')}"
        flag = ('STALE ' if r['stale'] else '') + (r['error'] or '')
        print(f"  {r['venue']:<12}{r['kind']:<6}{_f(r['mid']):>14}{_f(r['spread_bp']):>11}{size:>22}"
              f"{_f(r['funding_8h_bp'], '{:.3f}'):>12}{_f(r['basis_bp']):>10}{_f(r['age_s'], '{:.1f}'):>8}  {flag}", file=out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.marketdata', description='Read-only mainnet market data.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('cross')
    c.add_argument('coins', nargs='*', default=list(cross_mod.COINS))
    c.add_argument('--json', action='store_true')
    q = sub.add_parser('quote')
    q.add_argument('venue', choices=VENUES)
    q.add_argument('symbol')
    q.add_argument('--transport', choices=('rest', 'ccxt'))
    r = sub.add_parser('readiness')
    r.add_argument('venues', nargs='*')
    r.add_argument('--live', action='store_true', help='also read one live mainnet quote per venue')
    a = ap.parse_args(argv)
    if a.cmd == 'cross':
        snaps = cross_mod.snapshot_many(tuple(x.upper() for x in a.coins))
        if a.json:
            print(json.dumps(snaps, indent=1, default=str))
        else:
            for s in snaps.values():
                print_cross(s)
        return 0
    if a.cmd == 'quote':
        t = quote(a.venue, a.symbol, a.transport)
        print(f'{a.venue} {a.symbol}: bid {t.bid} ({t.bid_size}) ask {t.ask} ({t.ask_size}) last {t.last} '
              f'mid {t.mid} spread {_f(t.spread_bp)} bp at {t.time}')
        if kind_of(a.symbol) == 'perp':
            f = funding(a.venue, a.symbol, a.transport)
            print(f'funding {f.rate:+.6%} per {f.interval_h:g} h = {f.rate_8h * 1e4:+.3f} bp/8h, APR {f.apr:+.2%}, next {f.next_ts}')
        return 0
    from lab.marketdata.fills import READINESS_VENUES, readiness
    for v in a.venues or READINESS_VENUES:
        rep = readiness(v, check_data=a.live)
        print(f"{v} ({rep['env']}): {'READY' if rep['ready'] else 'not ready'}")
        for chk in rep['checks']:
            print(f"  [{'x' if chk['ok'] else ' '}] {chk['name']:<13} {chk['detail']}")
        print(f"  go live: {rep['go_live']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
