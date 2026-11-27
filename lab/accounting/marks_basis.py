"""The price basis of a sleeve's marks, receipted on its valuation record (#778; contract #775 BENCH310/BENCH311).

Why. ``lab.trading.live`` marks a sleeve at ``last = prices['close'].ffill().iloc[-1]`` (``iloc[-1]`` in the crypto session) of
the panel ``lab.data.loaders`` has just loaded. The basis of that price depends on where the row came from: a Yahoo vintage is
split and dividend adjusted (``data._yahoo`` scales every row by its ``adjclose / close``), the Alpaca IEX fallback is
adjusted by Alpaca (``adjustment=all``, factors not returned), crypto spot klines are not adjusted, and the close
session overlays today's raw latest trade (``live._with_today``). An ``open`` run cuts the panel to the day before its
session, so on a held ETF's ex-dividend date the marked row carries that dividend's factor (below 1). The NAV step
``last_i / mark_{i-1}`` telescopes to a price return, except where such a mark is a span's anchor or the symbol leaves
the book there (the interior-rotation control, BENCH309/BENCH311). Before #778 no durable record said which basis a
mark had, so ``lab.accounting.forward_benchmark`` serves ``basis_check: 'unverified'``.

What. ``capture`` builds one valuation record's ``marks_basis`` (``fill_nav.value`` writes it as given)::

    {schema, status, reason, session, source, adjustment, vintage_at, factor_at_mark: {symbol: factor | null},
     held: {model: [...], fill: [...]},
     symbols: {symbol: {source, adjustment, row, vintage_at, receipt, status, reason}}}

* Symbols: the sleeve's universe plus every symbol either leg carried into this run (``held``: ``model`` the previous
  targets with a mark, as ``live.track_sleeve`` books them; ``fill`` the fill book's holdings and the trades settled
  since its last valuation). A symbol the sleeve exits at this run is among them, so a rotation out at a mark taken
  at an ex-date factor is visible: it has ``factor_at_mark`` below 1 here and is missing from the next record's
  ``held``.
* ``factor_at_mark[symbol]``: ``adjclose / close`` of the marked row in the receipted Yahoo vintage. It is null with
  a ``reason`` wherever no factor exists or none could be tied to the mark (crypto spot, the snapshot overlay, the
  IEX fallback, a raw page no longer retained, a mismatch). It is never set to 1.0 by assumption.
* Per symbol, ``status`` is ``receipted`` when the mark is tied to a source vintage whose basis is known, and checked.
  The vintage is the load the trader's own panel used: ``live`` passes the close frame ``data.panel`` returned
  (``loaded``), and ``data_receipts.loaded`` names the bars receipt behind each of its symbols (id, output hash,
  source, vintage, raw pages). The cache file's current index (``current/<cache>.json``) is never used to pick it: a
  refetch after the load can replace the index with a vintage whose price is equal by coincidence but whose source or
  factor is not the one that priced the mark (#784 QA). Only a fetched load can be receipted: a load served from the
  cache file (a cache hit or the stale-cache fallback, no fetch in that load) names its writer through the index,
  matched to the served frame by hash, which a writer of an identical frame with another factor or source can replace
  between the read and that match, so it is ``unverified`` (``cached load: ...``, null source, vintage and factor)
  until a writer is bound atomically to the read (#784 QA). Checks: the marked row is that panel's row; Yahoo, the
  loaded receipt's retained raw page reproduces the mark exactly as ``close x (adjclose / close)`` at the marked row;
  Binance or Alpaca crypto (unadjusted), the cache file is still the loaded frame (by hash) and holds the mark at that
  row; the snapshot overlay, the latest trade the trader overlaid equals the mark and has a valid, zoned trade time. Otherwise ``unverified`` (with the reason: among them, no loaded panel identity) or
  ``no_mark`` (no price for the symbol at this run). ``row`` is the panel row marked, ``vintage_at`` when the source
  answered (``retrieved_at`` of the loaded receipt, the trade time of a snapshot) and ``receipt`` the loaded receipt's
  id (``lab.data.receipts``).
* Top level: ``status`` is ``receipted`` when every symbol held or marked at this run is, ``partial`` when some are
  not, ``unavailable`` when nothing could be read (receipts off, or the capture failed: ``live._marks_basis`` records
  the reason). ``source`` and ``adjustment`` name the one source and adjustment of those symbols, or ``mixed``;
  ``vintage_at`` is the newest.

Display only. It reads the journal, the panels and the marks the trader already holds, the receipt identities
``data_receipts`` keeps in memory for the loaded panel, and lab.data.loaders's own files on disk (the retained raw page, the
cache parquet): no provider request, no write, no change to anything it is given.
"""
from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from lab.data import loaders as data, receipts as _rx

