"""The desk analyst's documents: what the cloud AI routine writes, validated before the bot uses it.

The analyst is a scheduled Claude Code routine (no paid API): it reads the live desk through
``/api/desk`` with a read token, researches, and posts three documents to ``/api/inbox``:

* ``brief``: the market summary (same shape as ``lab.desk.brief``), shown on Markets and Desk.
* ``ideas``: trade ideas. Alpaca ideas become the labelled AI-ideas paper sleeve (``lab.trading.live``);
  Kalshi ideas are scenario probabilities merged into the AI forecasts the scanner trades on demo.
* ``reviews``: a verdict and reason for each open position (keep / watch / exit / orphan), shown
  next to the positions. Reviews inform; the only one that trades is an ``exit`` review that names one of
  the analyst's own AI ideas (``sleeve: 'ai-ideas'`` / ``idea_id``), which closes that idea. An Alpaca
  exit review addressed to the AI sleeve that would close nothing (no ``idea_id``, one that is not an AI idea in
  that symbol, or one of an idea not entered yet) is left out at the inbox and listed in ``rejected``
  (``_check_ai_exits``); the rest of the post is kept, and ``rejected_total`` counts such items over all posts
  (``tally_rejected``). Exit reviews naming neither field are strategy reviews and are never checked.

Everything is validated here: unknown symbols, missing stops or oversized documents are rejected,
so a confused analyst cannot push the bot into junk names or unbounded risk.

A ``brief`` or ``ideas`` post also carries a review ``receipt`` (``RECEIPT_KEYS``; the learning audit on #122): which
recorded evidence the analyst read (``evidence_ids`` of the ``/api/evidence`` contract, ``<kind>:<id>``, plus
``forecast:<key>`` for a per-version forecast scorecard row), the window and sample it covered, one lesson, and what it
does next (``test`` / ``no_change``, or ``unavailable`` with the reason when there was no new evidence). A malformed
receipt, or one citing a veto or retro that is not recorded, is refused. A post without one is accepted with the
``receipt_missing`` warning until ``RECEIPT_REQUIRED_FROM`` and refused from then on (``require_receipt``); documents
stored before the receipt existed are read as they are. ``learning`` serves what the analyst reads to fill it.

Same-day ideas (user decision 2026-09-28, AGENTS.md; program W6b) are Alpaca ideas with ``horizon: 'intraday'``: long or
short, a stop of 0.5-5% (``INTRADAY_STOP_PCT``), at most ``MAX_INTRADAY_IDEAS`` per post, each bound to the post's New
York date (``intraday_session``). A post carrying one is refused when that date has no session in
``lab/calendars/nyse.py`` (a weekend, a holiday, a year it does not cover) or when it arrives at or after the entry
cutoff. They are stored apart from ``items`` (``intraday`` and ``intraday_vetoed``), so the multi-day AI sleeve
(``lab.trading.live.refresh_ai_sleeve``) and its veto record never book or score them; booking and flattening them on the
explore account is the same-day trader's (W6c). This module only validates.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.trading import pretrade
from lab.calendars import nyse as nyse_calendar
from lab.data.loaders import ROOT

STATE = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'analyst'
MAX_ALPACA_IDEAS = 6
MAX_KALSHI_IDEAS = 12
TICKER = re.compile(r'^KX[A-Z0-9.\-]{3,60}$')

# 1.5R minimum asymmetry constraint: target_pct must be at least 1.5x stop_pct
MIN_REWARD_RISK_RATIO = 1.5

# 4-Pillar Alpha Hunting Framework (docs/product/analyst-playbook.md step 3)
ALPHA_PILLARS = (
    'Pillar 1: Deterministic Momentum & Mean Reversion (SMA distance, ATR bounds, RSI/trend)',
    'Pillar 2: Cross-Market Macro Dislocation (BAA10Y credit spread, 2s10s curve slope, factor attribution)',
    'Pillar 3: Prediction Market Consensus (Kalshi vs Polymarket divergence, event probability mispricing)',
    'Pillar 4: Intraday Momentum & News Drift (catalyst gap, volume pace >= 2x ADV, 8-K filing drift)',
)


def check_idea_asymmetry(idea: dict) -> None:
    """Enforce the 1.5R asymmetry constraint on trade proposals: target_pct >= 1.5 * stop_pct.

    Eliminates symmetric 1:1 or negative-expectancy scratch bets that bleed on fees, borrow, and spread.
    Raises ValueError if target_pct is provided and is less than 1.5x stop_pct.
    """
    stop = idea.get('stop_pct')
    target = idea.get('target_pct')
    if stop is not None and target is not None:
        try:
            s, t = float(stop), float(target)
            if s > 0 and round(t, 4) < round(MIN_REWARD_RISK_RATIO * s, 4):
                sym = idea.get('symbol') or idea.get('ticker') or 'idea'
                raise ValueError(
                    f"{sym}: target_pct ({t:g}%) must be at least {MIN_REWARD_RISK_RATIO:g}x stop_pct ({s:g}%) "
                    f"for a >={MIN_REWARD_RISK_RATIO:g}R asymmetric reward/risk setup"
                )
        except (TypeError, ValueError) as e:
            if 'asymmetric reward/risk' in str(e):
                raise

# Same-day ideas (user decision 2026-09-28, AGENTS.md; docs/state/2026-09-28-program.md W6b and correction 2). The entry
# cutoff is the session's actual close (lab/calendars/nyse.py) less 90 minutes: the program's 14:30 ET on a 16:00 close
# (W6 slice 6c), so a 13:00 early close cuts off at 11:30. The flatten deadline is the close less 10 minutes and never
# after 15:50 ET; it is stored on each idea for the same-day trader (W6c), which binds it. ``intraday_deadlines`` is the
# one source: lab/packets.py calls it, so the analyst's context packet shows the cutoff this inbox enforces.
INTRADAY = 'intraday'
NY = ZoneInfo('America/New_York')
MAX_INTRADAY_IDEAS = 3                       # per post, vetoed ones included; counted apart from MAX_ALPACA_IDEAS
MAX_VETOED_IDEAS = 3                         # vetoed ideas per inbox post, multi-day and same-day (the playbook's rule, #2387)
INTRADAY_STOP_PCT = (0.5, 5.0)               # the mandatory stop, percent from the entry fill
INTRADAY_ENTRY_BEFORE_CLOSE = timedelta(minutes=90)
INTRADAY_FLATTEN_BEFORE_CLOSE = timedelta(minutes=10)
INTRADAY_LATEST_FLATTEN = dtime(15, 50)


# Provenance of machine-written text (ADR 0014 rule 3, #889): every document says which model wrote it and the short
# commit of the routine's prompt file (docs/routines/desk-analyst.md) that produced it. Only the routine knows them,
# so they are optional on every inbox post: a bounded string ``model`` and a ``prompt_version`` of 7 to 12 hex digits
# (``git log -1 --format=%h -- docs/routines/<name>.md``). Anything else is dropped to null, never a rejection, and
# nothing is ever guessed. The brief keeps its long-standing label when a post carries no ``model``.
PROMPT_VERSION = re.compile(r'[0-9a-f]{7,12}')
MODEL_MAX = 80
BRIEF_MODEL_LABEL = 'Claude (desk analyst routine)'


def provenance(body: dict, default_model: str | None = None) -> dict:
    """``{model, prompt_version}`` as served from ``body``'s own fields: ``model`` a non-empty string cut to
    ``MODEL_MAX`` (else ``default_model``), ``prompt_version`` a string matching ``PROMPT_VERSION`` (else null)."""
    model = body.get('model') if isinstance(body, dict) else None
    model = model.strip()[:MODEL_MAX] if isinstance(model, str) and model.strip() else default_model
    version = body.get('prompt_version') if isinstance(body, dict) else None
    version = version.strip() if isinstance(version, str) else None
    return {'model': model, 'prompt_version': version if version and PROMPT_VERSION.fullmatch(version) else None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _aware(t) -> bool:
    """Whether ``t`` is a datetime that says its UTC offset. Duck-typed, not ``isinstance(t, datetime)``: the tests replace
    this module's ``datetime`` with a clock subclass (``analyst_clock``), which the real datetimes they pass are not
    instances of."""
    utcoffset = getattr(t, 'utcoffset', None)
    return callable(utcoffset) and utcoffset() is not None


def _text(x, limit: int) -> str:
    if not isinstance(x, str) or not x.strip():
        raise ValueError('missing text')
    return x.strip()[:limit]


def _plain(x, limit: int) -> str:
    """Optional text: a string (numbers are written out), never an object the terminal cannot render."""
    if x is None:
        return ''
    if isinstance(x, bool) or not isinstance(x, (str, int, float)):
        raise ValueError('text fields must be strings')
    return str(x).strip()[:limit]


def _list(x, name: str) -> list:
    if x is None:
        return []
    if not isinstance(x, list):
        raise ValueError(f'{name} must be a list')
    return x


def _prob(x, name: str) -> float:
    x = float(x)
    if not 0.01 <= x <= 0.99:
        raise ValueError(f'{name} must be between 0.01 and 0.99')
    return x


def allowed_alpaca() -> set[str]:
    """Liquid names only: the big-name universe and the cross-asset ETFs."""
    from lab.desk.intel import BIG_NAMES, OVERVIEW
    return set(BIG_NAMES) | {s for group in OVERVIEW.values() for s in group}


def _number(x, default: float) -> float:
    x = float(default if x is None or x == '' else x)
    if not math.isfinite(x):  # JSON admits NaN and Infinity; int(inf) would crash the request handler
        raise ValueError('numbers must be finite')
    return x


def intraday_deadlines(d: date) -> tuple[datetime, datetime, datetime]:
    """(close, entry cutoff, flatten deadline) of the NYSE session on New York date ``d``, aware New York times from
    lab/calendars/nyse.py: the cutoff is the close less ``INTRADAY_ENTRY_BEFORE_CLOSE``, the flatten deadline the close less
    ``INTRADAY_FLATTEN_BEFORE_CLOSE`` and never after ``INTRADAY_LATEST_FLATTEN``. ValueError, naming why, when ``d`` has
    no session the calendar vouches for: a weekend, a holiday, or a year it does not cover (an unknown session books no
    entry). The one source of the same-day deadlines: the inbox enforces them (``intraday_session``) and lab/packets.py
    shows them to the analyst. TypeError unless ``d`` is a plain ``datetime.date`` (``nyse_calendar.require_plain_date``):
    a ``datetime`` or a pandas ``Timestamp`` would miss the holiday and early-close lookups by its ``isoformat()`` and book
    a session the exchange does not hold or past its real close, so callers pass ``.date()`` of the post's New York time."""
    nyse_calendar.require_plain_date(d, 'intraday_deadlines')
    if d.weekday() >= 5:
        raise ValueError(f'intraday ideas: no NYSE session on {d.isoformat()}, the post\'s New York date (weekend)')
    if not nyse_calendar.covers(d):
        raise ValueError(f'intraday ideas: lab/calendars/nyse.py does not cover {d.year}, so the session on '
                         f'{d.isoformat()} is unknown and books no same-day entry')
    if d.isoformat() in nyse_calendar.HOLIDAYS:
        raise ValueError(f'intraday ideas: no NYSE session on {d.isoformat()}, the post\'s New York date (holiday)')
    h, m = nyse_calendar.close_time(d)
    close = datetime(d.year, d.month, d.day, h, m, tzinfo=NY)
    flatten = min(close - INTRADAY_FLATTEN_BEFORE_CLOSE, datetime.combine(d, INTRADAY_LATEST_FLATTEN, tzinfo=NY))
    return close, min(close - INTRADAY_ENTRY_BEFORE_CLOSE, flatten), flatten


