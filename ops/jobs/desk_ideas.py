"""AI ideas job (ADR 0033, ADR 0035): once a weekday the model writes trade ideas from the desk's data and its own record.

Reads what the desk brief reads (``desk_brief.load``) plus the model's scored shadow record (``lab.analyst.shadow_ideas.summary``),
makes one capped call under ``common.run_job``, cleans each idea with ``lab.analyst.documents._idea`` (the same rules as a posted
idea, reward-to-risk included) and appends it to ``lab.analyst.shadow_ideas``. It first scores the open ideas, which costs no
tokens. With ``AI_IDEAS_TRADE=1`` (ADR 0035, owner 2026-11-09) it also posts them as the analyst's ideas
(``lab.analyst.documents.validate`` then ``save``), the file the AI-ideas paper sleeve books from: ``lab.trading.live.refresh_ai_sleeve``
owns every size, stop, cap and the latched kill, so nothing here sizes or sends an order. Unset: shadow only, as before.
CLI: ``python -m ops.jobs.desk_ideas [--apply]``.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.analyst import recall
from ops.jobs import common, desk_brief

JOB = 'desk_ideas'
MAX_TOKENS = 4096
MAX_IDEAS = 5
TRADE_ENV = 'AI_IDEAS_TRADE'  # '1': the cleaned ideas reach the AI-ideas paper sleeve (ADR 0035)
TRACK_SHOWN = 10  # the newest scored or open shadow ideas shown back to the model
SYSTEM = ('You are the desk analyst of a paper/demo trading desk (docs/product/analyst-playbook.md). Propose trade ideas on US large caps and liquid ETFs from '
          'the data given and nothing else: you have no other source. Hunt across the 4-Pillar Alpha Framework (momentum/mean-reversion, '
          'macro dislocation, prediction-market divergence, intraday catalyst drift) and enforce >=1.5R reward/risk asymmetry. '
          'An idea needs a catalyst in the data and a reason it '
          'is not already in the price; a move that already happened is not an idea. Argue the strongest case against each '
          'one, then approve or veto it yourself; post the ones you considered and vetoed too. No idea at all is a fine '
          'answer. Cite the numbered sources in refs. Answer one JSON object only.')
TEMPLATE = ('Answer {"ideas": [{"symbol": "from the universe", "side": "long or short", "thesis": "<=300 chars: the catalyst and '
            'why it is not priced", "bear_case": "<=300 chars: the strongest argument against", "risk_check": {"verdict": '
            '"approve or veto", "reason": "..."}, "invalidation": "<=200 chars: what would prove it wrong", "stop_pct": 1 to 25, "target_pct": at least 1.5 times stop_pct, "conviction": '
            '0.1 to 1, "refs": [n, ...]}]} with at most %d ideas. Universe: %s. Already open, do not repeat: %s. '
            'Your own scored record so far (shadow: entry at the next close, five closes, stressed costs, against SPY; learn '
            'from what lost; by_earnings splits the ideas whose five closes spanned an earnings report from the rest, '
            'so an earnings bet is not read as a drift trade): %s.')


RECALL_TITLE = "Your past ideas like today's and how each scored"  # lab.analyst.recall.cases, in this call (#2763)


def recall_symbols(inputs: dict) -> list[str]:
    """The names today's inputs put in front of the model: held positions, the earnings list and the upcoming
    catalysts' rows, upper case, in that order. A part of the wrong shape adds none."""
    def rows(v):
        return [r for r in v if isinstance(r, dict)] if isinstance(v, list) else []
    cat = inputs.get('upcoming_catalysts')
    found = [*rows(inputs.get('positions')), *rows(inputs.get('earnings')), *rows(cat.get('rows') if isinstance(cat, dict) else None)]
    return list(dict.fromkeys(str(r['symbol']).upper() for r in found if r.get('symbol')))