SCHEMA = 1
ADJUSTMENT = {'yahoo': 'split and dividend', 'alpaca-sip': 'split and dividend (provider-side)',
              'alpaca-iex': 'split and dividend (provider-side)', 'binance': 'none',
              'alpaca-crypto': 'none', 'snapshot': 'none'}
UNADJUSTED = ('binance', 'alpaca-crypto')


def capture(journal: dict, name: str, universe, session: str, close: pd.DataFrame, last: pd.Series,
            snaps: dict | None = None, cache: Path | None = None, loaded: pd.DataFrame | None = None) -> dict:
    """``marks_basis`` of one sleeve's valuation at this run (module doc). ``close``: the close panel the trader marked
    from (after its cut or overlay); ``last``: the marks; ``snaps``: the close session's snapshots; ``loaded``: the very
    close frame ``data.panel`` returned to the trader at this run (None: no symbol outside the snapshot overlay can be
    tied to a load, so none is receipted). Read-only."""
    held = _held(journal, name)
    out = {'schema': SCHEMA, 'status': 'unavailable', 'reason': None, 'session': session, 'source': None,
           'adjustment': None, 'vintage_at': None, 'factor_at_mark': {}, 'held': held, 'symbols': {}}
    if not _rx.enabled():
        return {**out, 'reason': 'source receipts are off (LAB_DATA_RECEIPTS=0)'}
    cache = Path(data.CACHE if cache is None else cache)
    identity = None if loaded is None else _rx.loaded(loaded)
    symbols = sorted(set(universe or []) | set(held['model']) | set(held['fill']))
    for s in symbols:
        try:
            entry = _symbol(s, session, close, last, snaps, cache, loaded, identity)
        except Exception as e:  # one symbol's read never costs the others theirs
            entry = _entry(None, None, None, None, 'unverified', f'receipt read failed ({type(e).__name__})')
        out['factor_at_mark'][s] = entry.pop('factor')
        out['symbols'][s] = entry
    relevant = [s for s in symbols if out['symbols'][s]['status'] != 'no_mark' or s in held['model'] or s in held['fill']]
    missing = [s for s in relevant if out['symbols'][s]['status'] != 'receipted']
    if not relevant:
        return {**out, 'reason': 'no marked symbol'}
    if len(missing) == len(relevant):
        out['status'], out['reason'] = 'partial', 'no mark has a receipted basis'
    elif missing:
        out['status'], out['reason'] = 'partial', f"{len(missing)} of {len(relevant)} marks without a receipted basis"
    else:
        out['status'] = 'receipted'
    sources = {out['symbols'][s]['source'] for s in relevant} - {None}
    adjustments = {out['symbols'][s]['adjustment'] for s in relevant} - {None}
    out['source'] = sources.pop() if len(sources) == 1 else 'mixed' if sources else None
    out['adjustment'] = adjustments.pop() if len(adjustments) == 1 else 'mixed' if adjustments else None
    out['vintage_at'] = _newest(out['symbols'][s]['vintage_at'] for s in relevant)
    return out


def _held(journal: dict, name: str) -> dict:
    """The symbols each leg carried into this run, read without changing the journal."""
    prev = (journal.get('sleeves') or {}).get(name) or {}
    marks = prev.get('marks') or {}
    holding = prev.get('notional') or prev.get('shares') or {}
    model = sorted(s for s, v in holding.items() if v and marks.get(s))
    book = ((journal.get('fill_book') or {}).get('sleeves') or {}).get(name) or {}
    fill = {s for s, q in (book.get('qty') or {}).items() if q}
    fill |= {t['symbol'] for t in book.get('trades') or [] if isinstance(t, dict) and t.get('symbol')}
    return {'model': model, 'fill': sorted(fill)}


def _entry(source, row, vintage_at, receipt, status, reason, factor=None) -> dict:
    return {'source': source, 'adjustment': ADJUSTMENT.get(source), 'row': row, 'vintage_at': vintage_at,
            'receipt': receipt, 'status': status, 'reason': reason, 'factor': factor}