def intraday_session(now: datetime) -> dict:
    """The New York session a same-day idea posted at ``now`` (an aware time) is bound to: ``{date, close,
    entry_cutoff, flatten_by}``, the times in ISO with New York's offset (``intraday_deadlines``). ValueError, naming why,
    when no same-day idea may be posted then: the post's New York date has no session the calendar vouches for, or the
    post is at or after the entry cutoff."""
    local = now.astimezone(NY)
    d = local.date()
    close, cutoff, flatten = intraday_deadlines(d)
    if now >= cutoff:
        raise ValueError(f'intraday ideas: posted at {local:%H:%M:%S} ET on {d.isoformat()}, at or after the entry cutoff '
                         f'{cutoff:%H:%M} ET (the {close:%H:%M} close less '
                         f'{int(INTRADAY_ENTRY_BEFORE_CLOSE.total_seconds() // 60)} minutes); post same-day ideas before it')
    return {'date': d.isoformat(), 'close': close.isoformat(), 'entry_cutoff': cutoff.isoformat(),
            'flatten_by': flatten.isoformat()}


def _intraday_stop(x, symbol: str) -> float:
    lo, hi = INTRADAY_STOP_PCT
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f'{symbol}: an intraday stop_pct must be a number from {lo:g} to {hi:g}')
    return float(x)


