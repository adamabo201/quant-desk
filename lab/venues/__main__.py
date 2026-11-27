"""Read-only venue checks (never places or cancels anything).

    python -m lab.venues list                     # venues, their test env and the variables they read
    python -m lab.venues check <venue> [--symbol S] [--env live] [--kind spot|perp] [--register-baseline | --reset-baseline]

``check`` prints the env, whether keys are set, the instrument count and one quote. Ordinary accounts include
equity; a pre-seeded test account (Binance spot testnet, Bybit demo spot: ``--kind spot``) shows only changes since
an existing baseline, never the seeded sum as equity. Missing baselines require explicit ``--register-baseline`` (create-only);
``--reset-baseline`` intentionally replaces one. Creation/reset read current balances and write a local file,
never an order; registering an existing valid record leaves it untouched. Legacy records retain unknown
registration provenance. With keys
kept in Secret Manager, run it on the production VM inside the desk container
(``docker exec desk python3 -m lab.venues check bybit``).
"""
from __future__ import annotations

import argparse
import sys
from typing import Any

from lab.venues import CREDENTIALS, ENVS, ccxt_venue, get, missing_credentials

DEFAULT_SYMBOL = {'alpaca': 'SPY', 'kalshi-perps': 'KXBTCPERP1', 'bybit': 'BTC/USDT:USDT', 'okx': 'BTC/USDT:USDT',
                  'binance': 'BTC/USDT', 'binanceusdm': 'BTC/USDT:USDT'}
KALSHI_SERIES = 'KXBTCD'  # hourly BTC markets: always some open
PUBLIC_DATA = {'kalshi', 'bybit', 'okx', 'binance', 'binanceusdm'}  # instruments and quotes readable without keys


def _try(label: str, fn, out):
    """``fn()``, or None after printing the error on the ``label`` line."""
    try:
        return fn()
    except Exception as e:
        print(f'{label:<12} error: {type(e).__name__}: {str(e)[:200]}', file=out)
        return None