def prompt_version() -> str:
    """A hash of every static text the call sends: SYSTEM, TEMPLATE and the shared ``desk_brief.prompt`` wording up to
    its own answer line (#2577), rendered on fixed empty inputs with every optional line present, so a change to the
    shared wording is a new version in ``ops.jobs.ideas_review``."""
    head = desk_brief.prompt({'at': '', 'news_unavailable': {'': ''}, 'upcoming_catalysts': []}, [])
    return hashlib.sha1((SYSTEM + TEMPLATE + head[:head.rindex('Answer {')] + RECALL_TITLE).encode()).hexdigest()[:10]


PROMPT_VERSION = prompt_version()

IDEAS_SCHEMA = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'desk_ideas',
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {
                'ideas': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'symbol': {'type': 'string'},
                            'side': {'type': 'string', 'enum': ['long', 'short']},
                            'thesis': {'type': 'string'},
                            'bear_case': {'type': 'string'},
                            'risk_check': {
                                'type': 'object',
                                'properties': {
                                    'verdict': {'type': 'string', 'enum': ['approve', 'veto']},
                                    'reason': {'type': 'string'},
                                },
                                'required': ['verdict', 'reason'],
                                'additionalProperties': False,
                            },
                            'invalidation': {'type': 'string'},
                            'stop_pct': {'type': 'number'},
                            'target_pct': {'type': 'number'},
                            'conviction': {'type': 'number'},
                            'refs': {'type': 'array', 'items': {'type': 'integer'}},
                        },
                        'required': [
                            'symbol', 'side', 'thesis', 'bear_case', 'risk_check',
                            'invalidation', 'stop_pct', 'target_pct', 'conviction', 'refs',
                        ],
                        'additionalProperties': False,
                    },
                },
            },
            'required': ['ideas'],
            'additionalProperties': False,
        },
    },
}


def triggers(inputs: dict) -> list[str]:
    return ['scheduled_ideas'] if inputs.get('positions') or len(inputs.get('sources') or []) > 1 else []


def prompt(inputs: dict, fired: list[str]) -> str:
    from lab.analyst import documents as analyst
    head = desk_brief.prompt({k: v for k, v in inputs.items() if k not in ('open_shadow', 'recall_cases')}, fired)
    data = head[:head.rindex('Answer {')]
    return data + str(inputs.get('recall_cases') or '') + TEMPLATE % (MAX_IDEAS, ' '.join(sorted(analyst.allowed_alpaca())), json.dumps(inputs.get('open_shadow') or []),
                              json.dumps(inputs.get('track') or {}))


def track(summary: dict) -> dict:
    """The model's own record for its prompt: the scored counts and means, the same split by whether the horizon spanned
    an earnings report (#2521), and the newest ideas with their outcome."""
    keep = ('symbol', 'side', 'verdict', 'status', 'return_pct', 'excess_pct', 'exit', 'spans_earnings')
    return {**{k: summary.get(k) for k in ('scored', 'wins', 'mean_return_pct', 'mean_excess_pct', 'vetoed_scored',
                                           'vetoed_mean_return_pct')},
            'by_earnings': {k: v for k, v in (summary.get('by_earnings') or {}).items() if k != 'basis'},
            'newest': [{k: r.get(k) for k in keep} for r in (summary.get('rows') or [])[:TRACK_SHOWN]]}


def snapshots(symbols: list[str]) -> dict:
    """Alpaca's IEX stock snapshots for ``symbols`` (``lab.desk.intel``, the data key); raises when there is no key or the
    read fails, so a post is refused rather than priced unchecked."""
    from lab.desk import intel
    headers = intel._alpaca_headers()
    if not headers:
        raise ValueError('no Alpaca market-data key to check idea prices')
    return intel._snapshots(headers, symbols)