def _once(fn):
    """``fn``'s result, computed on the first call only (a post's session is read once, and only if it needs it)."""
    box = []

    def get():
        if not box:
            box.append(fn())
        return box[0]
    return get


def _idea(i: dict, n: int, session=None, enforce_asymmetry: bool = False) -> dict:
    """One posted idea, cleaned, or ValueError. ``session()`` gives the post's same-day session (``intraday_session``);
    it is called only for an idea with ``horizon: 'intraday'``."""
    if not isinstance(i, dict):
        raise ValueError('each idea must be an object')
    venue = i.get('venue')
    # Ids key the sleeve's ideas and the forecasts; plain characters only (':' once separated a post date).
    idea_id = re.sub(r'[^A-Za-z0-9._-]', '-', str(i.get('id') or f'idea-{n}'))[:40]
    horizon = i.get('horizon')
    if horizon is not None and horizon != INTRADAY:
        raise ValueError(f"{idea_id}: horizon must be '{INTRADAY}' or left out (a multi-day idea gives horizon_days)")
    intraday = horizon == INTRADAY
    if intraday and venue != 'alpaca':
        raise ValueError(f"{idea_id}: horizon '{INTRADAY}' is for Alpaca ideas only")
    if intraday and 'horizon_days' in i:
        raise ValueError(f"{idea_id}: an intraday idea takes no horizon_days; it is flat by its session's flatten deadline")
    thesis = _text(i.get('thesis'), 700)
    # A bull/bear pass and a risk check before an idea is posted (adapted from TradingAgents' debate and
    # risk-manager roles): the strongest case against it, and an approve/veto with a reason.
    bear = _text(i.get('bear_case'), 500)
    if len(bear) < 30 or bear.lower() == thesis.lower():
        raise ValueError(f'{idea_id}: bear_case must be the strongest argument against the idea, not the thesis')
    check = i.get('risk_check') if isinstance(i.get('risk_check'), dict) else {}
    if check.get('verdict') not in ('approve', 'veto'):
        raise ValueError(f'{idea_id}: risk_check.verdict must be approve or veto')
    base = {'id': idea_id, 'thesis': thesis, 'bear_case': bear,
            'risk_check': {'verdict': check['verdict'], 'reason': _text(check.get('reason'), 400)},
            'sources': [u for u in _list(i.get('sources'), 'sources') if isinstance(u, str) and u.startswith('https://')][:6],
            **({} if intraday else {'horizon_days': max(1, min(30, int(_number(i.get('horizon_days'), 5))))}),
            'conviction': max(0.1, min(1.0, _number(i.get('conviction'), 0.5)))}
    if venue == 'alpaca':
        symbol = str(i.get('symbol') or '').upper()
        if symbol not in allowed_alpaca():
            raise ValueError(f'{symbol}: not in the liquid universe')
        side = i.get('side')
        if side not in ('long', 'short'):
            raise ValueError(f'{symbol}: side must be long or short')
        if intraday:
            stop = _intraday_stop(i.get('stop_pct'), symbol)
        else:
            stop = float(i.get('stop_pct') or 0)
            if not 1 <= stop <= 25:
                raise ValueError(f'{symbol}: stop_pct must be 1-25')
        target = float(i['target_pct']) if i.get('target_pct') else None
        if target is not None and not 1 <= target <= 60:
            raise ValueError(f'{symbol}: target_pct must be 1-60')
        if enforce_asymmetry or i.get('enforce_asymmetry'):
            check_idea_asymmetry({'symbol': symbol, 'stop_pct': stop, 'target_pct': target})
        quoted = i.get('price')  # optional: the price the idea quotes, checked against the market when posted
        if quoted is not None and (isinstance(quoted, bool) or not isinstance(quoted, (int, float)) or not quoted > 0):
            raise ValueError(f'{symbol}: price must be a positive number (the price the idea quotes)')
        out = {**base, 'venue': 'alpaca', 'symbol': symbol, 'side': side, 'stop_pct': stop, 'target_pct': target,
               'invalidation': _text(i.get('invalidation'), 300),
               **({} if quoted is None else {'quoted_price': float(quoted)})}
        if intraday:  # bound to the post's New York session: booked only that day, flat by its deadline (W6c)
            s = session()
            out.update(horizon=INTRADAY, session_date=s['date'], session_close=s['close'],
                       entry_cutoff=s['entry_cutoff'], flatten_by=s['flatten_by'])
        return out
    if venue == 'kalshi':
        ticker = str(i.get('ticker') or '').upper()
        if not TICKER.match(ticker):
            raise ValueError(f'{ticker}: not a Kalshi ticker')
        p, lo, hi = _prob(i.get('probability'), 'probability'), _prob(i.get('low'), 'low'), _prob(i.get('high'), 'high')
        if not lo <= p <= hi:
            raise ValueError(f'{ticker}: need low <= probability <= high')
        return {**base, 'venue': 'kalshi', 'ticker': ticker, 'question': _text(i.get('question') or ticker, 200),
                'probability': p, 'low': lo, 'high': hi}
    raise ValueError('venue must be alpaca or kalshi')


