"""Where the desk's methods agree or disagree, per instrument: built from the desk payload alone, no AI and no I/O.

The desk runs several methods on the same names: the rule sleeves of the preview (each one's target is long, short or
out), the AI analyst (its open ideas, the ideas of its latest post with their own risk check, and its review of each
held position), and on Kalshi the forecast against the Kalshi mid and Polymarket. Each shows its own view on its own
page; this puts them side by side, so a reader (the owner, or the analyst on its next run) sees at a glance where they
line up and where they pull apart.

``build(desk)`` returns ``{rows, counts, basis}``. Each row is ``{venue, symbol, name, held, votes, status, text}``:

* ``votes``: ``[{method, kind, stance, detail}]``. ``kind`` is ``rule``, ``ai`` or ``market``. A directional
  ``stance`` is ``long``, ``short`` or ``flat`` (a sleeve that tracks the name and targets nothing, or an AI exit
  review). The rest say something without a direction: ``keep`` (an AI review that saw no reason to act: a
  non-objection, never counted as agreement), ``watch`` (an AI review that flags it), ``pass`` (an idea the analyst
  drafted and vetoed). A Kalshi row's votes are probabilities (``stance`` ``p``, with ``value``, and ``low``/``high``
  for the forecast's band).
* ``status``: ``agree`` (two or more directional votes, all on one side), ``split`` (some are in and some are flat, or a
  Kalshi market outside the forecast's band), ``opposed`` (one long and one short, or Kalshi and Polymarket agreeing
  against the forecast) or ``single`` (one method has a view). ``watch`` is set when an AI review flags the row.
* ``text``: one plain sentence a person reads without the rest of the desk.

A row is listed when some method takes a side on it, it is held, or the analyst said something about it beyond
``keep``. Rows run ``opposed``, ``split``, ``agree``, ``single``; held names first within each.
"""
from __future__ import annotations

import math

STATUSES = ('opposed', 'split', 'agree', 'single')
DIRECTIONAL = ('long', 'short', 'flat')
BASIS = ('Rule sleeves: the preview\'s targets (sign of the planned shares or notional). AI: open ideas, the latest '
         'post\'s ideas and vetoes, and position reviews (keep is a non-objection, not a vote). Kalshi: the forecast\'s '
         'band against the Kalshi mid and Polymarket. Deterministic, from this desk payload; no AI.')


def norm(symbol) -> str:
    """'BTC/USD' and 'BTCUSD' are one name."""
    return str(symbol or '').replace('/', '').upper()


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _plan(desk: dict) -> dict:
    plan = desk.get('plan')
    value = plan.get('value') if isinstance(plan, dict) else None
    return value if isinstance(value, dict) else {}


def _sleeve_votes(plan: dict) -> dict[str, list[dict]]:
    """``{symbol: [vote]}``: every rule sleeve of the preview (US and crypto), its target's sign on each name it tracks."""
    out: dict[str, list[dict]] = {}
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    for group in (plan.get('sleeves'), crypto.get('sleeves')):
        for name, s in (group or {}).items() if isinstance(group, dict) else ():
            if not isinstance(s, dict):
                continue
            sized = next((s[k] for k in ('shares', 'notional', 'weights') if isinstance(s.get(k), dict)), {})
            tracked = set(sized) | set(s.get('explain') or {})
            for sym in tracked:
                target = _num(sized.get(sym)) or 0.0
                stance = 'long' if target > 0 else 'short' if target < 0 else 'flat'
                detail = f"{s.get('tier') or 'rule'} sleeve" + ('' if stance != 'flat' else ', signal out')
                out.setdefault(norm(sym), []).append({'method': name, 'kind': 'rule', 'stance': stance, 'detail': detail})
    return out


def _held(desk: dict) -> dict[str, dict]:
    """``{symbol: {side, name}}`` of the Alpaca account's positions (every row of ``positions_index``)."""
    acc = desk.get('accounts') if isinstance(desk.get('accounts'), dict) else {}
    rows = acc.get('positions_index') if isinstance(acc.get('positions_index'), list) else acc.get('alpaca_positions') or []
    out = {}
    for p in rows:
        if not isinstance(p, dict) or not p.get('symbol'):
            continue
        qty = _num(p.get('qty'))
        side = p.get('side') if p.get('side') in ('long', 'short') else ('short' if qty is not None and qty < 0 else 'long')
        if qty == 0:
            continue
        out[norm(p['symbol'])] = {'side': side, 'name': p.get('name')}
    return out