def asset_records(symbols: list[str]) -> dict:
    """Alpaca's ``/v2/assets/{symbol}`` for each of ``symbols`` (``shortable``, ``easy_to_borrow``: reference data read
    with the market-data key, as ``lab.desk.intel`` reads the asset list). A failed or keyless read is that symbol's
    ``{'error': ...}``, never an exception: an unknown borrow refuses a short (``analyst.borrow_checked``), never a long."""
    from lab.trading import safety
    from lab.desk import intel
    headers = intel._alpaca_headers()
    out = {}
    for s in symbols:
        try:
            if not headers:
                raise ValueError('no Alpaca key')
            out[s] = intel._get(f"{safety.PAPER_API}/v2/assets/{urllib.parse.quote(s, safe='')}", headers)
        except Exception as e:  # noqa: BLE001 - kept on the symbol: its short is refused with this reason
            out[s] = {'error': f'{type(e).__name__}: {e}'[:120]}
    return out


def post(ideas: list[dict], model: str | None, now: datetime, market: dict, assets: dict) -> dict:
    """Post the cleaned ideas as the analyst's ideas (``AI_IDEAS_TRADE=1``). Each id is ``<symbol>-<side>``, so the
    sleeve extends an open idea the model posts again instead of stacking a second one, and two ideas never share an id.
    One idea per symbol: a repeat is dropped, and the opposite side of a symbol already posted is refused (the first
    one stands; ``refused`` names it), so one post never books a long and a short in the same name.
    ``analyst.save`` replaces the ideas file whole: a post here supersedes any earlier ideas post (an analyst post
    through ``/api/inbox`` included) until the next one. ``market`` ({symbol: snapshot}) checks each idea's price
    (``analyst.price_checked``): a refused one is in ``price_refused``, never in ``items`` or ``vetoed``. ``assets``
    ({symbol: Alpaca asset record}) checks each short's borrow (``analyst.borrow_checked``): a short on a name that is
    not shortable or is hard to borrow, or whose record is missing, is in ``borrow_refused``, booked at no size tier.
    Returns the stored document."""
    from lab.analyst import documents as analyst
    items = [{**i, 'id': f"ai-{i['symbol']}-{i['side']}".lower()} for i in ideas]
    sides, unique, refused = {}, [], []
    for i in items:  # one idea per symbol (a model may repeat one, or post both sides)
        first = sides.setdefault(i['symbol'], i['side'])
        if i['side'] != first:
            refused.append(f"{i['symbol']} {i['side']}: opposite side of the {first} posted first")
        elif i['id'] not in {u['id'] for u in unique}:
            unique.append(i)
    doc = analyst.validate('ideas', {'items': unique, 'model': model, 'summary': f'{JOB} job, prompt {PROMPT_VERSION}',
                                     'prompt_version': PROMPT_VERSION},
                           now=now, enforce_asymmetry=True, market=market, assets=assets)
    doc['source'] = JOB
    doc['refused'] = refused
    analyst.save('ideas', doc)
    return doc


def trading(env: dict | None = None) -> bool:
    return (os.environ if env is None else env).get(TRADE_ENV, '').strip() == '1'


# an earnings report named as still to come: "ahead of earnings", "into the print", "results due", ...
COMING_REPORT = re.compile(
    r"\b(?:upcoming|coming|next|ahead of|into|before|awaiting|await|pre-?)\s+(?:the\s+|its\s+|this\s+week'?s?\s+|q[1-4]\s+)?"
    r"(?:earnings|report|results|print|eps)\b"
    r"|\b(?:earnings|report|results|print)\s+(?:is\s+|are\s+)?(?:due|tomorrow|tonight|next|later|this week|coming)\b", re.I)


def reported_earnings(inputs: dict | None) -> set[str]:
    """Symbols whose earnings report is already out (``status`` ``reported``, ``lab.calendars.earnings.report_status``)
    in the brief's ``upcoming_catalysts`` or its earnings window."""
    inputs = inputs or {}
    cat = inputs.get('upcoming_catalysts') if isinstance(inputs.get('upcoming_catalysts'), dict) else {}
    rows = [r for r in cat.get('rows') or [] if isinstance(r, dict) and r.get('kind') == 'earnings']
    rows += [r for r in inputs.get('earnings') or [] if isinstance(r, dict)]
    return {str(r.get('symbol')).upper() for r in rows if r.get('status') == 'reported' and r.get('symbol')}


