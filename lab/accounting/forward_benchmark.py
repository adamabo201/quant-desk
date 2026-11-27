"""Display-only comparisons of durable Alpaca valuation epochs with their declared reference.

No research outcomes, broker/account reads, trading decisions or ledger writes. ``dated_points``,
``compare``, ``build`` and ``detail`` are pure projections. Only the background job's ``refresh``
reads files and reference market data; HTTP requests consume its published result.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import re
import tomllib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.paths import REPO as ROOT

EXPERIMENTS = ROOT / 'lab' / 'experiments'
LABEL = 'not risk-adjusted · declared benchmark · context, not a gate'
MATURITY_SESSIONS = 126
SLEEVE = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
REFERENCE = re.compile(r'[A-Z0-9][A-Z0-9.^-]{0,19}(?:/USD)?')
SCHEMA = 1


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def _day(value):
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec='seconds')


def declaration(name, directory=EXPERIMENTS):
    """Read only a committed TOML's declaration; never infer a comparator from an outcome."""
    if not isinstance(name, str) or not SLEEVE.fullmatch(name):
        return {'symbol': None, 'error': 'invalid sleeve name'}
    try:
        raw = (Path(directory) / f'{name}.toml').read_bytes()
        spec = tomllib.loads(raw.decode('utf-8'))
        symbol = spec.get('benchmark')
        symbol = symbol if isinstance(symbol, str) and REFERENCE.fullmatch(symbol) else None
        return {'symbol': symbol, 'file_sha256': hashlib.sha256(raw).hexdigest(),
                'file': f'lab/experiments/{name}.toml',
                'error': None if symbol and symbol != 'EW' else 'no supported declared reference series'}
    except (OSError, UnicodeError, ValueError) as exc:
        return {'symbol': None, 'error': f'declaration unreadable ({type(exc).__name__})'}


def dated_points(records):
    """Latest (sleeve, inception, config.hash) epoch, deduped by valuation date, never ``at``.

    Append order breaks same-date ties, as the durable ledger does. An undated/skipped record
    stays an explicit gap in coverage; its processing timestamp must never become a price date.
    No truncation: unlike history(), this projection retains the full epoch.
    """
    epochs, latest, books = {}, {}, {}
    for record in records:
        if not isinstance(record, dict):
            continue
        name = record.get('sleeve')
        if not isinstance(name, str) or not SLEEVE.fullmatch(name) or name == 'ai-ideas':
            continue
        inception = record.get('inception')
        config = record.get('config') if isinstance(record.get('config'), dict) else {}
        # Config changes partition the comparison, not the fill book. A seeded holding or an
        # estimated fee remains an input of its compounded NAV until the book's inception changes.
        book = books.setdefault((name, inception), {'inception_known': False, 'seeded': False, 'estimated_fees': False})
        if record.get('status') == 'inception' and inception:
            reason = str(record.get('reason') or '')
            book['inception_known'] |= reason.startswith(('seeded', 'new sleeve, starts flat'))
            book['seeded'] |= reason.startswith('seeded')
        book['estimated_fees'] |= any(str(b).startswith('schedule') for b in record.get('fee_basis') or [])
        key = (name, inception, config.get('hash'))
        epoch = epochs.setdefault(key, {'sleeve': name, 'inception': inception,
            'config_hash': config.get('hash'), 'points': {}, 'undated': 0,
            'inception_date': None,
            'ended': None, 'last_record_at': None})
        latest[name] = key
        epoch['last_record_at'] = record.get('at')
        if record.get('status') == 'inception':
            epoch['inception_date'] = _day(record.get('date'))
        # The ledger currently records kill/epoch_closed. A future explicitly tagged migration
        # can end this record too; an old timestamp or a missing row is never migration evidence.
        if record.get('killed') or record.get('epoch_closed'):
            epoch['ended'] = 'killed' if record.get('killed') else 'epoch closed'
        if record.get('venue') not in (None, 'alpaca'):
            epoch['ended'] = 'Alpaca record ended at venue change'
            continue
        day, session = _day(record.get('date')), record.get('session')
        if not day or session not in ('open', 'close', 'crypto'):
            epoch['undated'] += 1
            continue
        basis = record.get('marks_basis')  # #778; absent on records from before it
        epoch['points'][day] = {'date': day, 'session': session,
            'fill': _number(record.get('fill_nav')) if record.get('status') != 'unavailable' else None,
            'model': _number(record.get('model_nav')), 'at': record.get('at'),
            'status': record.get('status'), 'expired_orders': bool(record.get('expired_orders')),
            'capital_flow': _number(record.get('capital_flow')), 'reason': record.get('reason'),
            'receipted': isinstance(basis, dict) and basis.get('status') == 'receipted'}
    return {name: {**epochs[key], **books[(name, key[1])],
                  'points': [p for _, p in sorted(epochs[key]['points'].items())]}
            for name, key in latest.items()}