def price_checked(items: list[dict], market: dict, now: datetime) -> tuple[list[dict], list[dict]]:
    """(kept, refused): each Alpaca idea's price against its symbol's Alpaca snapshot in ``market`` at ``now``
    (``lab.trading.pretrade.snapshot_check``: the touch, the same session's daily low-high, the mid and the close). The price
    checked is the idea's own ``quoted_price``, else the snapshot's latest trade. A ``block`` refuses the idea, and so
    does an ``unknown`` when the idea quotes a price (a quoted price nothing can confirm is not sized on); an unknown
    without a quoted price passes, and the sleeve checks again when it books (``lab.trading.live.refresh_ai_sleeve``). A
    refused idea leaves ``items`` and ``vetoed`` alike, so not even the quarter-size veto tier sizes on it (NOW quoted
    at 130.00 against bid 143.46 / ask 156.45 on 2026-10-28)."""
    kept, refused = [], []
    for i in items:
        c = pretrade.snapshot_check(market.get(i['symbol']), now, i.get('quoted_price')) if i['venue'] == 'alpaca' else None
        if c and (c['status'] == 'block' or (c['status'] == 'unknown' and 'quoted_price' in i)):
            refused.append({'id': i['id'], 'symbol': i['symbol'], 'side': i['side'],
                            'verdict': i['risk_check']['verdict'], 'reason': f"price check: {c['reason']}"})
        else:
            kept.append(i)
    return kept, refused


def borrow_checked(items: list[dict], assets: dict) -> tuple[list[dict], list[dict]]:
    """(kept, refused): each Alpaca short idea against its symbol's Alpaca asset record in ``assets``
    ({symbol: ``/v2/assets/{symbol}``}) through ``lab.trading.pretrade.short_restriction``: a name that is not shortable, hard
    to borrow or not marginable is refused, and so is a short whose record is missing or failed (unknown borrow
    blocks a short, never a long). The account's own checks (shorting enabled, margin) are left to the booking. A
    refused idea leaves ``items`` and ``vetoed`` alike, so not even the quarter-size veto tier
    (``lab.trading.live.AI_VETO_SIZE``) books a short the account cannot borrow."""
    kept, refused = [], []
    for i in items:
        if i['venue'] != 'alpaca' or i['side'] != 'short':
            kept.append(i)
            continue
        asset = assets.get(i['symbol'])
        if not isinstance(asset, dict) or asset.get('error'):
            why = f"asset record unavailable ({asset['error']})" if isinstance(asset, dict) else 'no asset record'
        else:
            c = pretrade.short_restriction(1, asset=asset, account={})
            why = c.reason if c.status == 'block' else None
        if why:
            refused.append({'id': i['id'], 'symbol': i['symbol'], 'side': i['side'],
                            'verdict': i['risk_check']['verdict'], 'reason': f'borrow check: {why}'})
        else:
            kept.append(i)
    return kept, refused


HEADLINE_MAX, SUMMARY_MAX, POINTS_MAX, POINT_MAX = 140, 450, 5, 320
BRIEF_REQUIRED = ('headline', 'sentiment', 'points')  # standouts, our_book, watch and summary may be left out


def _brief(body: dict) -> dict:
    """The brief in ``lab.desk.brief.SCHEMA``'s shape. The terminal renders these fields as lists of objects and
    strings: a wrong shape (a string where a list belongs) would break the Markets and Desk pages, so the
    shape is enforced here; the optional fields default to empty."""
    from lab.desk.brief import SCHEMA
    missing = [k for k in BRIEF_REQUIRED if k not in body]
    if missing:
        raise ValueError(f'brief missing {missing}')
    # Terse by contract: a desk reads a headline and three short points, not an essay. Over-long text is
    # rejected (not cut mid-sentence) so the routine rewrites it shorter.
    for key, limit in (('headline', HEADLINE_MAX), ('summary', SUMMARY_MAX)):
        if isinstance(body.get(key), str) and len(body[key].strip()) > limit:
            raise ValueError(f'{key} is {len(body[key].strip())} characters; keep it under {limit}')
    if len(_list(body['points'], 'points')) > POINTS_MAX:
        raise ValueError(f'at most {POINTS_MAX} points')
    for pt in _list(body['points'], 'points'):
        if isinstance(pt, dict) and len(str(pt.get('detail') or '')) > POINT_MAX:
            raise ValueError(f'a point detail is over {POINT_MAX} characters')
    rows = lambda key, fields: [{f: _plain(r.get(f), 600) for f in fields} for r in _list(body.get(key), key) if isinstance(r, dict)][:20]
    out = {'headline': _text(body['headline'], 300), 'our_book': _plain(body.get('our_book'), 1500),
           'summary': _plain(body.get('summary'), 1200),  # optional: today's prose for the market read (lab.desk.regime)
           'sentiment': body['sentiment'] if body['sentiment'] in SCHEMA['properties']['sentiment']['enum'] else 'Unknown',  # #2072: never a guess
           'points': [{'title': _plain(p.get('title'), 300), 'detail': _plain(p.get('detail'), 1200),
                       'refs': [int(x) for x in _list(p.get('refs'), 'refs') if isinstance(x, (int, float)) and math.isfinite(x)][:10]}
                      for p in _list(body['points'], 'points') if isinstance(p, dict)][:20],
           'standouts': rows('standouts', ('symbol', 'why')), 'watch': rows('watch', ('what', 'when', 'why'))}
    out['sources'] = [{'n': int(s.get('n', k + 1)), 'headline': _text(s.get('headline'), 300),
                       'url': s.get('url') if str(s.get('url', '')).startswith('https://') else None,
                       'at': s['at'][:40] if isinstance(s.get('at'), str) else None,
                       'source': s['source'].strip()[:80] or None if isinstance(s.get('source'), str) else None}
                      for k, s in enumerate(_list(body.get('sources'), 'sources')) if isinstance(s, dict)][:30]
    return out