def stale_refs(cited: list[dict], now: datetime) -> bool:
    """True when every cited source is dated and older than ``desk_brief.NEWS_MAX_AGE_HOURS`` (an unreadable time
    counts as old: nothing proves it fresh, #2218). A source with no ``at`` is the desk's own data, read this run."""
    from lab.desk.regime import _when
    def old(s: dict) -> bool:
        if 'at' not in s or s.get('at') is None:
            return False
        at = _when(s['at'])
        return at is None or now - at > timedelta(hours=desk_brief.NEWS_MAX_AGE_HOURS)
    return bool(cited) and all(old(s) for s in cited)


def check(answer: dict | None, sources: list[dict], inputs: dict | None = None,
          now: datetime | None = None) -> tuple[list[dict], list[str]]:
    """(cleaned ideas, why the others were refused): the analyst's own rules, at least one known source, not only
    stale news (#2522), and no earnings report already out named as a coming catalyst (#2522)."""
    from lab.analyst import documents as analyst
    from lab.desk.regime import _when
    if not isinstance(answer, dict) or not isinstance(answer.get('ideas'), list):
        raise ValueError('no ideas list in the answer')
    now = now or _when((inputs or {}).get('at')) or datetime.now(timezone.utc)
    by_n = {s['n']: s for s in sources}
    allowed = desk_brief._allowed_numbers(sources, inputs) if inputs is not None else None
    reported = reported_earnings(inputs)
    ideas, refused = [], []
    for n, raw in enumerate(answer['ideas'][:MAX_IDEAS]):
        try:
            refs = [r for r in map(desk_brief._ref, raw.get('refs') or []) if r in by_n]
            if not refs:
                raise ValueError('cites no known source')
            if stale_refs([by_n[r] for r in refs], now):
                raise ValueError(f'cited news stale: every source older than {desk_brief.NEWS_MAX_AGE_HOURS}h')
            symbol = str(raw.get('symbol') or '').upper()
            if symbol in reported and COMING_REPORT.search(str(raw.get('thesis') or '')):
                raise ValueError(f'catalyst passed: {symbol} earnings already reported')
            if allowed is not None:
                bad = desk_brief._ungrounded_numbers(f"{raw.get('thesis') or ''} {raw.get('bear_case') or ''}", allowed)
                if bad:
                    raise ValueError(f'ungrounded number {bad[0]} not in given data')
            urls = [by_n[r]['url'] for r in refs if str(by_n[r].get('url') or '').startswith('https://')]
            ideas.append(analyst._idea({**raw, 'venue': 'alpaca', 'sources': urls}, n, enforce_asymmetry=True))
        except (ValueError, TypeError, AttributeError) as e:
            refused.append(f'{str(raw.get("symbol") if isinstance(raw, dict) else "?")[:12]}: {str(e)[:100]}')
    return ideas, refused