def check(venue_id: str, symbol: str | None = None, env: str | None = None, out=sys.stdout,
          reset_baseline: bool = False, register_baseline: bool = False, kind: str | None = None) -> int:
    """Exit code 0 when every read that could run worked. ``kind`` picks a ccxt venue's account (default its own)."""
    if reset_baseline and register_baseline:
        print('baseline     --register-baseline and --reset-baseline are mutually exclusive', file=out)
        return 1
    v = get(venue_id, env=env, **({'kind': kind} if kind else {}))
    missing = missing_credentials(venue_id)
    live = v.env == 'live'
    keyless = not CREDENTIALS[venue_id][1]  # a public-data-only venue (binanceusdm testnet)
    print(f'venue        {venue_id}', file=out)
    print(f'env          {v.env}', file=out)
    print('keys         ' + ('not used (live = public data only)' if live else 'none: this venue is public data only' if keyless
                             else 'set' if not missing else 'missing: ' + ', '.join(missing)), file=out)
    ok = True
    seeded = bool(getattr(v, 'seeded', False))
    baseline_action = register_baseline or reset_baseline
    if baseline_action and (not seeded or live or keyless):
        print('baseline     error: registration/reset requires a supported pre-seeded test account', file=out)
        return 1
    if baseline_action and missing:
        print('baseline     error: registration/reset requires test-account credentials', file=out)
        return 1
    if not live and not keyless and not missing:
        if seeded:
            venue_any: Any = v
            operation = venue_any.reset_baseline if reset_baseline else venue_any.register_baseline if register_baseline else venue_any.baseline
            base = _try('baseline', operation, out)
            ok = base is not None
            if base:
                if reset_baseline:
                    print('baseline     reset to the current balances', file=out)
                elif register_baseline:
                    print('baseline     registered or existing baseline retained (create-only)', file=out)
                print(f"baseline     {base['at']}, {len(base['balances'])} assets (positions are balance - baseline)", file=out)
                provenance = base.get('registration', 'legacy provenance unknown')
                print(f'provenance   {provenance} (local record, not approval evidence)', file=out)
            pnl = _try('vs baseline', venue_any.equity_vs_baseline, out)
            if pnl is not None:
                print(f'vs baseline  {pnl:+,.2f} (seeded testnet balance changes at current prices; not account equity)', file=out)
            ok = ok and pnl is not None
        else:
            equity = _try('equity', v.equity, out)
            if equity is not None:
                print(f'equity       {equity:,.2f}', file=out)
            ok = equity is not None
        positions = _try('positions', v.positions, out)
        if positions is not None:
            print(f'positions    {len(positions)}', file=out)
        ok = ok and positions is not None
        info = _try('account', v.account_info, out) if hasattr(v, 'account_info') else None
        if info:
            print('account      ' + ', '.join(f'{k} {val}' for k, val in info.items()), file=out)
            if info.get('perps_enabled') is False and getattr(v, 'kind', None) == 'perp' and venue_id != 'okx':
                print(f"note         perps need a unified account in cross margin on {venue_id} demo "
                      f"({info.get('account_mode')}, {info.get('margin_mode')})", file=out)
            elif info.get('perps_enabled') is False and getattr(v, 'kind', None) == 'perp':
                print(f"note         perps need account level 2 (Spot and futures); this account is level "
                      f"{info['account_level']} ({info['account_mode']}): switch it in the {venue_id} demo settings", file=out)
    elif not live and not keyless:
        print('equity       skipped (no keys)', file=out)
        if venue_id not in PUBLIC_DATA:
            print('market data  skipped (this venue needs keys for it too)', file=out)
            return 0
    if venue_id == 'kalshi':
        kalshi_any: Any = v
        insts = _try('instruments', lambda: kalshi_any.instruments(series=KALSHI_SERIES), out)
        if insts is not None:
            print(f'instruments  {len(insts)} open {KALSHI_SERIES} markets', file=out)
            symbol = symbol or (insts[0].symbol if insts else None)
    else:
        insts = _try('instruments', v.instruments, out)
        if insts is not None:
            print(f'instruments  {len(insts)}', file=out)
    ok = ok and insts is not None
    symbol = symbol or (ccxt_venue.DEFAULT_SYMBOL.get(kind) if kind else None) or DEFAULT_SYMBOL.get(venue_id)
    if symbol:
        q = _try('quote', lambda: v.quote(symbol), out)
        if q is not None:
            spread = f', half-spread {q.half_spread_bps:.2f} bp' if q.half_spread_bps is not None else ''
            print(f'quote        {symbol}: bid {q.bid} ask {q.ask} last {q.last}{spread}', file=out)
        ok = ok and q is not None
    fm = v.fee_model(symbol)
    fees = f'kalshi formula, taker rate {fm.rate}' if fm.kind == 'kalshi' else f'maker {fm.maker_bps:g} bp, taker {fm.taker_bps:g} bp'
    print(f'fees         {fees} (as of {fm.as_of}; {fm.source})', file=out)
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.venues', description='Venue reads; optional explicit local baseline registration/reset. Never orders.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list')
    c = sub.add_parser('check')
    c.add_argument('venue', choices=sorted(CREDENTIALS))
    c.add_argument('--symbol')
    c.add_argument('--env', choices=ENVS)
    c.add_argument('--kind', choices=('spot', 'perp'), help="a ccxt venue's account (bybit, okx: spot or perp)")
    baseline = c.add_mutually_exclusive_group()
    baseline.add_argument('--register-baseline', action='store_true',
                          help='explicitly create a missing test-account baseline; preserve a valid existing record')
    baseline.add_argument('--reset-baseline', action='store_true',
                          help='explicitly replace a pre-seeded test-account baseline with current balances (local file only)')
    a = ap.parse_args(argv)
    if a.cmd == 'list':
        for vid, (env, names) in CREDENTIALS.items():
            print(f'{vid:<13} {env:<8} {", ".join(names) or "(public data only)"}')
        return 0
    return check(a.venue, a.symbol, a.env, reset_baseline=a.reset_baseline, register_baseline=a.register_baseline,
                 kind=a.kind)


if __name__ == '__main__':
    sys.exit(main())