def _check_ai_exits(items: list[dict], book: dict) -> list[dict]:
    """The Alpaca ``exit`` reviews addressed to the AI-ideas sleeve that would silently close nothing (``book`` is
    the journal's ``ai_ideas``), as ``[{index, symbol, reason}]`` (``index`` in the posted ``items``).

    Only reviews addressed to the sleeve are checked: ``sleeve: 'ai-ideas'``, or an ``idea_id`` without another
    sleeve. An exit with neither field is a strategy review (the playbook says to leave them out there): it is never
    rejected here and never closes an AI idea. An addressed exit is rejected when its ``idea_id`` is missing (the bot
    would honour ``sleeve`` alone by closing every AI idea in the symbol, but the playbook requires the id), unknown,
    of an idea in another symbol, or of an idea still ``pending`` (the bot honours a review only after the entry
    fill, so it would do nothing). A late review of an idea that has just closed or is already exiting passes.
    Only the offending items are rejected, so one bad item never holds back a correct exit in the same post; a
    book of an unexpected shape skips the check."""
    from lab.trading.live import AI_SLEEVE
    ideas, closed = book.get('ideas'), book.get('closed')
    if not isinstance(ideas, dict) or not isinstance(closed, (list, type(None))):
        return []
    norm = lambda s: str(s or '').replace('/', '').upper()
    live = [i for i in ideas.values() if isinstance(i, dict)]
    known = {}  # every idea id the book knows -> (symbol, status)
    for i in [c for c in closed or [] if isinstance(c, dict)] + live:
        for k in (i.get('id'), i.get('key')):
            if k:
                known[str(k)] = (norm(i.get('symbol')), i.get('status', 'closed'))
    rejected = []
    for index, r in enumerate(items):
        addressed = r.get('sleeve') == AI_SLEEVE or (r.get('sleeve') is None and r.get('idea_id') is not None)
        if r['verdict'] != 'exit' or r['venue'] != 'alpaca' or not addressed:
            continue
        symbol = norm(r['symbol'])
        open_ids = ', '.join(sorted(str(i.get('id') or i.get('key')) for i in live
                                    if norm(i.get('symbol')) == symbol and i.get('status') in ('open', 'exiting'))) or 'none'
        target = known.get(r.get('idea_id') or '')
        if not r.get('idea_id'):
            reason = (f"sleeve '{AI_SLEEVE}' without idea_id: the playbook requires idea_id (the bot would otherwise close every "
                      f"AI idea in {r['symbol']}); add the idea's idea_id (open: {open_ids})")
        elif target is None or target[0] != symbol:
            reason = f"idea_id {r['idea_id']} is not an AI idea in {r['symbol']} (open: {open_ids})"
        elif target[1] == 'pending':
            reason = f"idea {r['idea_id']} not entered yet; re-post after entry"
        else:
            continue
        rejected.append({'index': index, 'symbol': r['symbol'], 'reason': reason})
    return rejected


RECEIPT_KINDS = ('brief', 'ideas')  # the posts that carry a receipt; reviews are per position and carry none
RECEIPT_KEYS = ('evidence_ids', 'window', 'sample', 'lesson', 'next')
RECEIPT_NEXT = ('test', 'no_change', 'unavailable')
# Posts without a receipt are accepted with a ``receipt_missing`` warning before this instant and refused from it on:
# a week of weekday runs (from Monday 2026-09-28) for the routine to pick up the playbook's receipt step.
RECEIPT_REQUIRED_FROM = '2026-10-05T00:00:00+00:00'
RECEIPT_MAX_BYTES, RECEIPT_MAX_IDS, RECEIPT_ID_MAX, RECEIPT_TEXT_MAX, RECEIPT_BASIS_MAX = 4000, 30, 128, 400, 120
FORECAST_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:+/-]{0,119}')  # a scorecards.ai_vs_market.by_version key
ALIASES = {'veto': 'summary', 'retro': 'latest'}  # names of a view, not of a record: a receipt cites records
DAY = re.compile(r'\d{4}-\d{2}-\d{2}')


def _evidence_id(x) -> tuple[str, str]:
    """(kind, id) of one receipt evidence id ``<kind>:<id>``: a kind of the evidence contract (``lab.desk.evidence.IDS``) with
    an id that contract accepts, or ``forecast`` with a per-version scorecard key; else ValueError."""
    from lab.desk.evidence import IDS
    if not isinstance(x, str) or ':' not in x or len(x) > RECEIPT_ID_MAX:
        raise ValueError(f'receipt evidence id {str(x)[:60]!r} must be "<kind>:<id>" (at most {RECEIPT_ID_MAX} characters)')
    kind, ident = x.split(':', 1)
    if kind == 'forecast':
        ok = bool(FORECAST_KEY.fullmatch(ident))
    elif kind in IDS:
        ok = bool(IDS[kind].fullmatch(ident)) and ident != ALIASES.get(kind)
    else:
        raise ValueError(f"receipt evidence id {x!r}: unknown kind {kind!r} (allowed: {', '.join((*IDS, 'forecast'))})")
    if not ok:
        raise ValueError(f'receipt evidence id {x!r} is not a valid {kind} id' + (' (cite the record, not the view)' if ident == ALIASES.get(kind) else ''))
    return kind, ident


def _bounded(x, name: str, limit: int) -> str:
    """Required receipt text: a non-empty string of at most ``limit`` characters (longer is refused, not cut)."""
    if not isinstance(x, str) or not x.strip():
        raise ValueError(f'receipt {name} must be a non-empty string')
    if len(x.strip()) > limit:
        raise ValueError(f'receipt {name} is {len(x.strip())} characters; keep it under {limit}')
    return x.strip()


def _day(x, name: str) -> date:
    if not isinstance(x, str) or not DAY.fullmatch(x):
        raise ValueError(f'receipt window.{name} must be an ISO date YYYY-MM-DD')
    try:
        return date.fromisoformat(x)
    except ValueError:
        raise ValueError(f'receipt window.{name} {x!r} is not a calendar date') from None