def run(now: datetime | None = None, db: Path | None = None, inputs: dict | None = None, apply: bool = True,
        cfg: common.LLMConfig | None = None, llm: common.OneCall | None = None, bars=None,
        quotes=None, borrow=None, calendar=None) -> common.Result:
    from lab.analyst import shadow_ideas
    now = now or datetime.now(timezone.utc)
    cfg = cfg or common.LLMConfig.from_env(job=JOB)
    cfg = dataclasses.replace(cfg, max_tokens=min(max(cfg.max_tokens, MAX_TOKENS), common.HARD_MAX_TOKENS))
    if apply:
        try:
            if bars is None:
                from lab.data import loaders as data
                bars = data.bars
            shadow_ideas.score_due(bars, now)
        except Exception as e:  # noqa: BLE001 - scoring failing never costs the day's ideas; the next run retries
            common.log_event(JOB, 'score_error', e, db, now)
    try:
        inputs = inputs if inputs is not None else desk_brief.load(now=now)
    except Exception as e:  # noqa: BLE001
        return common.log_event(JOB, 'load_error', e, db, now)
    try:
        record = track(shadow_ideas.summary())
    except Exception as e:  # noqa: BLE001 - an unreadable record never costs the day's ideas
        common.log_event(JOB, 'track_error', e, db, now)
        record = {}
    inputs = {**inputs, 'open_shadow': shadow_ideas.open_positions(), 'track': record}
    context = {'regime': recall.regime_of(inputs.get('market_read')), 'triggers': triggers(inputs)}
    found, recall_error = recall.read(db, lambda con: recall.cases(con, JOB, recall_symbols(inputs), context['triggers'],
                                                                   context['regime']))
    inputs['recall_cases'] = recall.block(found, RECALL_TITLE)
    res = common.run_job(JOB, inputs, triggers, prompt, SYSTEM, db=db, cfg=cfg, llm=llm, now=now,
                         response_format=IDEAS_SCHEMA)
    if res.status != 'llm':
        return res
    try:
        ideas, refused = check(common.extract_json(res.output), inputs.get('sources') or [], inputs, now)
    except ValueError as e:
        common.log_event(JOB, 'rejected', f'answer refused: {e}', db, now)
        res.output = f'{res.output}\n-> answer refused: {e}'
        return res
    if not apply:
        res.output = f'{res.output}\n(dry run; {len(ideas)} idea(s) would be recorded)'
        return res
    model = desk_brief.model_of(db, now, JOB) or cfg.model
    try:  # the earnings tag (#2521) is measurement only: it changes no verdict, size, stop or cap
        tags = shadow_ideas.earnings_tags(sorted({i['symbol'] for i in ideas}), now, fetch=calendar)
    except Exception as e:  # noqa: BLE001 - the ideas are recorded with the tag unknown, never as "no report"
        common.log_event(JOB, 'earnings_tag_error', e, db, now)
        tags = {}
    n = shadow_ideas.record(ideas, model, now, call={'run_id': res.run_id, 'prompt_version': PROMPT_VERSION,
                                                     'prompt_hash': res.prompt_hash}, tags=tags, context=context)
    note = f'recorded {n} shadow idea(s), {len(ideas) - n} already open, {len(refused)} refused' + (f': {"; ".join(refused)[:400]}' if refused else '')
    if trading() and ideas:
        try:
            market = (quotes or snapshots)(sorted({i['symbol'] for i in ideas}))
            assets = (borrow or asset_records)(sorted({i['symbol'] for i in ideas if i['side'] == 'short'}))
            doc = post(ideas, model, now, market, assets)
            priced = [f"{r['symbol']} {r['side']}: {r['reason']}" for r in doc['price_refused'] + doc['borrow_refused']]
            note += f'; posted {len(doc["items"])} approved and {len(doc["vetoed"])} vetoed to the AI-ideas sleeve' + \
                (f'; refused {"; ".join(doc["refused"] + priced)[:300]}' if doc['refused'] or priced else '')
        except (ValueError, OSError) as e:  # refused by the analyst's rules, or no quotes to check the prices against:
            # nothing reaches the sleeve, the shadow record stands
            note += f'; sleeve post refused: {str(e)[:200]}'
    note += f'; {recall.note(found, recall_error)}'
    common.log_event(JOB, 'acted', note, db, now)
    res.output = f'{res.output}\n-> {note}'
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--apply', action='store_true', help='score the open ideas and record the new ones')
    a = ap.parse_args(argv)
    return common.report(JOB, run(apply=a.apply))


if __name__ == '__main__':
    sys.exit(main())