def _ai_votes(desk: dict) -> dict[tuple[str, str], list[dict]]:
    """``{(venue, symbol): [vote]}`` of the analyst: open AI ideas, the latest ideas post, the latest reviews."""
    out: dict[tuple[str, str], list[dict]] = {}
    add = lambda venue, sym, vote: out.setdefault((venue, norm(sym)), []).append(vote)  # noqa: E731
    book = desk.get('ai_ideas') if isinstance(desk.get('ai_ideas'), dict) else {}
    opened = set()
    for i in (book.get('open') or []) + (book.get('pending') or []):
        if isinstance(i, dict) and i.get('symbol') and i.get('side') in ('long', 'short'):
            opened.add((norm(i['symbol']), i.get('id')))
            add('alpaca', i['symbol'], {'method': 'AI idea', 'kind': 'ai', 'stance': i['side'],
                                        'detail': f"{i.get('status') or 'open'} idea {i.get('id') or ''}".strip()})
    analyst = desk.get('analyst') if isinstance(desk.get('analyst'), dict) else {}
    ideas = analyst.get('ideas') if isinstance(analyst.get('ideas'), dict) else {}
    for i in (ideas.get('items') or []) + (ideas.get('vetoed') or []):  # the inbox stores vetoed ideas apart
        if not isinstance(i, dict) or i.get('venue') != 'alpaca' or not i.get('symbol'):
            continue
        verdict = (i.get('risk_check') or {}).get('verdict')
        if verdict == 'veto':
            add('alpaca', i['symbol'], {'method': 'AI analyst', 'kind': 'ai', 'stance': 'pass',
                                        'detail': f"drafted {i.get('side')}, vetoed: {(i.get('risk_check') or {}).get('reason') or ''}".strip()[:240]})
        elif (norm(i['symbol']), i.get('id')) not in opened and i.get('side') in ('long', 'short'):
            add('alpaca', i['symbol'], {'method': 'AI idea', 'kind': 'ai', 'stance': i['side'], 'detail': 'posted, not open'})
    reviews = analyst.get('reviews') if isinstance(analyst.get('reviews'), dict) else {}
    for r in reviews.get('items') or []:
        if not isinstance(r, dict) or not r.get('symbol') or r.get('verdict') not in ('keep', 'watch', 'exit'):
            continue
        venue = 'kalshi' if 'kalshi' in str(r.get('venue') or '') else 'alpaca' if r.get('venue') == 'alpaca' else str(r.get('venue') or '')
        stance = 'flat' if r['verdict'] == 'exit' else r['verdict']
        add(venue, r['symbol'], {'method': 'AI review', 'kind': 'ai', 'stance': stance, 'detail': str(r.get('why') or '')[:240]})
    return out


def status_of(votes: list[dict]) -> str:
    sides = [v['stance'] for v in votes if v['stance'] in DIRECTIONAL]
    if len(sides) < 2:
        return 'single'
    if 'long' in sides and 'short' in sides:
        return 'opposed'
    if 'flat' in sides and len(set(sides)) > 1:
        return 'split'
    return 'agree'


def _says(v: dict) -> str:
    stance = {'flat': 'out', 'pass': 'passed', 'keep': 'no objection'}.get(v['stance'], v['stance'])
    return f"{v['method']} {stance}"


def _text(status: str, votes: list[dict], held: str | None) -> str:
    views = ', '.join(_says(v) for v in votes)
    lead = {'opposed': 'Methods pull opposite ways', 'split': 'Methods split', 'agree': 'Methods agree',
            'single': 'One method has a view'}[status]
    return f"{lead}: {views}." + (f' We hold it {held}.' if held else '')