def receipt(x, exists=None) -> dict:
    """The review receipt of a brief or ideas post, cleaned, or ValueError naming what is wrong. ``exists(kind, id)``
    (``evidence_exists``) answers True/False for the ids it can check cheaply and None for the rest, which are
    checked for syntax only; an id it answers False for is refused."""
    if not isinstance(x, dict):
        raise ValueError('receipt must be an object')
    if len(json.dumps(x)) > RECEIPT_MAX_BYTES:
        raise ValueError(f'receipt is over {RECEIPT_MAX_BYTES} bytes')
    missing, extra = [k for k in RECEIPT_KEYS if k not in x], sorted(set(x) - set(RECEIPT_KEYS))
    if missing or extra:
        raise ValueError(f'receipt needs exactly {list(RECEIPT_KEYS)}' + (f'; missing {missing}' if missing else '')
                         + (f'; unknown {extra}' if extra else ''))
    nxt = x['next']
    if not isinstance(nxt, dict) or nxt.get('kind') not in RECEIPT_NEXT or set(nxt) - {'kind', 'detail'}:
        raise ValueError(f"receipt next must be {{kind: {'|'.join(RECEIPT_NEXT)}, detail}}")
    ids = x['evidence_ids']
    if not isinstance(ids, list) or len(ids) > RECEIPT_MAX_IDS:
        raise ValueError(f'receipt evidence_ids must be a list of at most {RECEIPT_MAX_IDS} ids')
    parsed = [_evidence_id(i) for i in ids]
    if len(set(ids)) != len(ids):
        raise ValueError('receipt evidence_ids must be unique')
    if not ids and nxt['kind'] != 'unavailable':
        raise ValueError('receipt evidence_ids is empty: cite the records you read, or set next.kind to "unavailable" with the reason')
    win = x['window']
    if not isinstance(win, dict) or set(win) != {'from', 'to'}:
        raise ValueError('receipt window must be {from, to}')
    start, end = _day(win['from'], 'from'), _day(win['to'], 'to')
    if start > end:
        raise ValueError('receipt window.from is after window.to')
    if end > datetime.now(timezone.utc).date() + timedelta(days=1):
        raise ValueError('receipt window.to is in the future')
    sample = x['sample']
    if not isinstance(sample, dict) or set(sample) != {'n', 'basis'}:
        raise ValueError('receipt sample must be {n, basis}')
    n = sample['n']
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 1_000_000:
        raise ValueError('receipt sample.n must be a whole number from 0')
    out = {'evidence_ids': list(ids), 'window': {'from': start.isoformat(), 'to': end.isoformat()},
           'sample': {'n': n, 'basis': _bounded(sample['basis'], 'sample.basis', RECEIPT_BASIS_MAX)},
           'lesson': _bounded(x['lesson'], 'lesson', RECEIPT_TEXT_MAX),
           'next': {'kind': nxt['kind'], 'detail': _bounded(nxt.get('detail'), 'next.detail', RECEIPT_TEXT_MAX)}}
    for kind, ident in parsed if exists else ():
        if exists(kind, ident) is False:
            raise ValueError(f'receipt evidence id {kind}:{ident} is not recorded (unknown_id)')
    return out


def require_receipt(kind: str, doc: dict, now: datetime | None = None) -> list[str]:
    """The inbox's receipt rule for a validated ``doc``: [] when it carries a receipt or ``kind`` takes none; before
    ``RECEIPT_REQUIRED_FROM`` a missing receipt is marked on the document (``receipt_missing: true``) and returned as
    the ``receipt_missing`` warning; from then on it is a ValueError (the inbox's 400)."""
    if kind not in RECEIPT_KINDS or doc.get('receipt') is not None:
        return []
    now = now or datetime.now(timezone.utc)
    if now >= datetime.fromisoformat(RECEIPT_REQUIRED_FROM):
        raise ValueError(f'receipt missing: required on {kind} posts since {RECEIPT_REQUIRED_FROM} (docs/product/analyst-playbook.md, review receipt)')
    doc['receipt_missing'] = True
    return ['receipt_missing']


def pass_warnings(kind: str, doc: dict) -> list[str]:
    """``['no_candidates']`` for an ideas post that records no idea at all: nothing approved and nothing vetoed, same-day
    ones included. A pass in prose is never scored (the playbook's "A pass is a decision"), so the inbox says so; it is a
    warning, never a refusal, since a quiet session can leave nothing worth recording."""
    if kind != 'ideas' or any(doc.get(k) for k in ('items', 'vetoed', 'intraday', 'intraday_vetoed')):
        return []
    return ['no_candidates']


def evidence_exists(state_dir: Path):
    """``exists(kind, id)`` for ``receipt``: veto and retro ids are looked up in the recorded files (the same bounded,
    cached reads as ``/api/evidence``; read once per call of this function), True or False; an unreadable file, and
    every other kind, answer None (syntax checked only, never a refusal on the bot's own read failure)."""
    from lab.desk import evidence
    cache: dict = {}

    def exists(kind: str, ident: str):
        if kind == 'veto':
            state, src = cache.setdefault('veto', evidence.veto_state(state_dir))
            return None if src['status'] == 'failed' else ident in state['vetoes']
        if kind == 'retro':
            rows, src = cache.setdefault('retro', evidence.retro_state(state_dir))
            return None if src['status'] == 'failed' else ident in {r.get('retro_id') for r in rows}
        return None
    return exists


LEARNING_VETOES, LEARNING_RETROS = 20, 8


def learning(state_dir: Path, now: datetime | None = None, scorecard: dict | None = None) -> dict:
    """What the analyst reads before filling a receipt, in ``/api/desk`` at ``analyst.learning`` (its token does not
    open ``/api/evidence``): the newest recorded vetoes with their hypothetical scores and the analyst's veto
    statistics, the newest retros, each with the receipt id to cite, and its own last receipt. Per-version forecast
    records are ``scorecards.ai_vs_market.by_version`` in the same payload. Hypothetical, never P&L. ``scorecard`` is
    served as given: the AI-ideas scorecard ``terminal/service.py`` ``slim_ai_ideas`` builds once (null without one)."""
    from lab.analyst import review_calls, vetoes as vt
    from lab.desk import evidence
    state, v_src = evidence.veto_state(state_dir)
    rows, r_src = evidence.retro_state(state_dir)
    scores = state['scores']
    recent = sorted(state['vetoes'].values(), key=lambda r: str(r.get('decided_at')))[-LEARNING_VETOES:][::-1]
    veto_rows = []
    for r in recent:
        sc = scores.get(r['veto_id']) or {}
        provenance = vt.score_provenance(r, sc)
        veto_rows.append({'id': f"veto:{r['veto_id']}", 'decided_at': r.get('decided_at'), 'idea_id': r.get('idea_id'),
                          'symbol': r.get('symbol'), 'side': r.get('side'), 'reason_code': r.get('reason_code'),
                          'score_status': sc.get('status') or 'pending', 'return_pct': sc.get('return_pct'),
                          'would_have_lost': sc.get('would_have_lost'), 'score_provenance': provenance,
                          'score_legacy': provenance['status'] == 'legacy', 'scorer_version': sc.get('scorer_version'),
                          'carried_from': provenance['carried_from']})
    retro_rows = [{'id': f"retro:{r['retro_id']}", 'subject': r.get('subject'), 'period': r.get('period'), 'verdict': r.get('verdict'),
                   'sample_n': (r['sample'] if isinstance(r.get('sample'), dict) else {}).get('n'),
                   'proposal': r.get('proposal'), 'created_at': r.get('created_at')} for r in rows[-LEARNING_RETROS:][::-1]]
    return {'vetoes': {'status': v_src['status'], 'reason': v_src.get('reason'), 'recorded_since': state.get('started'),
                       'analyst': vt.summary(state, now)['analyst'] if state['vetoes'] else None, 'recent': veto_rows,
                       'basis': vt.BASIS},
            'retros': {'status': r_src['status'], 'reason': r_src.get('reason'), 'recent': retro_rows},
            'scorecard': scorecard,
            'forecast_versions': 'scorecards.ai_vs_market.by_version (cite a row as forecast:<its key>)',
            'position_calls': review_calls.read(state_dir), 'last_receipt': last_receipt(),
            'guidance': {'min_reward_risk_ratio': MIN_REWARD_RISK_RATIO, 'alpha_pillars': list(ALPHA_PILLARS),
                         'passivity_warning': ('Passing on every candidate produces zero alpha. When a setup '
                                               'aligns with >= 2 Alpha Pillars and satisfies >= 1.5R asymmetry, '
                                               'approve it.')}}


