"""Every sleeve and non-sleeve name the desk's tables show, with one state and where that state came from (#3011).

The list reads, never copies: no verdict, cap, kill level or pause reason lives here. Each row names its ``source``
and carries only the ``decided``/``by``/``reason`` that source already holds. The sources:

* ``live.RETIRED``: the sleeves retired for good, with the date and reason (``live.passing`` leaves them out);
* ``live.passing``: the sleeves the strategy trader runs (verdicts in ``lab/results/<name>.json``);
* ``live.SLEEVE_PAUSES`` through ``live.sleeve_pause``, in force where the sleeve trades (``live.sleeve_venue``);
* ``journal.killed``: a latched kill (``lab.desk.alphas.killed_sleeves``), its rule in ``live.SLEEVE_KILLS``;
* ``switch``: the owner switches of the sleeves no experiment drives (``AI_IDEAS_TRADE``, ``AI_RATINGS_TRADE``);
* ``owner sleeve``: tokenized-gap, which has no experiment and no switch, only its pause and kill;
* ``explore roster``: the members of ``lab/explore/cohort-2026-10.toml`` (``explore`` is also a flag on every row);
* ``paper_book.SCANNERS``: the Kalshi demo scanners (``shadow`` for an ``EARN_FIRST`` one, and for a scored scanner in
  ``alphas.SCANNERS`` that still scans but is not on the list, so books no order); ``book.HEDGE_ALPHA``: the perps hedge
  of the Kalshi bets;
* ``scanners.STOPPED``: the scanners stopped for good (``lab.scanners.engine``), with the owner's decision;
* ``leaderboard``: a ``lab/results/leaderboard.json`` row that passes the gate (``alphas.RESEARCH_VERDICTS``) and no
  other source trades, ``research``, with why it is not traded (``alphas.research_why``: its toml's ``live`` or a stale
  holdout);
* ``ledger fill_alloc``: every owner name the ledger holds. One no other source names reads ``unknown``, listed,
  never dropped; a ledger that cannot be read is ``sources.ledger`` ``unavailable: <why>``.

The labels of the names that are not sleeves (``NON_SLEEVES``, and the ``<tag> (bybit)`` family
``lab.accounting.costs.fill_costs`` makes) are the one thing this module owns.

State, one per name, by precedence: retired > killed > paused > trading > shadow > explore > stopped > research >
unknown (non-sleeve rows: ``non_sleeve``).

Usage: ``python -m lab.desk.sleeves`` prints the list as JSON.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

# What each owner name that is not a sleeve means (``ledger.NOT_SLEEVES``, ``ledger.UNOWNED``, ``live.TREASURY``).
NON_SLEEVES = {
    'treasury': 'The cash buffer (BIL), held to TREASURY_BUFFER',
    'probe': 'An execution probe: it buys and sells only what it bought',
    'reconcile': 'Reconciled to the broker',
    'unattributed': 'No record names a sleeve for this fill',
    'strategy': 'A strategy-account order no record ties to one sleeve',
    'stop': 'A stop order no record ties to one sleeve',
}
BYBIT_SUFFIX = ' (bybit)'  # costs.fill_costs: a Bybit demo fill with no fill_alloc row, named '<tag> (bybit)'
BYBIT_MEANING = 'A Bybit demo fill with no split record, so no sleeve is named'
NETTED_MEANING = 'One order netted for several owners (ledger.is_sleeve: never one sleeve)'
AI_IDEAS_ENV = 'AI_IDEAS_TRADE'  # ops/jobs/desk_ideas.py TRADE_ENV: '1' posts the ideas to the AI-ideas paper sleeve
UNKNOWN_REASON = 'in the ledger, in no sleeve source'
PRECEDENCE = ('retired', 'killed', 'paused', 'trading', 'shadow', 'explore', 'stopped', 'research')
SHADOW_REASON = 'scans and scores its signals; not in paper_book.SCANNERS, so it books no order'


def _now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _why(e: BaseException) -> str:
    return f'unavailable: {type(e).__name__}: {e}'[:160]


def _ruling(entry: dict | None) -> dict:
    return {k: entry[k] for k in ('decided', 'by', 'reason') if isinstance(entry, dict) and entry.get(k)}


def non_sleeve(name: str) -> dict | None:
    """The row of an owner name that is not a sleeve, or None when ``name`` can be one."""
    if name in NON_SLEEVES:
        meaning = NON_SLEEVES[name]
    elif name.endswith(BYBIT_SUFFIX):
        meaning = BYBIT_MEANING
    elif '+' in name:
        meaning = NETTED_MEANING
    else:
        return None
    return {'name': name, 'kind': 'non_sleeve', 'state': 'non_sleeve', 'source': 'non-sleeve label', 'venue': None,
            'explore': False, 'reason': meaning}


def ledger_owners(path: Path | None = None) -> tuple[list[str], str]:
    """The distinct ``fill_alloc`` owner names, read only, and how the read went (``read``, ``missing``,
    ``unavailable: <why>``, ``no fill_alloc table``)."""
    from lab.accounting import ledger
    path = Path(path or ledger.DB)
    if not path.exists():
        return [], 'missing'
    try:
        con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fill_alloc'").fetchone():
                return [], 'no fill_alloc table'
            names = sorted({str(r[0]) for r in con.execute('SELECT DISTINCT strategy FROM fill_alloc') if r[0]})
        finally:
            con.close()
    except sqlite3.Error as e:
        return [], _why(e)
    return names, 'read'


def sleeves(ledger_path: Path | None = None, roster_path: Path | None = None, board_path: Path | None = None) -> dict:
    """``{as_of, rows, sources}``: one row per name (module doc), sleeves first by state, then the non-sleeve rows.
    A row: ``name``, ``kind`` (``strategy``, ``ai``, ``owner``, ``scanner``, ``perps``, ``non_sleeve``), ``state``,
    ``source``, ``venue``, ``explore`` and, when its source holds them, ``decided``, ``by``, ``reason``."""
    from lab.desk import alphas, book
    from lab.explore import roster
    from lab.predmarkets import paper_book
    from lab.scanners import engine as scanners
    from lab.trading import live
    sources: dict[str, str] = {}
    claims: dict[str, dict] = {}  # name -> {state: row} (each source's claim; the precedence picks one)
    kinds: dict[str, tuple[str, str | None]] = {}

    def claim(name, state, source, kind=None, venue=None, **ruling):
        if kind is not None:
            kinds.setdefault(name, (kind, venue))
        claims.setdefault(name, {}).setdefault(state, {'source': source, **ruling})

    for name, entry in live.RETIRED.items():
        claim(name, 'retired', 'live.RETIRED', 'strategy', **_ruling(entry))
    try:
        for e in live.passing():
            claim(e.name, 'trading', 'live.passing', 'strategy', live.sleeve_venue(e))
        sources['passing'] = 'read'
    except Exception as e:  # the results files: a failed read is shown, and the rows it would give are missing
        sources['passing'] = _why(e)
    claim(live.TOKENIZED_GAP_SLEEVE, 'trading', 'owner sleeve', 'owner', 'alpaca')
    for name, env in ((live.AI_SLEEVE, AI_IDEAS_ENV), (live.RATINGS_SLEEVE, live.RATINGS_ENV)):
        value = os.environ.get(env, '').strip()
        claim(name, 'trading' if value == '1' else 'paused', 'switch', 'ai', 'alpaca',
              reason=f'{env} is 1' if value == '1' else f'{env} is {value or "unset"}, not 1')
    for name in live.SLEEVE_PAUSES:
        kinds.setdefault(name, ('strategy', None))
    for name, (_, venue) in list(kinds.items()):
        # where it trades; a name with no venue known is paused only by a pause that holds on every venue
        pause = live.sleeve_pause(name, venue)
        if pause:
            claim(name, 'paused', 'live.SLEEVE_PAUSES', **_ruling(pause))
    try:
        for name in alphas.killed_sleeves():
            claim(name, 'killed', 'journal.killed', 'strategy', **_ruling(live.SLEEVE_KILLS.get(name)))
        sources['journal'] = 'read'
    except Exception as e:  # alphas caches and swallows its own failures; this guards a changed reader
        sources['journal'] = _why(e)
    explore: set[str] = set()
    try:
        explore = {str(m['experiment']) for m in roster.load(roster_path or roster.ROSTER).get('member') or []
                   if isinstance(m, dict) and m.get('experiment')}
        sources['roster'] = 'read'
    except Exception as e:  # a missing or broken roster file
        sources['roster'] = _why(e)
    for name in explore:
        claim(name, 'explore', 'explore roster', 'strategy', 'alpaca-explore')
    for name in paper_book.SCANNERS:
        claim(name, 'shadow' if name in paper_book.EARN_FIRST else 'trading', 'paper_book.SCANNERS', 'scanner',
              'kalshi')
    for name in alphas.SCANNERS:
        venue = alphas.SCANNER_VENUES.get(name, (None,))[0]
        if name in scanners.STOPPED:
            claim(name, 'stopped', 'scanners.STOPPED', 'scanner', venue, **_ruling(scanners.STOPPED[name]))
        elif name not in paper_book.SCANNERS:
            claim(name, 'shadow', 'paper_book.SCANNERS', 'scanner', venue, reason=SHADOW_REASON)
    claim(book.HEDGE_ALPHA, 'trading', 'book.HEDGE_ALPHA', 'perps', 'perps')
    board = alphas.LEADERBOARD if board_path is None else Path(board_path)
    rows_read = alphas.leaderboard_rows(board)
    # leaderboard_rows gives [] for a missing or unreadable file: shown here, never read as "no research rows"
    sources['leaderboard'] = 'read' if rows_read else ('empty or unreadable' if board.exists() else 'missing')
    for r in rows_read:
        if r.get('verdict') in alphas.RESEARCH_VERDICTS and r.get('experiment'):
            claim(str(r['experiment']), 'research', 'leaderboard', 'strategy', reason=alphas.research_why(r))
    owners, sources['ledger'] = ledger_owners(ledger_path)

    rows = []
    for name in sorted(claims):
        if non_sleeve(name):
            continue
        state = next(s for s in PRECEDENCE if s in claims[name])
        kind, venue = kinds.get(name, ('strategy', None))
        rows.append({'name': name, 'kind': kind, 'state': state, 'venue': venue, 'explore': name in explore,
                     **claims[name][state]})
    listed = {r['name'] for r in rows}
    for name in owners:
        if name not in listed and not non_sleeve(name):
            rows.append({'name': name, 'kind': 'strategy', 'state': 'unknown', 'source': 'ledger fill_alloc',
                         'venue': None, 'explore': False, 'reason': UNKNOWN_REASON})
    rows.sort(key=lambda r: ((*PRECEDENCE, 'unknown').index(r['state']), r['name']))
    extra = sorted({n for n in owners if non_sleeve(n) and n not in NON_SLEEVES})
    rows += [non_sleeve(n) for n in (*NON_SLEEVES, *extra)]
    return {'as_of': _now(), 'rows': rows, 'sources': sources}


def state_of(name: str, listing: dict) -> dict:
    """The row of ``name`` in ``listing`` (``sleeves()``), its non-sleeve row, or an ``unknown`` row: never None."""
    for r in listing.get('rows') or []:
        if r.get('name') == name:
            return r
    return non_sleeve(name) or {'name': name, 'kind': 'strategy', 'state': 'unknown', 'source': None, 'venue': None,
                                'explore': False, 'reason': 'in no sleeve source'}



def cached() -> dict | None:
    """``sleeves()`` reused for ``alphas.SPECS_TTL`` (it reads every results file); None when the first read failed."""
    from lab.desk import alphas
    return alphas._cached('sleeve_states', alphas.SPECS_TTL, sleeves)


def with_states(rows: list[dict], key: str, listing: dict | None) -> list[dict]:
    """Copies of ``rows`` with ``state`` and ``kind`` of the name at ``row[key]`` (``state_of``). A ``listing`` that
    could not be read gives ``state: 'unavailable'``, never a guessed state."""
    out = []
    for r in rows:
        hit = state_of(str(r.get(key)), listing) if listing else {'state': 'unavailable', 'kind': None}
        out.append({**r, 'state': hit['state'], 'kind': hit['kind']})
    return out



def with_state_map(by_name: dict, listing: dict | None) -> dict:
    """``{name: entry}`` with each dict entry's ``state`` and, unless it trades, ``state_reason`` (its source's reason,
    e.g. the owner's pause): the ``accounts.sleeves`` shape. ``unavailable`` when the list could not be read."""
    out = {}
    for name, entry in by_name.items():
        if not isinstance(entry, dict):
            out[name] = entry
            continue
        hit = state_of(str(name), listing) if listing else {'state': 'unavailable', 'reason': 'the sleeve list was not read'}
        out[name] = {**entry, 'state': hit['state'], 'state_reason': None if hit['state'] == 'trading' else hit.get('reason')}
    return out


if __name__ == '__main__':
    print(json.dumps(sleeves(), indent=1))