def sessions(start, end, crypto):
    """Exact expected observation dates, inclusive; unknown NYSE calendars fail closed."""
    from lab.desk import regime
    if not start or not end or start > end:
        return []
    out, day, stop = [], date.fromisoformat(start), date.fromisoformat(end)
    while day <= stop:
        if not crypto and not regime._covered(day):
            raise ValueError('NYSE calendar does not cover valuation dates')
        if crypto or regime._trading_day(day):
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def _empty_leg(reason, basis):
    return {'state': 'unavailable', 'reason': reason, 'basis': basis,
            'start': None, 'end': None, 'sleeve_return': None, 'reference_return': None,
            'difference_pp': None, 'matched': 0, 'expected': 0, 'gaps': 0,
            'inception_covered': False, 'maturity': 'early', 'receipts': {'receipted': 0, 'records': 0}}


def compare(epoch, reference, leg, through):
    """NAV ratios over this leg's own matched anchors, without interpolation or imputation.

    A partial span is explicitly dated. BENCH311: no existing epoch has whole-span mark receipts,
    so the reference is context only. ``receipts`` counts the span's dated records whose marks carry a
    receipted basis (#778); it is coverage only and never enables ``basis_check`` or ``difference_pp``,
    which need whole-span coverage and their own review.
    """
    basis_reasons = (['model target holdings'] if leg == 'model' else
                     (['seeded holdings from the same fill-book inception'] if epoch['seeded'] else []) +
                     (['estimated fees in the same fill-book inception'] if epoch['estimated_fees'] else []) +
                     (['book inception provenance unavailable'] if not epoch['inception_known'] else []))
    basis = 'modelled' if basis_reasons else 'broker-confirmed'
    out = _empty_leg('no matched valuation anchors', basis)
    out['basis_reason'] = '; '.join(basis_reasons) or None
    crypto = any(p['session'] == 'crypto' for p in epoch['points'])
    points = [p for p in epoch['points'] if p['date'] <= through and (p['session'] == 'crypto') == crypto]
    if reference.get('error') or not reference.get('prices'):
        return out | {'reason': reference.get('error') or 'reference series missing'}
    if not points or not epoch.get('inception') or not epoch.get('config_hash'):
        return out | {'reason': 'dated valuation epoch identity missing'}
    prices = reference['prices']
    matched = [p for p in points if p[leg] is not None and p[leg] >= 0 and
               (_number(prices.get(p['date'])) or 0) > 0]
    if len(matched) < 2 or matched[0][leg] <= 0:
        return out | {'reason': 'fewer than two usable matched anchors', 'matched': len(matched)}
    start, end = matched[0], matched[-1]
    expected = sessions(points[0]['date'], points[-1]['date'], crypto)
    observed = {p['date'] for p in matched}
    gaps = len(set(expected) - observed) + epoch['undated']
    inception_covered = start['date'] == epoch.get('inception_date')
    reasons = []
    if not inception_covered:
        reasons.append('epoch inception anchor unavailable; shown span starts later')
    if gaps:
        reasons.append('missing or unavailable valuation/reference sessions')
    if leg == 'fill' and any(p['expired_orders'] for p in points if start['date'] <= p['date'] <= end['date']):
        reasons.append('expired orders in comparison span')
    if reference.get('feed') == 'iex':
        reasons.append('IEX-only reference, not consolidated SIP')
    if reference.get('quote_currency') == 'USDT':
        reasons.append('USDT reference versus USD sleeve, no FX normalization')
    reasons.append('same-date reference context; sleeve mark adjustment basis unverified')
    sleeve_return, reference_return = end[leg] / start[leg] - 1, prices[end['date']] / prices[start['date']] - 1
    span = [p for p in points if start['date'] <= p['date'] <= end['date']]
    return {**out, 'state': 'ended' if epoch.get('ended') else 'partial' if reasons else 'complete',
            'reason': '; '.join(filter(None, [epoch.get('ended'), *reasons])) or None,
            'start': start['date'], 'end': end['date'], 'sleeve_return': round(sleeve_return, 8),
            'reference_return': round(reference_return, 8),
            'difference_pp': None,
            'matched': len(matched), 'expected': len(expected), 'gaps': gaps,
            'inception_covered': inception_covered,
            'maturity': 'early' if len(matched) < MATURITY_SESSIONS else 'established',
            'receipts': {'receipted': sum(bool(p.get('receipted')) for p in span), 'records': len(span)}}


