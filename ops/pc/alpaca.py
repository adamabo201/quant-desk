"""Alpaca CLI helper for paper trading accounts and market data research.

Allows developers and AI agents to query Alpaca Paper API without manual REST boilerplate,
supporting both the primary strategy account and the explore tier account.

Usage:
    python -m ops.pc.alpaca account [--explore] [--json]
    python -m ops.pc.alpaca positions [--explore] [--json]
    python -m ops.pc.alpaca orders [--explore] [--status open|all] [--limit 20] [--json]
    python -m ops.pc.alpaca bars SYMBOL [--timeframe 1Day] [--limit 50] [--json]
    python -m ops.pc.alpaca quote SYMBOL [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from typing import Any

from lab.trading import live


def _get_api(explore: bool = False) -> live.Alpaca:
    if explore:
        key = os.environ.get('ALPACA_EXPLORE_KEY', '')
        secret = os.environ.get('ALPACA_EXPLORE_SECRET', '')
    else:
        key = os.environ.get('ALPACA_STRATEGY_KEY', '')
        secret = os.environ.get('ALPACA_STRATEGY_SECRET', '')
    return live.Alpaca(key, secret)


def cmd_account(args: argparse.Namespace) -> int:
    api = _get_api(args.explore)
    try:
        data = api.get('/v2/account')
    except Exception as e:
        sys.stderr.write(f"Error reading account: {e}\n")
        return 1

    clean = {
        'account_number': data.get('account_number'),
        'status': data.get('status'),
        'currency': data.get('currency'),
        'cash': str(Decimal(str(data.get('cash', 0)))),
        'equity': str(Decimal(str(data.get('equity', 0)))),
        'buying_power': str(Decimal(str(data.get('buying_power', 0)))),
        'portfolio_value': str(Decimal(str(data.get('portfolio_value', 0)))),
        'long_market_value': str(Decimal(str(data.get('long_market_value', 0)))),
        'short_market_value': str(Decimal(str(data.get('short_market_value', 0)))),
        'account_type': 'explore' if args.explore else 'strategy',
    }

    if args.json:
        print(json.dumps(clean, indent=2))
    else:
        print(f"=== Alpaca Paper Account ({clean['account_type'].upper()}) ===")
        print(f"Status:        {clean['status']}")
        print(f"Equity:        ${float(clean['equity']):,.2f}")
        print(f"Cash:          ${float(clean['cash']):,.2f}")
        print(f"Buying Power:  ${float(clean['buying_power']):,.2f}")
        print(f"Long Value:    ${float(clean['long_market_value']):,.2f}")
        print(f"Short Value:   ${float(clean['short_market_value']):,.2f}")
    return 0


def cmd_positions(args: argparse.Namespace) -> int:
    api = _get_api(args.explore)
    try:
        positions = api.get('/v2/positions') or []
    except Exception as e:
        sys.stderr.write(f"Error reading positions: {e}\n")
        return 1

    rows = []
    for p in positions:
        rows.append({
            'symbol': p.get('symbol'),
            'qty': str(Decimal(str(p.get('qty', 0)))),
            'side': p.get('side'),
            'market_value': str(Decimal(str(p.get('market_value', 0)))),
            'avg_entry_price': str(Decimal(str(p.get('avg_entry_price', 0)))),
            'current_price': str(Decimal(str(p.get('current_price', 0)))),
            'unrealized_pl': str(Decimal(str(p.get('unrealized_pl', 0)))),
            'unrealized_plpc': f"{float(p.get('unrealized_plpc', 0)) * 100:.2f}%",
            'asset_class': p.get('asset_class'),
        })

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"=== Open Positions ({len(rows)}) ===")
        if not rows:
            print("No open positions.")
        else:
            fmt = "{:<8} {:<6} {:>10} {:>12} {:>12} {:>10}"
            print(fmt.format("SYMBOL", "SIDE", "QTY", "MARKET VAL", "UNREAL P&L", "P&L %"))
            print("-" * 64)
            for r in rows:
                print(fmt.format(
                    r['symbol'], r['side'].upper(), r['qty'],
                    f"${float(r['market_value']):,.2f}",
                    f"${float(r['unrealized_pl']):,.2f}",
                    r['unrealized_plpc']
                ))
    return 0


def cmd_orders(args: argparse.Namespace) -> int:
    api = _get_api(args.explore)
    try:
        orders = api.get(f'/v2/orders?status={args.status}&limit={args.limit}') or []
    except Exception as e:
        sys.stderr.write(f"Error reading orders: {e}\n")
        return 1

    rows = []
    for o in orders:
        rows.append({
            'id': o.get('id'),
            'client_order_id': o.get('client_order_id'),
            'symbol': o.get('symbol'),
            'side': o.get('side'),
            'type': o.get('type'),
            'status': o.get('status'),
            'qty': o.get('qty'),
            'filled_qty': o.get('filled_qty'),
            'submitted_at': o.get('submitted_at'),
        })

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"=== Orders (status={args.status}, count={len(rows)}) ===")
        if not rows:
            print("No orders found.")
        else:
            fmt = "{:<10} {:<6} {:<6} {:>8} {:>8} {:<10} {:<24}"
            print(fmt.format("SYMBOL", "SIDE", "TYPE", "QTY", "FILLED", "STATUS", "SUBMITTED"))
            print("-" * 80)
            for r in rows:
                print(fmt.format(
                    r['symbol'], r['side'].upper(), r['type'],
                    str(r['qty'] or '-'), str(r['filled_qty'] or '0'),
                    r['status'], (r['submitted_at'] or '')[:19]
                ))
    return 0


def cmd_bars(args: argparse.Namespace) -> int:
    symbol = args.symbol.upper()
    api = _get_api(args.explore)
    endpoint = f'/v2/stocks/{symbol}/bars?timeframe={args.timeframe}&limit={args.limit}'
    try:
        data = api.get_data(endpoint)
        bars = data.get('bars') or []
    except Exception as e:
        sys.stderr.write(f"Error reading bars for {symbol}: {e}\n")
        return 1

    if args.json:
        print(json.dumps(bars, indent=2))
    else:
        print(f"=== Historical Bars for {symbol} ({args.timeframe}, count={len(bars)}) ===")
        fmt = "{:<20} {:>10} {:>10} {:>10} {:>10} {:>12}"
        print(fmt.format("TIMESTAMP", "OPEN", "HIGH", "LOW", "CLOSE", "VOLUME"))
        print("-" * 76)
        for b in bars:
            ts = b.get('t', '')[:19]
            print(fmt.format(
                ts,
                f"{float(b.get('o', 0)):.2f}",
                f"{float(b.get('h', 0)):.2f}",
                f"{float(b.get('l', 0)):.2f}",
                f"{float(b.get('c', 0)):.2f}",
                f"{int(b.get('v', 0)):,}"
            ))
    return 0


def cmd_quote(args: argparse.Namespace) -> int:
    symbol = args.symbol.upper()
    api = _get_api(args.explore)
    try:
        data = api.get_data(f'/v2/stocks/{symbol}/quotes/latest')
        quote = data.get('quote') or {}
    except Exception as e:
        sys.stderr.write(f"Error reading quote for {symbol}: {e}\n")
        return 1

    out = {
        'symbol': symbol,
        'ask_price': quote.get('ap'),
        'ask_size': quote.get('as'),
        'bid_price': quote.get('bp'),
        'bid_size': quote.get('bs'),
        'timestamp': quote.get('t'),
    }

    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"=== Latest Quote: {symbol} ===")
        print(f"Bid:  ${float(out['bid_price'] or 0):.2f} (size: {out['bid_size']})")
        print(f"Ask:  ${float(out['ask_price'] or 0):.2f} (size: {out['ask_size']})")
        print(f"Time: {out['timestamp']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Alpaca Paper Trading & Market Data CLI helper")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # account
    p_acc = subparsers.add_parser("account", help="Show account equity, cash, and buying power")
    p_acc.add_argument("--explore", action="store_true", help="Query explore account instead of strategy account")
    p_acc.add_argument("--json", action="store_true", help="Output raw JSON")
    p_acc.set_defaults(func=cmd_account)

    # positions
    p_pos = subparsers.add_parser("positions", help="List all open positions")
    p_pos.add_argument("--explore", action="store_true", help="Query explore account")
    p_pos.add_argument("--json", action="store_true", help="Output raw JSON")
    p_pos.set_defaults(func=cmd_positions)

    # orders
    p_ord = subparsers.add_parser("orders", help="List recent orders")
    p_ord.add_argument("--explore", action="store_true", help="Query explore account")
    p_ord.add_argument("--status", choices=["open", "closed", "all"], default="open", help="Order status filter")
    p_ord.add_argument("--limit", type=int, default=20, help="Maximum orders to retrieve")
    p_ord.add_argument("--json", action="store_true", help="Output raw JSON")
    p_ord.set_defaults(func=cmd_orders)

    # bars
    p_bars = subparsers.add_parser("bars", help="Fetch historical bars for a symbol")
    p_bars.add_argument("symbol", help="Stock or ETF ticker (e.g. SPY, QQQ, AAPL)")
    p_bars.add_argument("--timeframe", choices=["1Min", "5Min", "15Min", "1Hour", "1Day"], default="1Day", help="Bar timeframe")
    p_bars.add_argument("--limit", type=int, default=50, help="Number of bars to fetch")
    p_bars.add_argument("--explore", action="store_true", help="Use explore keys")
    p_bars.add_argument("--json", action="store_true", help="Output raw JSON")
    p_bars.set_defaults(func=cmd_bars)

    # quote
    p_quote = subparsers.add_parser("quote", help="Fetch latest top-of-book quote for a symbol")
    p_quote.add_argument("symbol", help="Ticker symbol")
    p_quote.add_argument("--explore", action="store_true", help="Use explore keys")
    p_quote.add_argument("--json", action="store_true", help="Output raw JSON")
    p_quote.set_defaults(func=cmd_quote)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
