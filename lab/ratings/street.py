"""The Street's view (#2478), free: bank rating calls parsed from the headlines the desk already reads.

``changes(headlines)`` turns Benzinga-style headlines ("Citigroup Upgrades Microsoft to Buy, Raises Price Target to
$272") into one call per symbol: the firm, the old and new rating words, the Buy / Hold / Sell bucket and the action
(upgrade, downgrade, initiate, assume, maintain, change). It reuses ``lab.desk.intel.RATING_CHANGE`` and
``RATING_KEPT``, so the news page and this book agree on what a rating change is; a maintained or reiterated rating
counts as a kept call. Coverage is partial: only calls written in a headline are seen, so every consensus says
``coverage: headlines``.

``consensus(calls, symbol, asof)`` is the newest call per firm within the last 12 months.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Iterable

from lab.desk.intel import RATING, RATING_CHANGE, RATING_KEPT

BUCKETS = {'buy': 'Buy', 'strong buy': 'Buy', 'outperform': 'Buy', 'overweight': 'Buy', 'accumulate': 'Buy',
           'hold': 'Hold', 'neutral': 'Hold', 'equal weight': 'Hold', 'market perform': 'Hold',
           'sector perform': 'Hold', 'peer perform': 'Hold',
           'sell': 'Sell', 'underweight': 'Sell', 'underperform': 'Sell'}
ACTIONS = (('upgrade', r'\bupgrad'), ('downgrade', r'\bdowngrad'), ('assume', r'\bassum'),
           ('maintain', r'\b(maintain|reiterat)'))
# "<Firm> Initiates Coverage On <Name> With Buy Rating": not a change, so RATING_CHANGE does not match it
INITIATE = r'\binitiat\w*\s+(coverage\s+)?(on\s+)?.*?\bwith (an? )?' + RATING + r'(\s+rating)?\b'
VERB = r'\b(upgrad|downgrad|maintain|reiterat|initiat|assum|rais|lift|mov|boost|bump|cut|lower)\w*\b'
WINDOW = timedelta(days=365)
_LEAD = re.compile(r'^\s*(update|hearing|rumor|breaking)\s*:?\s*', re.I)


def _word(raw: str) -> str:
    return re.sub(r'[- ]+', ' ', raw.lower()).strip()


def _firm(headline: str) -> str:
    """The firm: the words before the rating verb ("Goldman Sachs Upgrades ..."), else after a closing "at <Firm>"
    ("Tesla Upgraded to Buy From Neutral at Goldman"); '' when neither names one."""
    text = _LEAD.sub('', headline)
    found = re.search(r'\bat ([A-Z][\w.&\' ]+?)\s*$', text)
    if found and re.search(r'\b(upgraded|downgraded|initiated|reiterated|maintained)\b', text, re.I):
        return found.group(1).strip()
    if re.search(r'\b(upgraded|downgraded|raised|cut|lowered) to\b', text, re.I):
        return ''  # passive ("Intel Upgraded To Buy"): the lead is the company, and no firm is named
    lead = re.split(VERB, text, maxsplit=1, flags=re.I)[0].strip(' ,:-')
    return lead if lead and len(lead.split()) <= 5 and lead[0].isupper() and not re.search(r'\d%', lead) else ''


def parse(headline: str) -> dict | None:
    """``{firm, action, from, to, bucket}`` for one rating-call headline, else None ("Stocks to Buy Now",
    "Time To Buy The Dip?", order imbalances and price-target-only notes are not calls)."""
    low = headline.lower()
    to = frm = None
    action = None
    change = re.search(RATING_CHANGE, low)
    initiate = re.search(INITIATE, low)
    kept = re.search(RATING_KEPT, low)
    if change:
        pair = (re.search(r'\bfrom ' + RATING + r'\s*to ' + RATING, low)
                or re.search(r'\bto ' + RATING + r'\s*from ' + RATING, low))
        if pair and pair.group(0).startswith('from'):
            frm, to = pair.group(1), pair.group(3)
        elif pair:
            to, frm = pair.group(1), pair.group(3)
        else:
            to = re.findall(r'\bto ' + RATING, low[change.start():])[0][0]
        action = next((name for name, verb in ACTIONS if re.search(verb, low)), 'change')
    elif initiate:
        to, action = initiate.group(4), 'initiate'
    elif kept:
        to, action = kept.group(3), 'maintain'
    if to is None:
        return None
    to, frm = _word(to), _word(frm) if frm else None
    return {'firm': _firm(headline), 'action': action, 'from': frm, 'to': to, 'bucket': BUCKETS[to]}


def changes(headlines: Iterable[dict]) -> list[dict]:
    """One call per (headline, symbol): ``{symbol, firm, action, from, to, bucket, at, source_id}``. A headline is
    ``{id, at, headline, symbols}`` (the desk's ``headlines`` rows, ``symbols`` a list or its JSON); one that names no
    symbol is skipped, since the call cannot be placed. Sorted by time, then symbol."""
    import json
    out = []
    for item in headlines:
        call = parse(item.get('headline') or '')
        symbols = item.get('symbols') or []
        if isinstance(symbols, str):
            symbols = json.loads(symbols)
        if call is None:
            continue
        for symbol in symbols:
            out.append({'symbol': symbol, **call, 'at': item['at'], 'source_id': str(item['id'])})
    return sorted(out, key=lambda c: (c['at'], c['symbol'], c['source_id']))


def _when(stamp: str) -> datetime:
    when = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def consensus(calls: Iterable[dict], symbol: str, asof: datetime) -> dict:
    """The newest call per firm on ``symbol`` published in the 12 months up to ``asof``: counts per bucket, the firms'
    calls (newest first) and ``coverage`` (always ``headlines``: calls never written in a headline are not seen). A
    call with no firm cannot be told apart from another bank's, so it is left out of the counts."""
    newest: dict[str, dict] = {}
    for call in calls:
        if call['symbol'] != symbol or not call['firm']:
            continue
        when = _when(call['at'])
        if not asof - WINDOW <= when <= asof:
            continue
        firm = call['firm'].lower()
        if firm not in newest or _when(newest[firm]['at']) <= when:
            newest[firm] = call
    counts = {'Buy': 0, 'Hold': 0, 'Sell': 0}
    for call in newest.values():
        counts[call['bucket']] += 1
    firms = sorted(newest.values(), key=lambda c: (c['at'], c['firm']), reverse=True)
    return {'symbol': symbol, 'counts': counts, 'firms': len(firms), 'calls': firms, 'coverage': 'headlines'}
