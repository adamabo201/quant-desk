"""The switch of the crypto sleeves' venue (ADR 0010): flatten their Alpaca positions, then re-point the trader.

    python -m lab.trading.switch_crypto_venue flatten            # plan only: the sells it would send, nothing sent
    python -m lab.trading.switch_crypto_venue flatten --execute  # sell every Alpaca crypto position and settle the fills
    python -m lab.trading.switch_crypto_venue seed-equity        # record today's Bybit equity so the breaker is armed tomorrow
    python -m lab.trading.switch_crypto_venue epoch --to bybit   # plan only: which fill records would end and restart
    python -m lab.trading.switch_crypto_venue epoch --to bybit --execute  # end the old venue's fill records, record the venue
    python -m lab.trading.switch_crypto_venue epoch --to bybit --reincept            # plan only: the books a re-incept would restart
    python -m lab.trading.switch_crypto_venue epoch --to bybit --reincept --execute  # one-off: restart the fill books from the account

The runbook is docs/operations/ops.md "Switch the crypto sleeves' venue". ``flatten_alpaca_crypto`` sells every crypto position on
the Alpaca strategy account at market, through the trader's own ``_send`` (the per-order ceiling, the receipt and the fill
book as any session order; a position over the ceiling goes in several orders under it), waits for the fills and settles
them (``fill_nav.sync``) before the journal is saved, so the sleeves' books are square when the next crypto session opens
them again on the new venue (``CRYPTO_VENUE``). The sleeves' targets in the journal are kept: the first session on the new
venue finds no position there and buys them. ``STAGING=1`` sends nothing. Never a buy; never a position the sleeves do not
hold short (spot crypto is long only). The flatten and the scheduler's trader share ``state.json``, and the last writer
wins: ``--execute`` refuses (``status: journal_busy``) while a session wrote it within ``SESSION_QUIET``, and the runbook
names the window (after the 00:10 UTC crypto session has settled, before the US open). Its run is recorded as session
``crypto-flatten``, so it never stands in for the day's crypto session in the missed-session alert or the mirror.

``start_venue_epoch`` (``epoch --to``) is the only place a venue change touches the books (#1918, LEDGER 2026-11-09
#468). The kill basis carries over: the sleeves' model NAV, peak and drawdown and every latched kill are left as they
are, so a config change can never disarm a kill. Only the fill-NAV record gets a new epoch: each flat crypto fill book
is archived under ``fill_book['closed']`` labelled with the old venue, and a fresh book on the new venue starts at the
sleeve's model NAV on its first valuation (divergence 0). It records the target in ``journal['crypto_venue']``, so a
re-run is a no-op and a rollback is the same command with the old venue. It refuses while a book still holds coins
(flatten first) and keeps the book of a sleeve paused on the new venue (``live.sleeve_pause``) as is, naming it. The
session loop never does any of this: it only reports a venue that differs from the journal's (``venue_mismatch``).

``reincept_fill_epoch`` (``epoch --to <venue> --reincept``, #1561, #1918) is the one-off for books that hold coins, which
``epoch`` refuses: on the venue the journal already trades, it archives every crypto fill book (paused ones too, named)
and restarts it from the account's actual holdings, so a ghost residue (#1919: 0.513216337 ADA of fee coins no order will
ever sell) is cleared, and the new epoch starts at the model NAV (divergence 0). Unlike ``epoch``, it restarts a paused
sleeve's book too (the 0.513 ADA ghost sits in paused crypto-trend-basket), naming it in ``paused_reincepted`` and
archiving the old book; it refuses unless ``fill_nav.COIN_FEE_NET`` (#1919), or the next exit re-grows a ghost. Each symbol the account holds is shared
among the books that claim it, sleeves that still target it first, each capped at its own claim; a claim the account
does not hold is dropped and reported. Model NAV, peak, drawdown and latched kills are not touched (LEDGER #468); a killed
sleeve's book is archived with no new one. It runs once per venue (a second run is ``already``), refuses while an order
is open (in the fill book or at the broker), writes nothing without ``--execute``, and every run, dry or not, is appended
to ``crypto_reincept.jsonl`` under the state dir.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone

from lab.trading import live, safety
from lab.accounting import fill_nav
from lab.trading.live import Alpaca, _checks_ctx, _crypto_symbol, _fill_split, _journal, _num, _read_positions, _save, _send, order_ceiling, order_checks, restore_fence, sell_qty

log = logging.getLogger(__name__)
REINCEPT_LOG = 'crypto_reincept.jsonl'  # every re-incept run, dry or executed, appended under the live state dir
CEILING_HEADROOM = 0.9  # each flatten order is sized to this share of the per-order ceiling, so a mark move never withholds it
RUN_SUFFIX = 'crypto-flatten'
SESSION_QUIET = timedelta(minutes=10)  # no session has written state.json this recently: safe to save the flatten


def journal_busy(now: datetime | None = None) -> str | None:
    """Why the journal must not be written now: a session saved ``state.json`` within ``SESSION_QUIET`` (one may still be
    running, and its save would be lost or overwrite the flatten's). None when it is quiet."""
    from lab.trading.live import STATE_DIR
    path = STATE_DIR / 'state.json'
    if not path.exists():
        return None
    now = now or datetime.now(timezone.utc)
    age = now - datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    if age < SESSION_QUIET:
        return f'state.json written {max(age, timedelta(0)).total_seconds() / 60:.1f} min ago: a session may be running; retry after {SESSION_QUIET.total_seconds() / 60:.0f} quiet minutes'
    return None


def flatten_alpaca_crypto(api, journal: dict, now: datetime | None = None, execute: bool = False, wait: float = 60.0,
                          fence: dict | None = None) -> dict:
    """Sell every crypto position of the Alpaca account (see the module doc). Returns the run report, also appended to
    ``journal['runs']`` and saved when ``execute``."""
    if safety.staging():
        return safety.skipped('switch_crypto_venue.flatten')
    now = now or datetime.now(timezone.utc)
    busy = journal_busy(now) if execute else None
    if busy:  # risk review of #1405: the trader and this command write the same journal, last writer wins
        return {'status': 'journal_busy', 'detail': busy, 'executed': False}
    at = now.isoformat()
    run_id = f'{now.date().isoformat()}-{RUN_SUFFIX}'
    rows, _snapshot = _read_positions(api)
    held = [p for p in rows if p.get('asset_class') == 'crypto' and (_num(p.get('qty')) or 0.0) > 0]
    limit = order_ceiling()
    per_order = limit * CEILING_HEADROOM if limit else math.inf
    ctx = _checks_ctx(execute, fence, None, journal, path='session')
    report = {'id': run_id, 'at': at, 'session': 'crypto-flatten', 'flatten': True, 'venue_from': 'alpaca', 'executed': bool(execute),
              'positions': {}, 'orders': []}
    for position in held:
        sym = _crypto_symbol(position['symbol'])
        qty, mv = float(position['qty']), float(position.get('market_value') or 0.0)
        px = mv / qty if qty and mv else None
        report['positions'][sym] = {'qty': qty, 'market_value': mv}
        parts = max(1, math.ceil(mv / per_order)) if mv and per_order != math.inf else 1
        chunk = qty / parts
        for i in range(parts):
            last = i == parts - 1
            order = {'symbol': sym, 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                     'client_order_id': f"lab-{run_id}-{now:%H%M}-{sym.replace('/', '')}-{i + 1}",
                     'qty': sell_qty(qty - chunk * i, position) if last else f'{chunk:.9f}'.rstrip('0').rstrip('.')}
            usd = (mv - mv / parts * i) if last else mv / parts
            if execute:
                frac = _fill_split(journal, sym, 'crypto', 'sell', usd, px)
                _send(api, journal, order, 'crypto', at, frac, price=px, ctx=ctx)
                _save(journal)  # each receipt on disk before the next order: a crash loses no sent order's record
            else:
                order['checks'] = order_checks(order, 'crypto', withheld_by='switch', **ctx)
            report['orders'].append(order)
    if execute:
        sent = {o['client_order_id'] for o in report['orders'] if str(o.get('result', '')) and not str(o['result']).startswith(('error', 'withheld'))}
        deadline = time.time() + wait
        while True:  # settle the sells here: once the trader is re-pointed, its sync no longer lists Alpaca's orders
            unreconciled = fill_nav.sync(api, journal, now)['unreconciled']
            pending = sent & set((journal.get('fill_book') or {}).get('pending') or {})
            if not pending or time.time() >= deadline:
                break
            time.sleep(2)
        report['unsettled'] = sorted(pending)
        report['unreconciled'] = unreconciled
        journal['runs'] = (journal['runs'] + [report])[-200:]
        _save(journal)
    return report


def start_venue_epoch(journal: dict, venue_to: str, now: datetime | None = None, execute: bool = True) -> dict:
    """Start a new fill-NAV epoch for the crypto sleeves on ``venue_to`` (see the module doc). Mutates ``journal`` only
    when ``execute`` and the status is ``ok``; the caller saves it. ``passing()`` failing raises before anything is
    written: a switch that cannot name the crypto sleeves does not run."""
    if safety.staging():
        return safety.skipped('switch_crypto_venue.epoch')
    now = now or datetime.now(timezone.utc)
    venue_to = str(venue_to).strip().lower()
    venue_from = journal.get('crypto_venue') or 'alpaca'
    report = {'at': now.isoformat(), 'venue_from': venue_from, 'venue_to': venue_to, 'executed': bool(execute),
              'epochs': [], 'paused_kept': {}}
    if journal.get('crypto_venue') == venue_to:
        return {**report, 'status': 'already', 'executed': False,
                'detail': f'the journal already records {venue_to}: nothing to switch'}
    fb = journal.get('fill_book') or {}
    books = fb.get('sleeves') or {}
    names = {e.name for e in live.passing() if live.is_crypto(e)} | {n for n, b in books.items() if b.get('kind') == 'crypto'}
    pending = {n for o in (fb.get('pending') or {}).values() for n in (o.get('split') or {})}
    held = sorted(n for n in names if n in books and (n in pending or any(abs(q) > 1e-12 for q in books[n]['qty'].values())))
    paused = {n: f"paused on {venue_to} since {live.SLEEVE_PAUSES[n].get('decided')}: its book is kept as is"
              for n in sorted(names) if live.sleeve_pause(n, venue_to) and n in books}
    held = [n for n in held if n not in paused]
    if held:
        return {**report, 'status': 'not_flat', 'executed': False,
                'detail': f"{', '.join(held)} still hold coins or a pending order: flatten first"}
    report.update(status='ok', epochs=sorted(n for n in names if n in books and n not in paused), paused_kept=paused)
    if not execute:
        return report
    for name in report['epochs']:
        book = books.pop(name)
        fb.setdefault('closed', []).append({**book, 'sleeve': name, 'venue': venue_from, 'closed_at': report['at'],
                                            'closed_by': 'switch_crypto_venue epoch'})
        if name not in (journal.get('killed') or {}):  # a killed sleeve stays without a book: the kill stays latched
            books[name] = {**fill_nav._new_book('crypto', book.get('capital'), None, report['at']),
                           'epoch_start': 'model', 'venue': venue_to}
    journal['crypto_venue'] = venue_to
    journal['crypto_venue_switches'] = (journal.get('crypto_venue_switches') or []) + [
        {'at': report['at'], 'from': venue_from, 'to': venue_to, 'epochs': report['epochs'], 'paused_kept': sorted(paused)}]
    return report


def _share(held: float, claims: dict[str, float], targeted: set[str]) -> dict[str, float]:
    """``held`` coins of one symbol shared among the books that claim it: sleeves that still target the symbol first,
    then the rest, each pro rata and capped at its own claim. Coins nobody claims stay unattributed (probes, dust)."""
    out, left = {}, max(held, 0.0)
    for group in (sorted(n for n in claims if n in targeted), sorted(n for n in claims if n not in targeted)):
        total = sum(claims[n] for n in group)
        for n in group:
            out[n] = claims[n] if total <= left else claims[n] * left / total if total else 0.0
        left = max(left - sum(out[n] for n in group), 0.0)
    return out


def reincept_fill_epoch(journal: dict, venue: str, account_qty: dict[str, float], open_orders: list[str],
                        now: datetime | None = None, execute: bool = False) -> dict:
    """Restart the crypto fill books from the account's holdings on ``venue`` (module doc). ``account_qty``: the
    venue account's crypto holdings ``{'ADA/USD': qty}``, as read now; ``open_orders``: the venue's open crypto order
    ids. Mutates ``journal`` only when ``execute`` and the status is ``ok``; the caller saves it."""
    if safety.staging():
        return safety.skipped('switch_crypto_venue.reincept')
    now = now or datetime.now(timezone.utc)
    venue = str(venue).strip().lower()
    recorded = journal.get('crypto_venue')
    report = {'at': now.isoformat(), 'mode': 'reincept', 'venue': venue, 'executed': bool(execute),
              'account': dict(sorted(account_qty.items())), 'sleeves': {}, 'dropped': {}}
    if not getattr(fill_nav, 'COIN_FEE_NET', False):  # risk note on #2174: without it the new epoch re-grows the ghost
        return {**report, 'status': 'fee_fix_missing', 'executed': False,
                'detail': 'the fill book still books crypto buys gross of a coin fee (#1919): a re-incept would bake the '
                          'next exit\'s fee coins into the new epoch'}
    if recorded and recorded != venue:
        return {**report, 'status': 'venue_mismatch', 'executed': False,
                'detail': f'the journal trades crypto on {recorded}, not {venue}: a re-incept restarts the current venue only'}
    done = [r for r in journal.get('crypto_venue_switches') or [] if r.get('mode') == 'reincept' and r.get('to') == venue]
    if done:
        return {**report, 'status': 'already', 'executed': False,
                'detail': f"the fill books on {venue} were re-incepted at {done[-1].get('at')}: it runs once per venue"}
    fb = journal.get('fill_book') or {}
    books = fb.get('sleeves') or {}
    pending = sorted(c for c, o in (fb.get('pending') or {}).items() if o.get('kind') == 'crypto')
    if pending or open_orders:
        return {**report, 'status': 'open_order', 'executed': False,
                'detail': f"open orders: {', '.join(pending + sorted(open_orders))}; re-run once they are done"}
    names = sorted({e.name for e in live.passing() if live.is_crypto(e)} & set(books)
                   | {n for n, b in books.items() if b.get('kind') == 'crypto'})
    killed = journal.get('killed') or {}
    targets = fill_nav.targets(journal, 'crypto')
    new = {n: {} for n in names}
    for sym in sorted({s for n in names for s in books[n].get('qty') or {}} | set(account_qty)):
        claims = {n: max(float(books[n]['qty'].get(sym, 0.0)), 0.0) for n in names if sym in (books[n].get('qty') or {})}
        targeted = {n for n in claims if float((targets.get(n) or {}).get(sym) or 0.0) > 0}
        for n, q in _share(float(account_qty.get(sym, 0.0)), claims, targeted).items():
            if q > 1e-12:
                new[n][sym] = q
            if claims[n] - q > 1e-12:
                report['dropped'].setdefault(sym, {})[n] = claims[n] - q
    for n in names:
        report['sleeves'][n] = {'before': dict(books[n].get('qty') or {}), 'after': {} if n in killed else new[n],
                                'fill_nav_before': books[n].get('nav'), 'paused': bool(live.sleeve_pause(n, venue)),
                                'killed': n in killed}
    report['paused_reincepted'] = sorted(n for n in names if live.sleeve_pause(n, venue))  # named, never silent
    report['status'] = 'ok'
    if not execute:
        return report
    for n in names:
        book = books.pop(n)
        fb.setdefault('closed', []).append({**book, 'sleeve': n, 'venue': recorded or venue, 'closed_at': report['at'],
                                            'closed_by': 'switch_crypto_venue epoch --reincept'})
        if n not in killed:  # a killed sleeve stays without a book: the kill stays latched
            books[n] = {**fill_nav._new_book('crypto', book.get('capital'), None, report['at']), 'qty': new[n],
                        'epoch_start': 'model', 'epoch_reason': 'reincept', 'venue': venue}
    journal['crypto_venue'] = venue
    journal['crypto_venue_switches'] = (journal.get('crypto_venue_switches') or []) + [
        {'at': report['at'], 'mode': 'reincept', 'from': recorded or venue, 'to': venue, 'epochs': names,
         'paused_reincepted': report['paused_reincepted'], 'dropped': report['dropped'], 'account': report['account']}]
    log.warning('crypto fill books re-incepted on %s: %s; dropped %s', venue, ', '.join(names) or 'none', report['dropped'])
    return report


def _reincept(venue: str, execute: bool) -> tuple[dict, int]:
    """The CLI's re-incept: read the venue account (holdings, open orders), run ``reincept_fill_epoch`` on the journal,
    save on ``ok`` when executing, and append the report to ``REINCEPT_LOG``. A read that fails refuses, visibly."""
    from lab.trading.live import STATE_DIR, crypto_api
    busy = journal_busy() if execute else None
    if busy:
        return {'status': 'journal_busy', 'detail': busy, 'executed': False}, 3
    api = Alpaca() if venue == 'alpaca' else crypto_api(None, venue)
    if not api.configured:
        return {'status': 'not_configured', 'venue': venue, 'executed': False}, 2
    try:
        rows, _ = _read_positions(api)
        account = {_crypto_symbol(p['symbol']): float(p['qty']) for p in rows
                   if p.get('asset_class') == 'crypto' and float(p.get('qty') or 0.0) > 0}
        opened = [str(o.get('client_order_id') or o.get('id')) for o in api.get('/v2/orders?status=open&limit=500') or []
                  if o.get('asset_class') == 'crypto' or '/' in str(o.get('symbol') or '')]
    except Exception as e:  # never a re-incept from a partial read
        out, code = {'status': 'account_unreadable', 'venue': venue, 'executed': False,
                     'detail': f'{type(e).__name__}: {e}'[:200]}, 4
    else:
        journal = _journal()
        out = reincept_fill_epoch(journal, venue, account, opened, execute=execute)
        if execute and out.get('status') == 'ok':
            _save(journal)
        code = 0 if out.get('status') in ('ok', 'already') else 4
    with (STATE_DIR / REINCEPT_LOG).open('a') as f:
        f.write(json.dumps(out, default=str, sort_keys=True) + '\n')
    return out, code


def seed_equity(venue: str = 'bybit') -> dict:
    """Read the venue account once through the broker, so ``venue_own_equity.json`` holds today's equity and the daily-loss
    breaker has a prior close from the first session on the venue (otherwise it is disarmed for one day). Read-only."""
    from lab.trading.live import crypto_api
    broker = crypto_api(None, venue)
    if not broker.configured:
        return {'status': 'not_configured', 'venue': venue}
    account = broker.get('/v2/account')
    today = datetime.now(timezone.utc).date()
    armed = today.isoformat() if account['last_equity'] is not None else (today + timedelta(days=1)).isoformat()
    return {'status': 'ok', 'venue': venue, 'equity': account['equity'], 'last_equity': account['last_equity'],
            'breaker_armed_from': armed,
            'note': f'the daily-loss breaker has a prior close from the first crypto session on or after {armed} UTC'
                    + ('' if account['last_equity'] is not None else '; a session today runs with it disarmed')}


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lab.trading.switch_crypto_venue')
    ap.add_argument('command', choices=['flatten', 'seed-equity', 'epoch'])
    ap.add_argument('--to', help='epoch: the venue the crypto sleeves now trade on (CRYPTO_VENUE)')
    ap.add_argument('--execute', action='store_true', help='send the sells (default: plan only)')
    ap.add_argument('--reincept', action='store_true',
                    help='epoch: one-off, restart the fill books on the current venue from the account (books may hold coins)')
    ap.add_argument('--wait', type=float, default=60.0, help='seconds to wait for the fills to settle')
    a = ap.parse_args(argv)
    if a.command == 'seed-equity':
        print(json.dumps(seed_equity(), indent=1, default=str))
        return 0
    if a.command == 'epoch':
        if not a.to:
            ap.error('epoch needs --to <venue>')
        if a.reincept:
            out, code = _reincept(a.to.strip().lower(), a.execute)
            print(json.dumps(out, indent=1, default=str))
            return code
        busy = journal_busy() if a.execute else None
        if busy:
            print(json.dumps({'status': 'journal_busy', 'detail': busy, 'executed': False}))
            return 3
        journal = _journal()
        out = start_venue_epoch(journal, a.to, execute=a.execute)
        if a.execute and out.get('status') == 'ok':
            _save(journal)
        print(json.dumps(out, indent=1, default=str))
        return 0 if out.get('status') in ('ok', 'already') else 4
    api = Alpaca()
    if not api.configured:
        print(json.dumps({'status': 'not_configured', 'detail': 'set ALPACA_STRATEGY_KEY / ALPACA_STRATEGY_SECRET'}))
        return 2
    out = flatten_alpaca_crypto(api, _journal(), execute=a.execute, wait=a.wait, fence=restore_fence())
    print(json.dumps(out, indent=1, default=str))
    return 3 if out.get('status') == 'journal_busy' else 0


if __name__ == '__main__':
    raise SystemExit(main())