def build(records, declarations, references, now, through):
    """One immutable job value: skinny per-sleeve summaries plus full epoch columnar detail."""
    from lab.desk.alphas import fact_meta
    result = {'schema': SCHEMA, 'as_of': _iso(now), 'through': dict(through), 'sleeves': {}, 'details': {}}
    for name, epoch in dated_points(records).items():
        declared = declarations.get(name) or {'symbol': None, 'error': 'declaration missing'}
        symbol = declared.get('symbol')
        reference = references.get(symbol) or {'prices': {}, 'error': 'declared reference series missing'}
        if declared.get('error'):
            reference = {'prices': {}, 'error': declared['error']}
        crypto = any(p['session'] == 'crypto' for p in epoch['points'])
        cutoff = through['crypto' if crypto else 'stocks']
        fill = compare(epoch, reference, 'fill', cutoff)
        model = compare(epoch, reference, 'model', cutoff)
        for leg, result_leg in (('fill', fill), ('model', model)):
            result_leg['label'] = (f"recorded {leg} return: marks from the trader's marking path; dividends not credited; "
                                   'ex-date drops booked at the open run')
        dated = [p for p in epoch['points'] if p['date'] <= cutoff]
        meta = fact_meta([[p['date'] + 'T00:00:00+00:00', 1] for p in dated],
                         'valuations.jsonl + declared reference', fill['basis'], now,
                         missing=fill['reason'])
        if reference.get('error'):
            meta = {**meta, 'status': reference.get('status', 'missing'), 'reason': reference['error']}
        elif dated and reference.get('source_last') and reference['source_last'] < dated[-1]['date']:
            meta = {**meta, 'status': 'stale', 'reason': 'reference source has not reached the latest valuation date'}
        if meta['status'] != 'ok' and not epoch.get('ended'):
            for value in (fill, model):
                value.update(sleeve_return=None, reference_return=None, difference_pp=None,
                             state='unavailable', reason=meta.get('reason'))
        anchors_match = (fill['start'], fill['end']) == (model['start'], model['end'])
        same_span = (round(100 * (fill['sleeve_return'] - model['sleeve_return']), 6)
                     if anchors_match and fill['sleeve_return'] is not None and model['sleeve_return'] is not None else None)
        summary = {'schema': SCHEMA, 'declared': declared, 'label': LABEL, 'basis_check': 'unverified',
            'epoch': {'inception': epoch['inception'], 'config_hash': epoch['config_hash']},
            'reference': {'label': 'reference context', **{k: v for k, v in reference.items() if k not in ('prices', 'secondary')}},
            'fill': fill, 'model': model, 'fill_minus_model_pp': same_span, 'meta': meta}
        if reference.get('secondary'):
            secondary = reference['secondary']
            summary['secondary'] = {'label': 'reference context', **{k: v for k, v in secondary.items() if k != 'prices'}}
            summary['secondary']['return'] = (round(secondary['prices'][fill['end']] / secondary['prices'][fill['start']] - 1, 8)
                if fill['sleeve_return'] is not None and not secondary.get('error') and fill['start'] in secondary.get('prices', {})
                and fill['end'] in secondary.get('prices', {}) else None)
        result['sleeves'][name] = summary
        result['details'][name] = {'columns': ['date', 'session', 'fill_nav', 'model_nav', 'reference_close', 'status', 'capital_flow'],
            'rows': [[p['date'], p['session'], p['fill'], p['model'], reference.get('prices', {}).get(p['date']),
                      p['status'], p['capital_flow']] for p in dated],
            'undated_records': epoch['undated'], 'truncated': False}
    return result