def last_receipt() -> dict | None:
    """The newest stored brief or ideas receipt as ``{kind, at, receipt}``, or None (posts before receipts have none)."""
    docs = [(kind, load(kind)) for kind in RECEIPT_KINDS]
    found = [(d['at'], kind, d['receipt']) for kind, d in docs if isinstance(d, dict) and isinstance(d.get('receipt'), dict) and d.get('at')]
    if not found:
        return None
    at, kind, rec = max(found)
    return {'kind': kind, 'at': at, 'receipt': rec}


def validate(kind: str, body: dict, ai_book: dict | None = None, exists=None, now: datetime | None = None,
             enforce_asymmetry: bool = False, market: dict | None = None, assets: dict | None = None,
             max_vetoes: int | None = None) -> dict:
    """A document the analyst posted, cleaned, or ValueError. ``ai_book`` (the journal's ``ai_ideas``, passed by the
    inbox) lets reviews be checked against the AI ideas they name (``_check_ai_exits``): the offending items are
    left out and listed in the document's ``rejected``; without a book that check is skipped. A brief or ideas post's
    ``receipt``, when present, is validated (``receipt``; ``exists`` checks its veto and retro ids) and stored as
    ``receipt``; whether one is required is the inbox's rule (``require_receipt``). ``now`` (an aware time; default the
    clock) is when an ideas post arrived: it stamps the document and binds its same-day ideas to their session. A naive
    ``now`` is refused (ValueError, whatever the kind): it would be read in the host's time zone, so 15:00 meant as New
    York time on a UTC+3 machine would be 12:00 UTC and accepted before the entry cutoff (#541). ``market``
    ({symbol: Alpaca stock snapshot}), when given, checks each Alpaca idea's price (``price_checked``) at ``now``; the
    refused ones leave ``items`` and ``vetoed`` and are listed in the document's ``price_refused``. ``assets``
    ({symbol: Alpaca asset record}), when given, checks each Alpaca short idea's borrow (``borrow_checked``); the
    refused ones leave ``items`` and ``vetoed`` and are listed in ``borrow_refused``. ``max_vetoes`` (the inbox passes
    ``MAX_VETOED_IDEAS``) refuses an ideas post with more vetoed ideas than that, same-day ones included."""
    if now is not None and not _aware(now):
        raise ValueError('now must be a timezone-aware datetime (a naive time would be read in the host\'s time zone)')
    if not isinstance(body, dict):
        raise ValueError('body must be a JSON object')
    if kind in RECEIPT_KINDS and body.get('receipt') is not None:
        return {**validate(kind, {k: v for k, v in body.items() if k != 'receipt'}, ai_book, now=now,
                           enforce_asymmetry=enforce_asymmetry, market=market, assets=assets, max_vetoes=max_vetoes),
                'receipt': receipt(body['receipt'], exists)}
    if kind == 'brief':
        return {**_brief(body), 'at': _now(), 'source': 'analyst', **provenance(body, BRIEF_MODEL_LABEL)}
    if kind == 'ideas':
        # The post's stamp, and the instant its same-day ideas are bound to (``_now`` without an explicit time).
        stamp = _now() if now is None else now.astimezone(timezone.utc).isoformat(timespec='seconds')
        now = datetime.fromisoformat(stamp) if now is None else now.astimezone(timezone.utc)
        session = _once(lambda: intraday_session(now))
        items = [_idea(i, n, session, enforce_asymmetry=enforce_asymmetry) for n, i in enumerate(_list(body.get('items'), 'items'))]
        items, price_refused = price_checked(items, market, now) if market is not None else (items, None)
        items, borrow_refused = borrow_checked(items, assets) if assets is not None else (items, None)
        same_day = [i for i in items if i.get('horizon') == INTRADAY]
        items = [i for i in items if i.get('horizon') != INTRADAY]
        if sum(i['venue'] == 'alpaca' for i in items) > MAX_ALPACA_IDEAS or sum(i['venue'] == 'kalshi' for i in items) > MAX_KALSHI_IDEAS:
            raise ValueError('too many ideas')
        vetoed = sum(i['risk_check']['verdict'] == 'veto' for i in items + same_day)
        if max_vetoes is not None and vetoed > max_vetoes:
            raise ValueError(f'at most {max_vetoes} vetoed ideas per post ({vetoed} posted)')
        if len(same_day) > MAX_INTRADAY_IDEAS:
            raise ValueError(f'at most {MAX_INTRADAY_IDEAS} intraday ideas per post, vetoed ones included ({len(same_day)} posted)')
        ids = [i['id'] for i in items + same_day]
        if len(set(ids)) != len(ids):  # ideas are keyed by id: a duplicate would silently replace another idea
            raise ValueError('idea ids must be unique')
        tickers = [i['ticker'] for i in items if i['venue'] == 'kalshi']
        if len(set(tickers)) != len(tickers):
            raise ValueError('one Kalshi idea per ticker')
        symbols = [i['symbol'] for i in same_day]
        if len(set(symbols)) != len(symbols):  # a long and a short in one name would net out on the same account
            raise ValueError('one intraday idea per symbol per post')
        # Vetoed ideas are kept (the veto rate is part of the analyst's record) but never traded.
        doc = {'at': stamp, **provenance(body), 'summary': str(body.get('summary') or '')[:600],
               'items': [i for i in items if i['risk_check']['verdict'] == 'approve'],
               'vetoed': [i for i in items if i['risk_check']['verdict'] == 'veto'],
               **({} if price_refused is None else {'price_refused': price_refused}),
               **({} if borrow_refused is None else {'borrow_refused': borrow_refused})}
        if same_day:  # kept apart from items: the multi-day sleeve and its veto record never see them
            doc.update(intraday=[i for i in same_day if i['risk_check']['verdict'] == 'approve'],
                       intraday_vetoed=[i for i in same_day if i['risk_check']['verdict'] == 'veto'])
        return doc
    if kind == 'reviews':
        items = []
        for r in _list(body.get('items'), 'items'):
            if not isinstance(r, dict):
                raise ValueError('each review must be an object')
            verdict = r.get('verdict')
            if verdict not in ('keep', 'watch', 'exit', 'orphan'):
                raise ValueError('verdict must be keep/watch/exit/orphan')
            item = {'venue': str(r.get('venue') or '').strip().lower()[:20], 'symbol': str(r.get('symbol') or '')[:60],
                    'verdict': verdict, 'why': _text(r.get('why'), 500)}
            # Optional: which book the reviewed position belongs to. Only an exit review marked for the
            # AI-ideas sleeve (``sleeve: 'ai-ideas'`` and/or the idea's ``idea_id``) closes an AI idea (lab.trading.live).
            for field, limit in (('sleeve', 40), ('idea_id', 80)):
                if r.get(field) is not None:
                    if not isinstance(r[field], str) or not r[field].strip():
                        raise ValueError(f'review {field} must be a non-empty string')
                    item[field] = r[field].strip()[:limit].lower() if field == 'sleeve' else r[field].strip()[:limit]
            items.append(item)
        items = items[:80]
        try:  # the check is advisory to the bot: a journal it cannot read skips it rather than refusing the post
            rejected = _check_ai_exits(items, ai_book) if isinstance(ai_book, dict) else []
        except Exception:
            rejected = []
        bad = {r['index'] for r in rejected}
        return {'at': _now(), **provenance(body), 'summary': str(body.get('summary') or '')[:600],
                'items': [r for n, r in enumerate(items) if n not in bad], 'rejected': rejected}
    raise ValueError('unknown kind')