def _alpaca_rows(desk: dict) -> list[dict]:
    held = _held(desk)
    rules, ai = _sleeve_votes(_plan(desk)), _ai_votes(desk)
    symbols = set(held) | {s for s, vs in rules.items() if any(v['stance'] != 'flat' for v in vs)} \
        | {s for (venue, s), vs in ai.items() if venue == 'alpaca' and any(v['stance'] != 'keep' for v in vs)}
    rows = []
    for sym in sorted(symbols):
        votes = rules.get(sym, []) + ai.get(('alpaca', sym), [])
        if not votes:
            continue
        h = (held.get(sym) or {}).get('side')
        status = status_of(votes)
        rows.append({'venue': 'alpaca', 'symbol': sym, 'name': (held.get(sym) or {}).get('name'), 'held': h, 'votes': votes,
                     'status': status, 'watch': any(v['stance'] == 'watch' for v in votes), 'text': _text(status, votes, h)})
    return rows


def _kalshi_rows(desk: dict) -> list[dict]:
    from lab.predmarkets.forecast_review import CONSENSUS_GAP, POLY_AGREE  # triage's consensus check: the same rule
    ai, rows = _ai_votes(desk), []
    for f in desk.get('forecasts') or []:
        if not isinstance(f, dict) or f.get('status') not in ('active', 'open') or not f.get('market'):
            continue
        p, lo, hi = _num(f.get('probability')), _num(f.get('low')), _num(f.get('high'))
        if p is None or lo is None or hi is None:
            continue
        mark = (f.get('marks') or [{}])[-1] if isinstance((f.get('marks') or [{}])[-1], dict) else {}
        bid, ask, ext = _num(mark.get('bid')), _num(mark.get('ask')), _num(mark.get('ext_p'))
        mid = (bid + ask) / 2 if bid and ask else None
        votes = [{'method': f"forecast ({f.get('author') or 'unknown author'})", 'kind': 'ai', 'stance': 'p', 'value': p,
                  'low': lo, 'high': hi, 'detail': f'{p:.0%} (band {lo:.0%}-{hi:.0%})'}]
        if mid is not None:
            votes.append({'method': 'Kalshi', 'kind': 'market', 'stance': 'p', 'value': round(mid, 4), 'detail': f'mid {mid:.0%}'})
        if ext is not None:
            votes.append({'method': 'Polymarket', 'kind': 'market', 'stance': 'p', 'value': ext, 'detail': f'{ext:.0%}'})
        if mid is None:
            status, text = 'single', f'Only the forecast has a view ({p:.0%}): no two-sided Kalshi book.'
        elif ext is not None and abs(ext - mid) <= POLY_AGREE and abs(p - (ext + mid) / 2) >= CONSENSUS_GAP:
            status, text = 'opposed', f'Kalshi {mid:.0%} and Polymarket {ext:.0%} agree against the forecast {p:.0%}.'
        elif lo <= mid <= hi and (ext is None or lo <= ext <= hi):
            status, text = 'agree', f'The market sits inside the forecast band ({lo:.0%}-{hi:.0%}): no edge claimed.'
        else:
            status, text = 'split', f'The forecast ({p:.0%}, band {lo:.0%}-{hi:.0%}) disagrees with the market: the bot trades this gap on demo.'
        reviews = [v for v in ai.get(('kalshi', norm(f['market'])), []) if v['method'] == 'AI review']
        rows.append({'venue': 'kalshi', 'symbol': f['market'], 'name': f.get('question'), 'held': None, 'votes': votes + reviews,
                     'status': status, 'watch': any(v['stance'] in ('watch', 'flat') for v in reviews), 'text': text})
    return rows


def build(desk: dict) -> dict:
    """The agreement view of a desk payload (``light_desk``'s body): ``{rows, counts, basis}``."""
    if not isinstance(desk, dict):
        return {'rows': [], 'counts': dict.fromkeys(STATUSES, 0), 'basis': BASIS}
    rows = _alpaca_rows(desk) + _kalshi_rows(desk)
    rows.sort(key=lambda r: (STATUSES.index(r['status']), r['held'] is None, r['venue'], r['symbol']))
    counts = {s: sum(r['status'] == s for r in rows) for s in STATUSES}
    return {'rows': rows, 'counts': counts, 'basis': BASIS}