def _finite(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _trade_time(t) -> str | None:
    """A snapshot trade's time as the source gave it, when it is a valid timestamp with a zone; else None."""
    if not isinstance(t, str):
        return None
    try:
        at = pd.Timestamp(t)
    except (TypeError, ValueError, OverflowError):
        return None
    return t if pd.notna(at) and at.tzinfo is not None else None


def _symbol(s: str, session: str, close: pd.DataFrame, last: pd.Series, snaps: dict | None, cache: Path,
            loaded: pd.DataFrame | None = None, identity: dict | None = None) -> dict:
    mark = _finite(last.get(s)) if s in last.index else None
    if mark is None or s not in close.columns:
        return _entry(None, None, None, None, 'no_mark', 'no mark at this run')
    when = close[s].last_valid_index()
    row = None if when is None else str(pd.Timestamp(when).date())
    if when is None or _finite(close.at[when, s]) != mark:
        return _entry(None, row, None, None, 'unverified', 'the marked row was not found in the panel')
    if session == 'close' and when == close.index[-1]:  # live._with_today's overlay of today's latest trade
        trade = ((snaps or {}).get(s) or {}).get('latestTrade') or {}
        if not trade:
            return _entry('snapshot', row, None, None, 'unverified', 'the snapshot overlay was not kept')
        at = _trade_time(trade.get('t'))
        if _finite(trade.get('p')) != mark:
            return _entry('snapshot', row, at, None, 'unverified', "the mark is not the snapshot's latest trade")
        if at is None:  # no observed time, no vintage: never receipted (#784 QA)
            return _entry('snapshot', row, None, None, 'unverified', 'snapshot trade has no valid time')
        return _entry('snapshot', row, at, None, 'receipted',
                      'snapshot overlay: a raw latest trade, no adjustment factor')
    # The load the trader's panel used for this symbol, never the cache file's current index (#784 QA).
    if identity is None:
        return _entry(None, row, None, None, 'unverified', 'the receipt of the loaded panel is not known')
    if s not in loaded.columns or when not in loaded.index or _finite(loaded.at[when, s]) != mark:
        return _entry(None, row, None, None, 'unverified', 'the marked row is not in the loaded panel')
    facts = identity['bars'].get(s)
    if not facts or not facts.get('receipt'):
        return _entry(None, row, None, None, 'unverified', 'the loaded frame has no source receipt')
    if facts.get('outcome') != 'fetched':  # served from the cache: its writer is matched by hash only (module doc)
        return _entry(None, row, None, facts['receipt'], 'unverified',
                      'cached load: the receipt cannot be bound to the writer atomically')
    source = facts.get('source')
    known = source if source in ADJUSTMENT else None
    at, receipt = facts.get('retrieved_at'), facts['receipt']
    root, file = cache / 'receipts', s.replace('/', '-').replace(':', '-') + '.parquet'  # data.bars's cache file
    if source == 'yahoo':
        pages = [{'sha256': p} for p in facts.get('pages') or []]
        inputs = _rx.adjustment_inputs(root, {'attempts': [{'ok': True, 'source': 'yahoo', 'pages': pages}]})
        if inputs is None:
            return _entry(known, row, at, receipt, 'unverified', "the receipt's raw page is no longer retained")
        day = pd.Timestamp(row)
        if day not in inputs.index:
            return _entry(known, row, at, receipt, 'unverified', 'the receipt has no row on the marked date')
        raw, factor = _finite(inputs.at[day, 'close']), _finite(inputs.at[day, 'factor'])
        if raw is None or factor is None or raw * factor != mark:  # data._yahoo: close x (adjclose / close)
            return _entry(known, row, at, receipt, 'unverified', "the mark is not this receipt's adjusted close")
        return _entry(known, row, at, receipt, 'receipted', None, factor)
    if source in ('alpaca-sip', 'alpaca-iex'):
        return _entry(known, row, at, receipt, 'unverified', 'provider-side adjustment: its factors are not returned')
    if source not in UNADJUSTED:
        return _entry(known, row, at, receipt, 'unverified', 'source unknown')
    frame = pd.read_parquet(cache / file)
    if _rx.frame_sha256(frame) != facts.get('output_sha256'):
        return _entry(known, row, at, receipt, 'unverified', 'the cache file is no longer the loaded frame')
    if _finite(frame['close'].get(pd.Timestamp(row))) != mark:
        return _entry(known, row, at, receipt, 'unverified', 'the mark is not the cached close')
    return _entry(known, row, at, receipt, 'receipted', 'unadjusted source: no adjustment factor')


def _newest(stamps) -> str | None:
    best = None
    for text in stamps:
        if not isinstance(text, str):
            continue
        try:
            t = pd.Timestamp(text)
            t = t.tz_localize('UTC') if t.tzinfo is None else t
        except (TypeError, ValueError):
            continue
        if pd.notna(t) and (best is None or t > best[0]):
            best = (t, text)
    return best[1] if best else None
