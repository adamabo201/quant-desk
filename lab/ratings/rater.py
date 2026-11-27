"""The rating step shared by the PC rater (ops/pc/ratings_local.py, Ollama) and the production fallback
(ops/jobs/ratings_fallback.py, Claude, one name or a Message Batch) (#2478): one prompt, one fact sheet, one check.

``sheet_for`` builds a name's fact sheet (``lab.ratings.factsheet``), ``prompt`` writes the user message (the facts
first, the Street block last, so the model forms its own view before it reads the banks'), and ``finish`` turns the
model's answer into a validated rating (``lab.ratings.schema.validate`` with the sheet's ids) with its provenance.
``PROMPT_VERSION`` hashes ``SYSTEM`` and the grammar, so a changed prompt is a new version in the record.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from typing import Callable

from lab.ratings import crypto, factsheet, schema

SYSTEM = """You are the equity analyst of Quant Desk, a paper-trading research desk. You rate one name for the next
12 months: OW (overweight: you expect it to beat its benchmark), N (neutral) or UW (underweight: you expect it to lag).
You read only the fact sheet below. Every claim you make cites the id of the fact it rests on in `refs`; never state
a number that is not on the sheet, and never type a price: `target_pct` is your 12-month total return guess in percent.
An OW needs a target of at least +5, an UW one of at most -5. `conviction` runs from 0.1 (a weak lean) to 1.
Form your own view from the price and news facts first. Only then read the Street block, and say in `street_stance`
whether you agree with the banks' majority, with the reason; disagreeing is fine when the facts say so. Use
`no-coverage` when the sheet has no Street call. Keep `thesis` to three sentences and `bear_case` to two; name at most
three dated or datable `catalysts`. This is a model view for paper trading, not advice."""
PROMPT_VERSION = hashlib.sha256((SYSTEM + json.dumps(schema.GRAMMAR, sort_keys=True)).encode()).hexdigest()[:10]


def sheet_for(row: dict, asof: date, bars: Callable, headlines: list[dict], calls: list[dict],
              dates: dict[str, dict]) -> dict:
    """The fact sheet of one universe row (a stock) or coin (``{'symbol': 'ETH/USD', 'asset': 'crypto'}``)."""
    symbol = row['symbol']
    if symbol in crypto.SYMBOLS:
        sheet = factsheet.build(symbol, bars(symbol), bars(crypto.BENCHMARK), asof, bench_name='btc', periods=365,
                                name=symbol.split('/')[0], headlines=headlines, calls=calls)
    else:
        sector_etf = row.get('sector_etf') or 'SPY'
        when = dates.get(symbol, {})
        sheet = factsheet.build(symbol, bars(symbol), bars('SPY'), asof, name=row.get('name', ''),
                                sector=row.get('sector', ''), headlines=headlines, calls=calls,
                                sector_bars=None if sector_etf == 'SPY' else bars(sector_etf),
                                next_earnings=when.get('next'))
        if when.get('last'):
            sheet['facts'].append({'id': 'cal.last_earnings', 'label': 'last earnings date', 'value': when['last']})
    return sheet


def prompt(sheet: dict) -> str:
    """The user message: the facts, the Street block last."""
    own = [f for f in sheet['facts'] if not f['id'].startswith('street.')]
    banks = [f for f in sheet['facts'] if f['id'].startswith('street.')]
    line = lambda f: f'- {f["id"]}: {f["label"]} = {json.dumps(f["value"])}'  # noqa: E731
    head = f'{sheet["symbol"]} ({sheet["name"] or sheet["symbol"]}; {sheet["sector"] or "no sector"}), facts as of ' \
           f'{sheet["asof"]}, benchmark {sheet["bench"].upper()}. Returns and volatility are fractions (0.05 = 5%).'
    return '\n'.join([head, '', 'Facts:', *map(line, own), '',
                      'Street block (read it after you have formed your own view):', *map(line, banks)])


def street_summary(sheet: dict, calls: list[dict]) -> dict:
    counts = next(f['value'] for f in sheet['facts'] if f['id'] == 'street.consensus')
    mine = sorted((c for c in calls if c['symbol'] == sheet['symbol'] and c['firm'] and c['at'][:10] <= sheet['asof']),
                  key=lambda c: c['at'])
    newest = mine[-1] if mine else None
    return {'counts': counts, 'newest': None if newest is None else
            {'firm': newest['firm'], 'to': newest['to'], 'at': newest['at']}}


def grammar_for(sheet: dict) -> dict:
    """``schema.GRAMMAR`` with ``refs`` limited to this sheet's fact ids, so the model cannot cite one it made up or
    copy the prompt's list marker into an id (qwen3 wrote "- px.ret_12m" on 2026-11-13)."""
    grammar = json.loads(json.dumps(schema.GRAMMAR))
    grammar['properties']['refs']['items'] = {'type': 'string', 'enum': sorted(factsheet.ids(sheet))}
    return grammar


def finish(text: str, sheet: dict, model: str, calls: list[dict], now: datetime) -> dict:
    """The model's answer ``text`` for ``sheet`` as a validated, stamped rating; raises ``schema.Refused`` (or
    ``ValueError`` for text that is not JSON)."""
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise schema.Refused('a rating is a JSON object')
    doc.update({'symbol': sheet['symbol'], 'asset': 'crypto' if sheet['symbol'] in crypto.SYMBOLS else 'stock',
                'asof': sheet['asof'], 'at': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'model': model,
                'prompt_version': PROMPT_VERSION,
                'sheet_sha': hashlib.sha256(factsheet.render(sheet).encode()).hexdigest(),
                'street': street_summary(sheet, calls)})
    return schema.validate(doc, factsheet.ids(sheet))