def view(job, now=None):
    """Publish outcome provenance separately from fact metadata; failed jobs lose all figures."""
    job = job or {}
    restored = job.get('restored') if isinstance(job.get('restored'), dict) else {}
    state = ('failed' if job.get('error') else 'restored' if restored else 'current' if job.get('value') is not None else None)
    provenance = {'status': state, 'ok_at': job.get('ok_at') or restored.get('ok_at')}
    value = job.get('value') if isinstance(job.get('value'), dict) else {}
    if state in ('failed', None):
        reason = 'benchmark job failed' if state else 'benchmark job has not run'
        default = {'job': provenance, 'label': LABEL, 'basis_check': 'unverified', 'meta': {'status': 'failed' if state else 'missing',
            'reason': reason, 'source': 'forward_benchmark job', 'basis': None, 'env': 'paper', 'as_of': None},
            'fill': _empty_leg(reason, None), 'model': _empty_leg(reason, None), 'fill_minus_model_pp': None}
        return {'_default': default, **{name: default for name in value.get('sleeves', {})}}
    summaries = {name: {**summary, 'job': provenance} for name, summary in value.get('sleeves', {}).items()}
    # A wedged scheduler cannot keep a cached successful view fresh indefinitely. A deterministic
    # stale transition changes the ETag once, not on every request; the original as_of stays intact.
    if now and provenance['ok_at']:
        try:
            age = (now - datetime.fromisoformat(provenance['ok_at'].replace('Z', '+00:00'))).total_seconds()
        except (ValueError, TypeError):
            age = float('inf')
        if age > 7200:
            for name, summary in summaries.items():
                summaries[name] = {**summary, 'meta': {**summary['meta'], 'status': 'stale',
                    'reason': 'benchmark job has no successful read within two hours'},
                    'fill': _empty_leg('benchmark job stale', summary['fill']['basis']),
                    'model': _empty_leg('benchmark job stale', summary['model']['basis']), 'fill_minus_model_pp': None}
                if summary.get('secondary'):
                    summaries[name]['secondary'] = {**summary['secondary'], 'return': None}
    return summaries


def detail(job, name, now=None):
    """Stable full-epoch detail from JOBS only, with no request-time stamp or disk reads."""
    summaries = view(job, now)
    summary = summaries.get(name, summaries.get('_default'))
    if summary is None:
        return None
    value = (job or {}).get('value') or {}
    data = ((value.get('details') or {}).get(name) or {}) if summary['job']['status'] in ('current', 'restored') and summary['meta']['status'] == 'ok' else {}
    return {'kind': 'forward_benchmark', 'sleeve': name, 'summary': summary,
            'series': data or {'columns': [], 'rows': [], 'truncated': False}}


def cached_reference(symbol, cache_dir, now, through):
    """One immutable parquet read with its matching source receipt; no cache refresh or write."""
    import pandas as pd
    from lab.data import receipts as data_receipts
    path = Path(cache_dir) / (symbol.replace('/', '-') + '.parquet')
    try:
        raw = path.read_bytes()
        frame = pd.read_parquet(io.BytesIO(raw))
        file_sha = hashlib.sha256(raw).hexdigest()
        # The recorder's index hashes canonical decoded values, not the parquet container.
        # Decode the one immutable byte read, so a concurrent cache rewrite cannot split the
        # values, their fingerprint and the provenance we serve.
        sha = data_receipts.frame_sha256(frame)
        receipts = Path(cache_dir) / 'receipts'
        provenance = data_receipts._cache_provenance(receipts, path.name, sha)
        if provenance.get('status') == 'receipt' and not data_receipts.in_log(receipts, provenance['receipt']):
            provenance.update(status='receipt_rotated', reason='the receipt is no longer retained; only the index entry remains')
        source = provenance.get('source') or {}
        key = source.get('key')
        crypto = symbol.endswith('/USD')
        allowed = ('binance', 'alpaca-crypto') if crypto else ('yahoo', 'alpaca-sip', 'alpaca-iex')
        quote = source.get('quote_currency')
        if provenance.get('status') not in ('receipt', 'receipt_rotated') or key not in allowed or quote not in (('USD', 'USDT') if crypto else ('USD',)):
            return {'prices': {}, 'error': 'cache adjustment/quote provenance unverified', 'status': 'missing',
                    'cache_sha256': sha, 'file_sha256': file_sha}
        cutoff = through['crypto' if crypto else 'stocks']
        prices = {}
        for stamp, close in frame['close'].items():
            day, price = stamp.date().isoformat(), _number(close)
            if day <= cutoff and price is not None and price > 0:
                prices[day] = price
        return {'prices': prices, 'provider': source.get('provider'), 'feed': source.get('feed'),
            'quote_currency': quote,
            'basis': 'price return' if crypto else 'adjusted total-return proxy',
            'adjustment': 'none' if crypto else 'split and dividend', 'cost_basis': 'gross, no trading costs',
            'cache_sha256': sha, 'file_sha256': file_sha, 'receipt': provenance.get('receipt'),
            'receipt_status': provenance['status'], 'provenance_reason': provenance.get('reason'),
            'retrieved_at': provenance.get('retrieved_at'),
            'read_at': _iso(now), 'through': cutoff, 'source_last': max(prices, default=None)}
    except FileNotFoundError:
        return {'prices': {}, 'error': 'declared reference cache missing', 'status': 'missing'}
    except Exception as exc:
        return {'prices': {}, 'error': f'reference cache unreadable ({type(exc).__name__})', 'status': 'failed'}