def tally_rejected(doc: dict) -> dict:
    """Stamp a reviews document with ``rejected_total``: the previous post's total plus this post's rejected items,
    so the count survives posts that follow each other faster than the bot reads them."""
    previous = load('reviews') or {}
    doc['rejected_total'] = int(previous.get('rejected_total') or 0) + len(doc.get('rejected') or [])
    return doc


def save(kind: str, doc: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / f'{kind}.json.tmp'
    tmp.write_text(json.dumps(doc))
    tmp.replace(STATE / f'{kind}.json')
    with (STATE / 'history.jsonl').open('a') as f:  # every document is kept for learning
        f.write(json.dumps({'kind': kind, **doc}) + '\n')


def load(kind: str, max_age_hours: float | None = None, now: datetime | None = None) -> dict | None:
    try:
        doc = json.loads((STATE / f'{kind}.json').read_text())
    except (OSError, ValueError):
        return None
    if max_age_hours is not None:
        age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(doc['at'])
        if age > timedelta(hours=max_age_hours):
            return None
    return doc


def kalshi_forecasts() -> list[dict]:
    """Analyst Kalshi ideas in the shape of lab/forecasts/forecasts.json entries (for the scanner)."""
    doc = load('ideas', max_age_hours=36)
    out = []
    for i in (doc or {}).get('items', []):
        if i['venue'] == 'kalshi':
            # One forecast per market, versioned by its numbers: the scanner fires one signal per (id, version),
            # so reposting an unchanged view (a new post time, or a new idea id) must not open another demo bet.
            out.append({'id': f"analyst-{i['ticker']}", 'market': i['ticker'], 'question': i['question'], 'probability': i['probability'],
                        'low': i['low'], 'high': i['high'], 'thesis': i['thesis'], 'sources': [{'url': u} for u in i['sources']],
                        'author': 'desk analyst', 'idea_id': i['id'], 'updated_at': doc['at'], 'review_by': doc['at'][:10],
                        'version': f"analyst:{i['probability']:g}:{i['low']:g}:{i['high']:g}", 'status': 'active'})
    return out


def describe(kind: str, doc: dict) -> str:
    missing = '; no review receipt' if doc.get('receipt_missing') else ''
    if kind == 'brief':
        return f"Desk analyst wrote the market brief: {doc['headline']}{missing}"
    if kind == 'ideas':
        a = [f"{i['side']} {i['symbol']}" for i in doc['items'] if i['venue'] == 'alpaca']
        k = [f"{i['ticker']} {i['probability']:.0%}" for i in doc['items'] if i['venue'] == 'kalshi']
        s = [f"{i['side']} {i['symbol']}" for i in doc.get('intraday') or []]
        return (f"Desk analyst posted {len(doc['items']) + len(s)} ideas" + (f"; Alpaca: {', '.join(a)}" if a else '')
                + (f"; Kalshi: {', '.join(k)}" if k else '')
                + (f"; same-day for {doc['intraday'][0]['session_date']}: {', '.join(s)}" if s else '') + missing)
    counts = {}
    for r in doc['items']:
        counts[r['verdict']] = counts.get(r['verdict'], 0) + 1
    rejected = len(doc.get('rejected') or [])
    return ('Desk analyst reviewed the open positions: ' + ', '.join(f'{n} {v}' for v, n in counts.items())
            + (f'; {rejected} exit review{"s" if rejected != 1 else ""} rejected (no matching AI idea)' if rejected else ''))
