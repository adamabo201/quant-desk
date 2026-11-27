"""Tell an option contract from a stock in the Alpaca strategy account's rows (ADR 0037, plan
``.claude/plans/2026-11-13-options-sleeve-order-path.md`` A1).

The options sleeve shares the strategy paper account with the equity sleeves. Every reader that sizes, values,
reconciles or sells that account's positions keeps option rows out of its equity view through ``is_option`` /
``split``; the options sleeve owns them. A row is an option when Alpaca says so (``asset_class == 'us_option'``) or its
symbol is an OCC contract symbol (``SPY261218C00600000``: root, expiry YYMMDD, C/P, strike x 1000), so a row read
without its class is still fenced. Pure functions: nothing here reads a venue, sizes or sends an order.
"""
from __future__ import annotations

import re
from datetime import date

ASSET_CLASS = 'us_option'
MULTIPLIER = 100  # shares per US equity option contract: Alpaca prices a contract per share
LABEL = 'options sleeve (exploration, not evidence)'  # ADR 0037 Decision 5 A
OCC = re.compile(r'^([A-Z][A-Z0-9.]{0,5})(\d{6})([CP])(\d{8})$')


def occ(symbol) -> dict | None:
    """``{underlying, expiry, right, strike}`` of an OCC option symbol (``expiry`` ISO, ``right`` ``call``/``put``,
    ``strike`` in dollars), None for anything else."""
    m = OCC.match(str(symbol or '').strip().upper())
    if not m:
        return None
    root, ymd, right, strike = m.groups()
    try:
        expiry = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:])).isoformat()
    except ValueError:
        return None
    return {'underlying': root, 'expiry': expiry, 'right': 'call' if right == 'C' else 'put', 'strike': int(strike) / 1000}


def is_option(row) -> bool:
    """True for an option position, order or fill row (a dict with ``asset_class`` and/or ``symbol``) or an option
    symbol (a str)."""
    if isinstance(row, dict):
        return row.get('asset_class') == ASSET_CLASS or occ(row.get('symbol')) is not None
    return occ(row) is not None


def split(rows) -> tuple[list, list]:
    """``(others, options)`` of a list of rows, each in its original order; anything not a list gives two empty lists."""
    others, options = [], []
    for r in rows if isinstance(rows, list) else []:
        (options if is_option(r) else others).append(r)
    return others, options


def multiplier(symbol) -> int:
    """Shares per unit of ``symbol``: ``MULTIPLIER`` for an option contract, 1 for anything else."""
    return MULTIPLIER if is_option(symbol) else 1