def price_reference(symbol, start, now, headers, fetch=None):
    """Bounded SIP split-only daily close read since seven days before epoch inception."""
    from lab.desk import risk
    through = risk.sessions_through(now)['stocks']
    end = now - risk.SIP_DELAY
    source = {'prices': {}, 'provider': 'alpaca', 'feed': None, 'adjustment': 'split', 'quote_currency': 'USD',
        'basis': 'price return', 'cost_basis': 'gross, no trading costs', 'read_at': _iso(now),
        'retrieved_at': _iso(now), 'through': through, 'request_start': start, 'request_end': _iso(end)}
    if not headers:
        return {**source, 'error': 'Alpaca market-data credentials not configured', 'status': 'missing'}
    for feed in ('sip', 'iex'):
        query = {'symbols': symbol, 'timeframe': '1Day', 'start': start, 'end': _iso(end),
                 'adjustment': 'split', 'feed': feed, 'limit': 10000}
        try:
            rows = risk._pages(f'{risk.ALPACA_DATA}/v2/stocks/bars', query, headers, fetch or risk._get).get(symbol, [])
            prices = {str(r['t'])[:10]: float(r['c']) for r in risk.completed(rows, through)
                      if _day(str(r.get('t'))[:10]) and (_number(r.get('c')) or 0) > 0}
            if not prices:
                raise ValueError('no completed reference bars')
            return {**source, 'prices': prices, 'feed': feed, 'source_last': max(prices)}
        except Exception as exc:
            source[f'{feed}_error'] = type(exc).__name__
    return {**source, 'error': 'reference market-data read failed', 'status': 'failed'}


def refresh(*, state_dir=None, experiments_dir=EXPERIMENTS, cache_dir=None, now=None, headers=None, fetch=None):
    """Background-only file/market-data adapter. Never calls data.bars/panel or an account API."""
    from lab.trading import safety
    from lab.accounting import fill_nav
    from lab.desk import risk
    now = now or datetime.now(timezone.utc)
    state_dir = Path(state_dir or os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'lab-live'))
    cache_dir = Path(cache_dir or os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache'))
    records = fill_nav.read(state_dir)
    epochs = dated_points(records)
    declarations = {name: declaration(name, experiments_dir) for name in epochs}
    through, references = risk.sessions_through(now), {}
    for symbol in sorted({d['symbol'] for d in declarations.values() if d.get('symbol') and not d.get('error')}):
        cached = cached_reference(symbol, cache_dir, now, through)
        if symbol.endswith('/USD'):
            references[symbol] = cached  # crypto: the receipted cache is the only reference
            continue
        starts = [p['date'] for name, e in epochs.items() if declarations[name].get('symbol') == symbol for p in e['points']]
        starts += [str(e['inception'])[:10] for name, e in epochs.items() if declarations[name].get('symbol') == symbol
                   and _day(str(e.get('inception'))[:10])]
        if not starts:
            continue
        start = (date.fromisoformat(min(starts)) - timedelta(days=7)).isoformat() + 'T00:00:00Z'
        # The SIP (IEX fallback) split-only price return is the comparator whatever the cache holds. The cached
        # adjusted total-return proxy rides beside it only from a good read; a missing or unreceipted cache keeps
        # its own error and status there and never withholds the comparator (deploy review 2026-10-09-0836).
        reference = price_reference(symbol, start, now, safety.market_data_headers() if headers is None else headers, fetch)
        reference['secondary'] = cached if not cached.get('error') else {
            'basis': 'adjusted total-return proxy', 'adjustment': 'split and dividend', **cached, 'prices': {}}
        references[symbol] = reference
    return build(records, declarations, references, now, through)
