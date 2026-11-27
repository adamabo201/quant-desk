"""The desk brief: what the market is doing, why, and what it means for our book.

Two writers, one shape:
* ``compose`` (always available): a plain, data-driven brief from the intel snapshot, the market
  read (``lab.desk.regime``: regime, gauges, the bot's trend leanings and plan) and the bot's own state.
  No model, no cost. Served as ``source: 'data'`` with ``DATA_LABEL``.
* ``write_with_claude``: Claude writes the same JSON shape from the same facts, grounded only in the headlines we
  pass in (each point cites them by number), so it summarises rather than invents. It is a paid API call, so it is
  bounded (#370) and off unless all of these hold (``config``):
  - ``BRIEF_AI=on``: the key alone never enables it. ``ANTHROPIC_API_KEY`` must be present; only its presence is
    checked here (the SDK reads it; nothing here keeps, logs or serves it).
  - ``BRIEF_AI_DAILY_USD`` and ``BRIEF_AI_MONTHLY_USD`` are positive amounts: the spend caps. Unset or invalid is an
    unknown allowance and disables paid attempts; the code grants no allowance of its own.
  - ``BRIEF_MODEL`` is unset or ``ALLOWED_MODEL``. Naming another model disables the path. No server-side fallback is
    requested, and an answer from any other model is rejected and blocks paid attempts until the next UTC month.
  Bounds, declared below: the serialized facts message is at most ``MAX_INPUT_BYTES`` (larger facts skip the attempt,
  never truncated); the answer is at most ``MAX_OUTPUT_TOKENS`` and ``MAX_OUTPUT_BYTES`` and must match ``SCHEMA``; one
  request per attempt (``TIMEOUT_SECONDS``, the SDK's retries off); ``MAX_IN_FLIGHT`` attempt at a time, per process
  and across restarts (the ledger's in-flight mark); at most ``MAX_ATTEMPTS_PER_DAY``; attempts no closer than
  ``BRIEF_MINUTES`` (30) while US markets trade and ``CLOSED_MINUTES`` (90) otherwise; a failure cools down for
  ``FAILURE_COOLDOWN_MINUTES``, doubling per consecutive failure up to ``MAX_COOLDOWN_MINUTES``.
  Spend: before an attempt its worst case (``worst_case_usd``: every request byte as a cache-write token, plus
  ``MAX_OUTPUT_TOKENS``) is reserved against both caps; an attempt starts only if the reservation fits both. When the
  response reports its token usage the reservation becomes the priced cost (``PRICES_USD_PER_MTOK``); when it does not
  (a timeout, a crash or restart mid-call, an unpriced model) the worst case stays charged. A priced cost above its
  reservation also blocks paid attempts until the next UTC month, and so does a response from the one model whose
  usage is missing or malformed (a required count absent, or any count not a whole number from 0 to
  ``MAX_REPORTED_TOKENS``): that usage is unknown, never zero, and the worst case stays charged.
  The attempt runs on its own thread and ``refresh`` waits at most ``wait`` seconds for it, so the scheduler never
  waits on the API. Receipts (the last ``MAX_RECEIPTS``) and daily totals (``KEEP_DAYS``) live in ``brief_ai.json``
  next to ``brief.json`` on the state volume (``LAB_LIVE_DIR``), so the caps hold per environment, not per API key.
  A missing ledger starts empty unless ``brief.json`` holds a Claude-written brief: that is lost accounting, not a new
  budget, so paid attempts stay off (``ledger_missing``, #463 SB-1). An unreadable, malformed or inconsistent one
  (``_read_ledger``: a time past what the writer could set, this month's daily totals below their receipts, an
  in-flight receipt the mark does not name, a block its receipts imply but it lacks) disables paid attempts and is
  never overwritten, so a counter is never reset silently. So does an unreadable ``brief.json`` (``_read_cached``).

Shape: {at, source: 'data'|'claude', label, model, headline, sentiment, points: [{title, detail, refs}],
standouts: [{symbol, why}], our_book, watch: [{what, when, why}], sources: [{n, headline, url}], ai}. ``ai``
(``_view``) says whether paid attempts are on, why the brief is or is not AI-written now, and the spend so far.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.core import fsio
from lab.core.clock import now as _utcnow
from lab.data.loaders import ROOT

STATE = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'brief.json'
BRIEF_MINUTES = int(os.environ.get('BRIEF_MINUTES', 30))
CLOSED_MINUTES = 90

# The paid path's declared bounds (#370). Changing one is a change to the brief's spending policy.
ALLOWED_MODEL = 'claude-opus-5'   # the one model; not upgraded silently, never substituted
MAX_INPUT_BYTES = 48_000          # the serialized facts message (UTF-8 bytes)
MAX_OUTPUT_TOKENS = 4_000         # max_tokens: the whole answer, thinking included
MAX_OUTPUT_BYTES = 32_000         # the answer's text
TIMEOUT_SECONDS = 90.0            # per request (connect: CONNECT_TIMEOUT_SECONDS)
CONNECT_TIMEOUT_SECONDS = 10.0
SDK_MAX_RETRIES = 0               # the SDK's own retries (default 2) are off: one attempt is at most one request
MAX_IN_FLIGHT = 1                 # attempts in flight at once (the ledger holds one in-flight mark)
ATTEMPT_DEADLINE_SECONDS = 300    # an in-flight mark this old with no live worker here is abandoned (worst case kept)
FAILURE_COOLDOWN_MINUTES = 60     # after a failed attempt; doubles per consecutive failure
MAX_COOLDOWN_MINUTES = 24 * 60
MAX_ATTEMPTS_PER_DAY = 40         # per UTC day, any outcome
AI_STALE_MINUTES = 180            # an AI brief older than this is not served; the data brief is
REQUEST_OVERHEAD_TOKENS = 3_000   # a bound on what the API adds to the input (message framing, the output format)
# USD per million tokens, Anthropic first-party rates; cache_write is the 5-minute TTL rate (1.25x input).
PRICES_USD_PER_MTOK = {ALLOWED_MODEL: {'input': 5.00, 'cache_write': 6.25, 'cache_read': 0.50, 'output': 25.00}}
# A reported token count above this is a reporting error, not a price: one request under these bounds carries at most
# about 54,000 input tokens (MAX_INPUT_BYTES, the system prompt, the schema, REQUEST_OVERHEAD_TOKENS) and
# MAX_OUTPUT_TOKENS out, so the usage is unknown (worst case kept, paid attempts blocked).
MAX_REPORTED_TOKENS = 1_000_000
MAX_RECEIPTS = 60
KEEP_DAYS = 62
# The ledger's sanity bounds: values the writer can never produce, so a ledger holding one is corrupt (_read_ledger).
# A day holds at most MAX_ATTEMPTS_PER_DAY attempts, each charged at most about 37 USD (MAX_REPORTED_TOKENS per count).
LEDGER_MAX_USD = 10_000.0         # a day's charged total or one reservation
LEDGER_MAX_COUNT = 100_000        # attempts, failures, unknown-usage counts, consecutive failures
# How far ahead of this clock a persisted time may lie (another host's clock, a deploy's overlap); anything later is
# corrupt (#463 F1/F2): a future time would hold the cadence, a cooldown or an in-flight mark under a misleading state.
CLOCK_SKEW_SECONDS = 120
LEDGER_USD_TOLERANCE = 1e-9       # float rounding between a day's running total and the sum of its receipts

DATA_LABEL = "Data-only brief: computed from the desk's own numbers and headlines; no model wrote it."
AI_LABEL = f'AI-written ({ALLOWED_MODEL}) from the same facts and numbered headlines; a summary, not a signal.'
REASONS = {
    'off': 'BRIEF_AI is not on: the data-only brief is served and no paid call is made',
    'no_key': 'BRIEF_AI=on but ANTHROPIC_API_KEY is not set',
    'model_not_allowed': f'BRIEF_MODEL names a model other than {ALLOWED_MODEL}; no other model is used',
    'allowance_unknown': 'BRIEF_AI_DAILY_USD and BRIEF_AI_MONTHLY_USD must both be positive amounts; '
                         'an unknown allowance makes no paid call',
    'ledger_unreadable': 'the spend ledger or cached AI brief has invalid or inconsistent persisted state; paid calls stay off '
                         'and neither is reset',
    'ledger_missing': 'brief.json holds an AI-written brief but the spend ledger brief_ai.json is missing (a lost file or a '
                      'partial restore); paid calls stay off until the ledger is restored or brief.json is removed on purpose',
    'ledger_unwritable': 'the spend ledger could not be written, so no attempt was reserved',
    'blocked': 'paid calls are blocked until the next UTC month (see blocked)',
    'in_flight': 'an attempt is in flight',
    'cooldown': 'the last attempt failed; the next waits for cooldown_until',
    'waiting': 'the last attempt is recent; the next is due at next_attempt_after',
    'attempt_cap': f'{MAX_ATTEMPTS_PER_DAY} attempts today (UTC)',
    'input_too_large': f'the facts exceed {MAX_INPUT_BYTES} bytes and are not truncated',
    'exhausted_daily': "today's cap does not cover the next attempt's worst case",
    'exhausted_monthly': "this month's cap does not cover the next attempt's worst case",
    'written': 'an attempt wrote this brief just now',
    'failed': 'the attempt started this cycle failed',
}

SYSTEM = """You write the market brief for a trading desk's terminal: an automated paper-trading bot that
trades US ETFs and crypto on Alpaca and event contracts on Kalshi. Readers are the desk's owner, who
wants to know in under a minute what is moving markets, why, and what it means for the bot's book.

Rules:
- Use only the facts in the JSON you are given. Every point must be supported by the numbers or by
  the numbered headlines; cite headlines by their number in `refs`. Do not add outside knowledge,
  prices, dates or causes that the facts do not contain. If the facts do not explain a move, say the
  cause is unclear rather than guessing.
- Lead with what matters most today across assets (equities, rates, dollar, commodities, crypto),
  then the big single-name stories, then what it means for our positions and orders.
- Be concrete and brief: numbers with units and signs, no filler, no advice to the reader, no
  predictions beyond what markets themselves price (Kalshi/Polymarket probabilities are facts you may quote).
- `our_book` must mention the positions or P&L that are actually moving, by name, and anything the
  bot did or is about to do (orders, stops, sessions) when it is in the facts.
- `watch` lists the next scheduled catalysts from the calendar with why they matter for our book.
- `market_read` is the bot's own read: a transparent risk-on/off score, VIX and fear & greed, its trend rules'
  leanings and today's planned orders. `plan_clause` states the next orders by session, each with its own time, or why
  there are none: never say the sleeves are on target unless it does. Quote them as the bot's signals, never as
  forecasts. A leaning is computed on
  completed daily closes through its `signal_session`; its `intraday` value is today's unfinished session and its
  `extended` value a trade printed outside regular hours: call them intraday or outside regular hours, never the bot's
  signal. ETFs (`asset_class` etf) follow the NYSE calendar and crypto the UTC day, so their sessions can differ (on a
  Monday: ETFs through Friday, crypto through Sunday); name each one's session.
- `market_read.sentiment` is the sentiment analyst's read of positioning in stocks and crypto: a `mood`, a `headline`,
  the current readings each with what it means (`why`), the `tension` between readings, `history` (what the market did
  next the last times its lead reading sat this far out) and `watch`. Describe sentiment with the mood and the readings
  behind it; never quote a fear & greed number on its own (those are aggregators' composites, a cross-check only).
  The brief's `sentiment` field is the stocks mood when it is known, else the tape (Risk-on, Risk-off, Mixed).
- `market_read.held_moves` splits each held stock or ETF's move since the previous close into the points its usual
  sensitivity to the S&P 500, long Treasuries, the dollar and oil explains and its own residual. A name that "moved with
  the market" needs no news of its own: say which factor moved it.
- `market_read.sectors` is the sector rotation from the SPDR sector ETFs' completed sessions: the 21-session leaders and
  laggards against SPY, the sectors under their 200-day average and runs of 4 or more sessions one way. Quote a run or a
  rotation from it, never from memory.
- A standout with a `filing` and no headline moved on that SEC filing: name it ("filed an 8-K with results") and
  never write "no news" for it. `filing_status` 'none in the move window' means the filings were checked and none
  explains the move; 'unavailable' means they could not be checked, so the cause is unknown, not absent.
- A `calendar` row with a `nowcast` carries the public model's number for that release (the Cleveland Fed for CPI and
  PCE, the Atlanta Fed's GDPNow for GDP). Quote it as that model's, beside Kalshi's central estimate; never call it the
  consensus.
- `fed` is the FOMC clock (the next statement and its blackout, when policymakers stop speaking on policy) and the
  Board members' policy remarks coming up, from the Fed's own calendar. In the blackout, a Fed move in markets comes
  from data, not from Fed speak.
- `prints` is the latest official print of each macro series (CPI, PCE, PPI, payrolls, unemployment, retail sales,
  claims) with the period it describes. Quote a number from it, never from memory, and name the period.
- `rates` reads the Treasury curve, the 10-year's real yield and breakeven, and the credit spreads: first the week's move
  in words (bull or bear steepener or flattener, what led the 10-year, where credit sits in its year), then each level
  with its week and month change in basis points. Use these words for a rates move, not "yields rose".
- `dollar` reads the dollar and commodities: the broad dollar, EUR/USD and USD/JPY, WTI and Brent with their spread,
  Henry Hub gas, copper against a year ago and the ECB deposit rate. Use it for any cross-asset, oil or FX call, and
  name the move against its year (at the top or bottom of its year) rather than a bare price.
- `drivers` is the economy data a live sleeve trades on today (the credit spread against the level that flips the
  credit filter between SPY and BIL). When our book holds that sleeve's SPY or BIL, `our_book` names it.
- `macro_flags` lists, ranked, the macro readings that are unusual today (a level at the edge of its year, a large
  week's move, a threshold crossed). When it is not empty, its first line belongs in the lead if it bears on today's
  moves; when it is empty, macro was ordinary: do not invent a macro story.
- `new_prints` lists the official series that printed in the last 24 hours (first seen time and agency). Read those
  numbers before writing about the economy, and name the print when it moved today's markets."""

TAPES = ('Risk-on', 'Risk-off', 'Mixed')  # lab.desk.regime.tape: the regime label as today's tape
# lab.desk.sentiment's stock mood (positioning), preferred when known; 'Unknown' is not a mood to report
MOODS = ('Fearful', 'Cautious', 'Balanced', 'Confident', 'Complacent', 'Euphoric', 'Split')
# #2072: the word when the tape is Unknown (a stalled or missing market read) and there is no mood: the truth is
# unknown, so never the read's possibly stale regime label or a default 'Mixed'
UNKNOWN = 'Unknown'

SCHEMA = {
    'type': 'object',
    'properties': {
        'headline': {'type': 'string'},
        'sentiment': {'type': 'string', 'enum': [*TAPES, *MOODS, UNKNOWN]},
        'points': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'title': {'type': 'string'}, 'detail': {'type': 'string'}, 'refs': {'type': 'array', 'items': {'type': 'integer'}}},
            'required': ['title', 'detail', 'refs'], 'additionalProperties': False}},
        'standouts': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'symbol': {'type': 'string'}, 'why': {'type': 'string'}}, 'required': ['symbol', 'why'], 'additionalProperties': False}},
        'our_book': {'type': 'string'},
        'watch': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'what': {'type': 'string'}, 'when': {'type': 'string'}, 'why': {'type': 'string'}},
            'required': ['what', 'when', 'why'], 'additionalProperties': False}},
    },
    'required': ['headline', 'sentiment', 'points', 'standouts', 'our_book', 'watch'],
    'additionalProperties': False,
}


def _kalshi_value(balance: dict | None) -> float | None:
    """The Kalshi demo account's value: ``equity_usd`` (cash + positions, ``kalshi_trader.account_view``), else cash."""
    b = balance or {}
    return b.get('equity_usd', b.get('total_usd'))


def facts(intel: dict, account: dict, kalshi: dict, activity: list[dict], forecasts: list[dict], market_read: dict | None = None,
          nowcast: dict | None = None, fed_read: dict | None = None, prints_read: dict | None = None,
          rates_read: dict | None = None, dollar_read: dict | None = None, drivers: list | None = None) -> dict:
    """Compact, model-ready facts (numbers rounded, lists capped) shared by both writers. ``market_read``
    (``lab.desk.regime``) adds the risk regime, VIX and fear & greed, the bot's trend leanings and today's plan. A CPI, PCE
    or GDP release in the calendar gets the public nowcast for it (``lab.macro.nowcasts``; ``nowcast`` injects the read), and
    ``fed`` carries the FOMC clock and the Board's policy remarks ahead (``lab.macro.fed``; ``fed_read`` injects the read), and
    ``prints`` the latest official macro prints (``lab.macro.prints``; ``prints_read`` injects the read), and ``rates`` the
    curve, real yields, breakevens and credit spreads with the week's move in words (``lab.macro.rates``; ``rates_read``), and
    ``dollar`` the dollar, oil, gas, copper and the ECB (``lab.macro.dollar``; ``dollar_read``); ``macro_flags`` ranks what is
    unusual across those three (``lab.macro.flags``, no network); ``drivers`` the economy data that sets a live
    sleeve's target today (``lab.macro.drivers``; ``drivers`` injects the rows), the only macro read an order depends on.
    Only the macro reads the desk analyst cites are here: in its 139 posts to 2026-10-23 it cited
    prints, the Fed, yields and oil or the dollar, and never liquidity, expectations, the labor, consumer, conditions,
    industry, money or growth boards, or auctions (once). Those stay on ``/api/macro`` and their own endpoints."""
    from lab.macro import dollar, fed, drivers as macro_drivers, flags as macro_flags, nowcasts, prints, rates
    from lab.desk.intel import central_detail, fresh_change  # the parameter ``intel`` shadows the module
    from lab.desk.regime import brief_facts
    calendar = (intel.get('calendar') or [])[:6]
    if nowcast is None and nowcasts.enabled() and any(nowcasts.kind(c.get('label')) for c in calendar):
        nowcast = nowcasts.read()
    if fed_read is None and fed.enabled():
        fed_read = fed.read()
    if prints_read is None and prints.enabled():
        prints_read = prints.read()
    if rates_read is None and rates.enabled():
        rates_read = rates.read()
    if dollar_read is None and dollar.enabled():
        dollar_read = dollar.read()
    if drivers is None and prints.enabled():  # the same served-process gate as the reads above
        from lab.macro.board import _drivers
        drivers = _drivers(datetime.now(timezone.utc))
    rnd = lambda x, n=2: round(x, n) if isinstance(x, (int, float)) else None
    news = [n for n in (intel.get('news') or []) if n.get('importance', 1) >= 2][:14]
    sources = [{'n': i + 1, 'headline': n['headline'], 'symbols': n.get('symbols'), 'category': n.get('category'),
                'url': n.get('url'), 'held': n.get('held')} for i, n in enumerate(news)]
    positions = account.get('positions') or []
    alpaca_failed = account['account'] if isinstance(account.get('account'), dict) and account['account'].get('error') else None
    movers = sorted(positions, key=lambda p: -abs(p.get('unrealized_intraday_pl') or 0))[:6]
    marks = {}
    for f in forecasts or []:
        m = (f.get('marks') or [{}])[-1]
        if f.get('status') == 'active':
            marks[f.get('question')] = {'ai': f.get('probability'), 'kalshi_bid': m.get('bid'), 'kalshi_ask': m.get('ask'),
                                        'polymarket': m.get('ext_p')}
    return {
        'at': datetime.now(timezone.utc).isoformat(timespec='minutes'), 'session': intel.get('session'), 'tape': intel.get('sentiment'),
        # lab.desk.intel.fresh_change: a row whose pair is not this session's reads null, never as today's move (#500)
        'cross_asset': {g['name']: {r['label']: rnd(fresh_change(r)) for r in g['rows']}
                        for g in (intel.get('overview') or {}).get('groups', [])},
        'standouts': [{'symbol': s['symbol'], 'change_pct': rnd(s['change_pct'], 1), 'volume_pace': rnd(s.get('volume_pace'), 1),
                       # lab.desk.intel.change_pair: a move that is not the current session's says whose it is (#500)
                       **({k: s.get(k) for k in ('pair_status', 'price_session', 'ref_session')}
                          if s.get('pair_status') not in (None, 'valid') else {}),
                       'held': s.get('held'), 'headline': s.get('headline'),
                       # lab.desk.intel.standouts: why a row has no headline ('no causal headline found', 'news unavailable', ...)
                       **({'story_status': s['story_status']} if s.get('story_status') else {}),
                       # lab.desk.intel._attach_filings: the SEC filing inside the move window when no headline explains it
                       **({'filing': {k: s['filing'].get(k) for k in ('what', 'accepted', 'url')}} if s.get('filing') else {}),
                       **({'filing_status': s['filing_status']} if s.get('filing_status') else {})}
                      for s in (intel.get('standouts') or [])[:8]],
        'headlines': sources,
        'calendar': [{'what': c['label'], 'when': c['at'], 'market_central_estimate': c.get('central'),
                      'market_central_detail': central_detail(c),  # lab.desk.intel: the wording fits the market's basis
                      **({'nowcast': t} if (t := nowcasts.for_release(c['label'], nowcast)) else {})} for c in calendar],
        'our_book': {
            # #129: a failed Alpaca read is unknown too: null figures with the error, never an empty account's 0
            'alpaca': ({'equity': None, 'day_change': None, 'positions': None, 'open_pl': None, 'biggest_today': [],
                        **{k: alpaca_failed.get(k) for k in ('error', 'failed_at', 'last_good_at')}}
                       if alpaca_failed else
                       {'equity': (account.get('account') or {}).get('equity'), 'day_change': (account.get('account') or {}).get('dayChangeUSD'),
                        'positions': len(positions), 'open_pl': rnd(sum(p.get('unrealized_pl') or 0 for p in positions)),
                        'biggest_today': [{'symbol': p['symbol'], 'side': p.get('side'), 'today': rnd(p.get('unrealized_intraday_pl')),
                                           'open': rnd(p.get('unrealized_pl'))} for p in movers]}),
            # a failed read is unknown, not an empty account: null counts and P&L, with the error
            'kalshi_demo': ({'balance': None, 'positions': None, 'open_pl': None, 'resting_orders': None, 'error': kalshi['error'],
                             **{k: kalshi[k] for k in ('failed_at', 'last_ok_at') if kalshi.get(k)}}
                            if kalshi.get('error') else
                            {'balance': _kalshi_value(kalshi.get('balance')), 'positions': len(kalshi.get('positions') or []),
                             'open_pl': rnd(sum(p.get('pnl') or 0 for p in kalshi.get('positions') or [])),
                             'resting_orders': len(kalshi.get('resting_orders') or [])}),
            'recent_actions': [e['message'][:180] for e in activity if e.get('kind') in ('trade', 'settlement', 'alert')][:8],
        },
        'prediction_markets': marks,
        'market_read': brief_facts(market_read),
        'drivers': macro_drivers.brief_text(drivers) if drivers is not None else 'unavailable',
        'fed': fed.brief_text(fed_read),
        'prints': prints.brief_text(prints_read),
        'rates': rates.brief_text(rates_read),
        'dollar': dollar.brief_text(dollar_read),
        'new_prints': _new_prints(prints_read, rates_read, dollar_read),
        'macro_flags': macro_flags.brief_text(macro_flags.flags(rates_read, prints_read=prints_read, dollar_read=dollar_read)),
    }


def _new_prints(prints_read, rates_read, dollar_read) -> list[str]:
    """``new_prints``: the brief's macro series that printed in the last 24 hours (``lab.macro.board.seen_prints``), in words;
    tracked only in the served process ([] otherwise)."""
    from lab.macro import board as macro
    if not macro.enabled():
        return []
    reads = {'prints': prints_read, 'rates': rates_read, 'dollar': dollar_read}
    return macro.new_text(macro.seen_prints(reads, datetime.now(timezone.utc)))


def _move(x) -> str:
    return 'n/a' if x is None else f'{x:+.1f}%'


def _dated(s: dict) -> str:
    """' (on Thu Oct 22, not today)' for a standout whose pair is an earlier session's, ' (not a current move)' for any
    other pair that is not valid, '' for a current one (#500)."""
    status = s.get('pair_status')
    if status in (None, 'valid'):
        return ''
    if status == 'stale_price' and s.get('price_session'):
        return f" (on {datetime.fromisoformat(s['price_session']):%a %b %-d}, not today)"
    return ' (not a current move)'


LEAN_CLASSES = {'etf': 'ETFs', 'crypto': 'crypto'}


def _lean_sessions(leans: list[dict]) -> str:
    """The completed session each leaning's signal ends on (#7): one date when they all share it (' through D'), else per
    asset class (' (ETFs through D1; crypto through D2)': on a Monday the ETFs are through Friday and crypto, which trades
    at weekends, through Sunday). A class whose leanings end on different sessions, or a leaning without a class, names
    its assets. '' when no leaning has a session."""
    dated = [x for x in leans if x.get('signal_session')]
    days = {x['signal_session'] for x in dated}
    if len(days) <= 1:
        return f' through {days.pop()}' if days else ''
    parts = []
    for cls in (*LEAN_CLASSES, None):
        by: dict[str, list[str]] = {}
        for x in dated:
            if (x.get('asset_class') if x.get('asset_class') in LEAN_CLASSES else None) == cls:
                by.setdefault(x['signal_session'], []).append(x['asset'])
        if cls and len(by) == 1:
            parts.append(f'{LEAN_CLASSES[cls]} through {next(iter(by))}')
        else:
            parts += [f"{', '.join(names)} through {d}" for d, names in sorted(by.items(), reverse=True)]
    return f" ({'; '.join(parts)})"


def compose(f: dict) -> dict:
    """The data-only brief: always available, no model."""
    ca = f['cross_asset']
    us, rates, fx, com, crypto = (ca.get(k, {}) for k in ('US indices', 'Rates & credit', 'Dollar & FX', 'Commodities', 'Crypto'))
    mr = f.get('market_read') or {}
    regime = mr.get('regime') or {}
    lead = f"{regime['label'].capitalize()} ({regime['score']:+d}): " if isinstance(regime.get('score'), int) and regime.get('label') else ''
    headline = lead + (f"S&P 500 {_move(us.get('S&P 500'))}, Nasdaq {_move(us.get('Nasdaq 100'))}; long Treasuries {_move(rates.get('Treasuries 20y+'))}; "
                f"dollar {_move(fx.get('US dollar'))}; gold {_move(com.get('Gold'))}; bitcoin {_move(crypto.get('Bitcoin'))}")
    points = []
    if lead:
        # #503 QA: only components the score counted drive it (a stale one is left out, ``in_score: false``), and a VIX
        # that is not current is quoted with its date and status, never as today's
        reads = [f"{c['name']}: {c['why']}" for c in regime.get('components') or []
                 if c.get('read') != 'neutral' and c.get('in_score', True) is not False][:4]
        vix = mr.get('vix') or {}
        vix_status = vix.get('status') or 'ok'  # facts written before #503 carry no status
        vix_txt = (f"; VIX {vix['level']:.1f}" + (f", curve in {vix.get('curve')}" if vix_status == 'ok'
                                                  else f" ({vix_status}, as of {vix.get('as_of') or 'an unknown time'})")
                   if vix.get('level') is not None else '')
        detail = (f"Risk gauge {regime['score']:+d} of ±100 (equal-weighted, no fitted weights)" + vix_txt
                  + ('. ' + '; '.join(reads) if reads else '') + '.')
        points.append({'title': 'Regime', 'detail': detail, 'refs': []})
    leans = mr.get('leanings') or []
    sides = [f"{word}: {', '.join(x['asset'] for x in leans if x['direction'] == d)}" for d, word in (('up', 'up'), ('down', 'down'), ('flat', 'no side'))
             if any(x['direction'] == d for x in leans)]
    if sides:
        # #7: the signal is on completed daily closes; a move against a lean that is not a completed session's close is
        # named apart, as intraday or as a print outside regular hours
        through = _lean_sessions(leans)
        detail = (f"On completed daily closes{through}: " if through else '') + '; '.join(sides) + '.'
        for key, label in (('intraday', 'Intraday'), ('extended', 'Outside regular hours')):
            against = [f"{x['asset']} {x[key]['today_pct']:+.1f}% against its {x['direction']} lean" for x in leans
                       if (x.get(key) or {}).get('against_lean') and x['direction'] in ('up', 'down')
                       and x[key].get('today_pct') is not None]
            detail += f" {label}, not a signal: {', '.join(against)}." if against else ''
        points.append({'title': "Bot's trend leanings", 'detail': detail, 'refs': []})
    world = {k: v for k, v in ca.get('World', {}).items() if v is not None}  # 0.0 is a price, not a missing one
    if world:
        best, worst = max(world, key=world.get), min(world, key=world.get)
        points.append({'title': 'World markets', 'detail': f'Best {best} {_move(world[best])}, worst {worst} {_move(world[worst])}.', 'refs': []})
    sectors = ca.get('Sectors', {})
    if sectors:
        order = sorted((k for k in sectors if sectors[k] is not None), key=lambda k: -sectors[k])
        if order:
            points.append({'title': 'Sectors', 'detail': f'Leading: {order[0]} {_move(sectors[order[0]])}; lagging: {order[-1]} {_move(sectors[order[-1]])}.', 'refs': []})
    for s in f['headlines'][:4]:
        points.append({'title': (s.get('category') or 'News').capitalize(), 'detail': s['headline'], 'refs': [s['n']]})
    book = f['our_book']
    a, k = book['alpaca'], book['kalshi_demo']
    movers = ', '.join(f"{m['symbol']} {m['today']:+.2f}" for m in a['biggest_today'] if m['today'] is not None)
    # #129: a failed Alpaca read is null figures with the error, never an empty account; said so here, as for Kalshi
    # (production 2026-10-20 and 2026-10-21, 02:40-04:52 UTC each night: every brief failed on formatting the null P&L)
    our = (('Alpaca: account read failed; positions unknown' if a.get('error') or a['open_pl'] is None else
            f"Alpaca: {a['positions']} positions, open P&L {a['open_pl']:+.2f}" + (f"; moving today: {movers}" if movers else '')) +
           ('. Kalshi demo: account read failed; positions unknown.' if k.get('error') or k['open_pl'] is None else
            f". Kalshi demo: {k['positions']} positions, open P&L {k['open_pl']:+.2f}, {k['resting_orders']} resting orders."))
    orders = [p for p in mr.get('bot_plan') or [] if p.get('venue') == 'alpaca' and str(p.get('action')).split(' ')[0] in ('buy', 'sell', 'short', 'cover')]
    clause = mr.get('plan_clause')
    if isinstance(clause, str) and clause.strip():
        # #707: the read's own plan clause (``regime.plan_clause``, its summary's rule): the next orders by session with
        # each one's time, or 'no Alpaca orders planned' with what waits or is missing, 'on target' only when nothing
        # does, and 'next-session preview unavailable' without a preview
        our += f' {clause[0].upper()}{clause[1:]}.'
    elif orders:  # a read from before the plan clause was served
        our += f" Planned: {', '.join(p['action'] + ' ' + p['symbol'] for p in orders[:6])} ({orders[0].get('when')})."
    elif mr.get('bot_plan'):  # never 'on target' without the read saying so (#707)
        our += ' The read serves no next-session plan status, so the next orders are unknown.'
    mood = ((((f.get('market_read') or {}).get('sentiment') or {}).get('stocks')) or {}).get('mood')
    tape = mood if mood in MOODS else f.get('tape') if f.get('tape') in TAPES else UNKNOWN
    return {'headline': headline, 'sentiment': tape,
            'points': points,
            'standouts': [{'symbol': s['symbol'], 'why': f"{_move(s['change_pct'])}{_dated(s)}" + (
                               f": {s['headline']}" if s.get('headline') else
                               f": filed {s['filing']['what']} (no headline)" if s.get('filing') else
                               f" ({s.get('story_status') or 'no company headline found'}"
                               + (f"; SEC filings: {s['filing_status']}" if s.get('filing_status') else '') + ')')}
                          for s in f['standouts'][:6]],
            'our_book': our,
            'watch': [{'what': c['what'], 'when': c['when'],
                       # since lab.desk.intel.calendar serves official releases, a release Kalshi does not price has no estimate
                       'why': (f"{c['nowcast']}; " if c.get('nowcast') else '') + (
                           c['market_central_detail'] if c.get('market_central_detail')
                           else 'Scheduled release; no Kalshi market prices it')} for c in f['calendar'][:4]]}




# ------------------------------------------------------------------ the paid writer and its bounds (#370)

class AttemptFailed(RuntimeError):
    """An answer that is not served (another model, refused, truncated, too large, not ``SCHEMA``). ``usage`` is the
    token usage the response reported (None when it reported none), so a failed attempt is still priced."""

    def __init__(self, kind: str, detail: str = '', usage: dict | None = None, model: str | None = None):
        super().__init__(f'{kind}: {detail}' if detail else kind)
        self.kind, self.usage, self.model = kind, usage, model


def key_present() -> bool:
    """Whether ANTHROPIC_API_KEY is set. Only its presence is checked; the value is never kept, logged or served."""
    return bool(os.environ.get('ANTHROPIC_API_KEY', '').strip())


def _cap(name: str) -> float | None:
    try:
        value = float(os.environ.get(name, '').strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def config() -> dict:
    """The paid path's configuration, read at call time: ``enabled`` only with BRIEF_AI=on, the key, no other model
    named in BRIEF_MODEL and both caps; otherwise ``state`` says what is missing (``REASONS``)."""
    out = {'model': ALLOWED_MODEL, 'daily_cap_usd': _cap('BRIEF_AI_DAILY_USD'), 'monthly_cap_usd': _cap('BRIEF_AI_MONTHLY_USD')}
    requested = os.environ.get('BRIEF_MODEL', '').strip()
    if os.environ.get('BRIEF_AI', '').strip().lower() != 'on':
        state = 'off'
    elif not key_present():
        state = 'no_key'
    elif requested and requested != ALLOWED_MODEL:
        state = 'model_not_allowed'
    elif out['daily_cap_usd'] is None or out['monthly_cap_usd'] is None:
        state = 'allowance_unknown'
    else:
        state = 'enabled'
    return {**out, 'enabled': state == 'enabled', 'state': state}


def user_content(f: dict) -> str:
    """The serialized facts message; its UTF-8 size is bounded by MAX_INPUT_BYTES."""
    return 'Facts (JSON):\n' + json.dumps(f, separators=(',', ':'), default=str)


def request(f: dict) -> dict:
    """The one request an attempt sends: ALLOWED_MODEL, no fallback, output bounded by MAX_OUTPUT_TOKENS."""
    return {'model': ALLOWED_MODEL, 'max_tokens': MAX_OUTPUT_TOKENS,
            'output_config': {'effort': 'low', 'format': {'type': 'json_schema', 'schema': SCHEMA}},
            'system': [{'type': 'text', 'text': SYSTEM, 'cache_control': {'type': 'ephemeral'}}],
            'messages': [{'role': 'user', 'content': user_content(f)}]}


def request_bytes(content: str) -> int:
    """The UTF-8 bytes a request carries: the system prompt, the output schema and the facts message."""
    return len(SYSTEM.encode()) + len(json.dumps(SCHEMA, separators=(',', ':')).encode()) + len(content.encode())


def worst_case_usd(nbytes: int) -> float:
    """An attempt's worst case, reserved before it starts: every request byte billed as a cache-write token (a token
    covers at least one byte) plus REQUEST_OVERHEAD_TOKENS, and MAX_OUTPUT_TOKENS of output."""
    p = PRICES_USD_PER_MTOK[ALLOWED_MODEL]
    return ((nbytes + REQUEST_OVERHEAD_TOKENS) * p['cache_write'] + MAX_OUTPUT_TOKENS * p['output']) / 1e6


def priced_usd(usage: dict | None, model: str | None) -> float | None:
    """The cost of the token usage a response reported; None when the usage or the model's price is unknown."""
    p = PRICES_USD_PER_MTOK.get(model)
    if p is None or usage is None:
        return None
    return (usage['input'] * p['input'] + usage['cache_write'] * p['cache_write'] + usage['cache_read'] * p['cache_read']
            + usage['output'] * p['output']) / 1e6


def _usage(response) -> dict | None:
    """The token usage a response reports, or None (unknown, never zero) when it reports none, a required count is
    missing, or a count is not a whole number from 0 to MAX_REPORTED_TOKENS (a bool is not a count)."""
    u = getattr(response, 'usage', None)
    if u is None:
        return None
    out = {}
    for key, name, required in (('input', 'input_tokens', True), ('output', 'output_tokens', True),
                                ('cache_read', 'cache_read_input_tokens', False),
                                ('cache_write', 'cache_creation_input_tokens', False)):
        value = getattr(u, name, None)
        if value is None and not required:
            value = 0
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_REPORTED_TOKENS:
            return None
        out[key] = value
    return out


def _shape_error(body) -> str | None:
    """Why an answer does not match ``SCHEMA``, or None when it does."""
    props = SCHEMA['properties']
    if not isinstance(body, dict):
        return 'not an object'
    if set(body) != set(SCHEMA['required']):
        return 'keys differ: ' + ', '.join(sorted(set(body) ^ set(SCHEMA['required'])))[:120]
    if not (isinstance(body['headline'], str) and isinstance(body['our_book'], str)):
        return 'headline or our_book is not text'
    if body['sentiment'] not in props['sentiment']['enum']:
        return 'sentiment'
    for key in ('points', 'standouts', 'watch'):
        fields = props[key]['items']['required']
        rows = body[key]
        if not isinstance(rows, list) or not all(isinstance(r, dict) and set(r) == set(fields) for r in rows):
            return key
        for r in rows:
            for name in fields:
                ok = (isinstance(r[name], list) and all(isinstance(n, int) and not isinstance(n, bool) for n in r[name])
                      if name == 'refs' else isinstance(r[name], str))
                if not ok:
                    return f'{key}.{name}'
    return None


def _make_client():
    """The SDK client: TIMEOUT_SECONDS per request and the SDK's retries off (SDK_MAX_RETRIES). The SDK reads
    ANTHROPIC_API_KEY itself; it is never passed, kept or logged here."""
    import anthropic
    return anthropic.Anthropic(timeout=anthropic.Timeout(TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
                               max_retries=SDK_MAX_RETRIES)


def write_with_claude(f: dict, client=None) -> tuple[dict, dict | None, str]:
    """Claude writes the brief from the facts: one request (``request``). Returns (brief, usage, model); raises
    AttemptFailed, with the usage the response reported, for an answer that is not served."""
    kwargs = request(f)
    if len(kwargs['messages'][0]['content'].encode()) > MAX_INPUT_BYTES:
        raise AttemptFailed('input_too_large', f'over {MAX_INPUT_BYTES} bytes')
    response = (client or _make_client()).messages.create(**kwargs)
    usage, model = _usage(response), getattr(response, 'model', None)
    if model != ALLOWED_MODEL:  # no fallback was asked for: another model's answer is never served
        raise AttemptFailed('model_mismatch', f'answered by {str(model)[:60]}', usage, model)
    stop = getattr(response, 'stop_reason', None)
    if stop == 'refusal':
        raise AttemptFailed('refused', '', usage, model)
    if stop == 'max_tokens':
        raise AttemptFailed('truncated', f'reached {MAX_OUTPUT_TOKENS} tokens', usage, model)
    text = next((b.text for b in getattr(response, 'content', None) or [] if getattr(b, 'type', None) == 'text'), None)
    if not isinstance(text, str):
        raise AttemptFailed('no_text', '', usage, model)
    if len(text.encode()) > MAX_OUTPUT_BYTES:
        raise AttemptFailed('output_too_large', f'over {MAX_OUTPUT_BYTES} bytes', usage, model)
    try:
        body = json.loads(text)
    except ValueError:
        raise AttemptFailed('invalid_json', '', usage, model) from None
    problem = _shape_error(body)
    if problem:
        raise AttemptFailed('invalid_shape', problem, usage, model)
    return body, usage, model


_KEYLIKE = re.compile(r'sk-[A-Za-z0-9_\-]{6,}')


def _error_text(e: BaseException) -> str:
    """A failure as its receipt shows it: class, HTTP status and message, with anything shaped like a key removed."""
    status = getattr(e, 'status_code', None)
    text = type(e).__name__ + (f' {status}' if isinstance(status, int) else '') + (f': {e}' if str(e) else '')
    return _KEYLIKE.sub('[redacted]', text)[:200]


# ------------------------------------------------------------------ the ledger: receipts, spend, throttle

_LOCK = threading.RLock()                 # the ledger's read-modify-write within this process
_WORKER = {'thread': None, 'id': None}    # this process's attempt thread and its receipt id


def ledger_path() -> Path:
    return STATE.with_name('brief_ai.json')


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds')


def _when(value) -> datetime | None:
    """A persisted time with room for UTC conversion, cadence and deadline arithmetic at both datetime limits."""
    try:
        t = datetime.fromisoformat(value)
        t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None
    return t if 1 < t.year < 9999 else None


def _empty_ledger() -> dict:
    return {'version': 1, 'days': {}, 'receipts': [], 'in_flight': None, 'consecutive_failures': 0,
            'cooldown_until': None, 'last_attempt_at': None, 'blocked': None}


def _count_ok(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= LEDGER_MAX_COUNT


def _usd_ok(v) -> bool:
    # Compare as an integer first: math.isfinite(10**400) itself raises OverflowError.
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= LEDGER_MAX_USD and math.isfinite(v)


def _day_key_ok(k) -> bool:
    try:
        day = datetime.strptime(k, '%Y-%m-%d')
        return 1 < day.year < 9999 and day.strftime('%Y-%m-%d') == k
    except (TypeError, ValueError):
        return False


def _fields_ok(value, checks: dict, required=()) -> bool:
    """Validate every present field; known optional legacy fields may be absent, never silently coerced."""
    return (isinstance(value, dict) and set(required) <= value.keys() <= checks.keys()
            and all(checks[k](v) for k, v in value.items()))


def _nullable(check):
    return lambda v: v is None or check(v)


def _receipt_ok(r) -> bool:
    text = lambda v: isinstance(v, str)
    stamp = lambda v: _when(v) is not None
    token_count = lambda v: type(v) is int and 0 <= v <= MAX_REPORTED_TOKENS
    usage = lambda v: _fields_ok(v, dict.fromkeys(('input', 'output', 'cache_read', 'cache_write'), token_count),
                                required=('input', 'output', 'cache_read', 'cache_write'))
    return _fields_ok(r, {
        'id': lambda v: text(v) and bool(v), 'status': lambda v: v in ('in_flight', 'ok', 'failed', 'abandoned'),
        'day': _day_key_ok, 'started_at': stamp, 'ended_at': _nullable(stamp),
        'model': text, 'answered_by': _nullable(text), 'request_bytes': _count_ok,
        'reserved_usd': _usd_ok, 'charged_usd': _usd_ok, 'priced_usd': _nullable(_usd_ok),
        'usage': _nullable(usage), 'usage_known': lambda v: type(v) is bool, 'error': _nullable(text),
    }, required=('id', 'status')) and (r['status'] != 'in_flight' or {'day', 'reserved_usd'} <= r.keys())


def _next_month(t: datetime) -> datetime:
    """The first instant of the UTC month after ``t``: when a block set at ``t`` ends (``_block``)."""
    start = t.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (start + timedelta(days=32)).replace(day=1)


def _blocks(r: dict) -> bool:
    """Whether closing receipt ``r`` blocked paid calls (``_close``): another model answered, or the one model's usage
    was unknown or priced above its reservation."""
    by, priced = r.get('answered_by'), r.get('priced_usd')
    return by is not None and (by != r.get('model', ALLOWED_MODEL) or priced is None
                               or priced > r.get('reserved_usd', math.inf))


def _consistent(led: dict, now: datetime) -> bool:
    """Cross-field checks on a ledger whose fields each passed ``_ledger_ok`` (#463). False makes it unreadable.
    * F2: no persisted time lies past the latest the writer could set from a clock CLOCK_SKEW_SECONDS ahead of this one:
      an attempt, a mark or a block's ``at`` then, a cooldown MAX_COOLDOWN_MINUTES later, a block's end the month after.
    * F3: this UTC month's daily totals cover their receipts (charged USD and attempts; receipts are trimmed sooner than
      days, so a day may hold more), and an in-flight receipt is the one the in-flight mark names.
    * SB-2: a receipt whose close blocked paid calls (``_blocks``) is covered by ``blocked`` until that month ends."""
    ahead = now + timedelta(seconds=CLOCK_SKEW_SECONDS)
    mark, blocked = led.get('in_flight'), led.get('blocked')
    latest = ((led.get('last_attempt_at'), ahead), ((mark or {}).get('started_at'), ahead),
              (led.get('cooldown_until'), ahead + timedelta(minutes=MAX_COOLDOWN_MINUTES)),
              ((blocked or {}).get('at'), ahead), ((blocked or {}).get('until'), _next_month(ahead)))
    if any((t := _when(value)) is not None and t > limit for value, limit in latest):
        return False
    flying = [r['id'] for r in led['receipts'] if r['status'] == 'in_flight']
    if flying and (mark is None or flying != [mark['id']]):
        return False
    month, usd, count = now.strftime('%Y-%m'), {}, {}
    for r in led['receipts']:
        key = r.get('day')
        if key is not None and key.startswith(month):
            usd[key] = usd.get(key, 0.0) + r.get('charged_usd', r.get('reserved_usd', 0.0))
            count[key] = count.get(key, 0) + 1
    days = led['days']
    if any(key not in days or days[key]['usd'] + LEDGER_USD_TOLERANCE < usd[key] or days[key]['attempts'] < count[key]
           for key in usd):
        return False
    until = _when((blocked or {}).get('until'))
    for r in led['receipts']:
        ended = _when(r.get('ended_at'))
        if ended is not None and _blocks(r) and now < _next_month(ended) and (until is None or until < _next_month(ended)):
            return False
    return True


def _ledger_ok(led, now: datetime) -> bool:
    """Whether a parsed ledger holds only values the writer can produce. Anything else (a negative, non-finite or
    absurd total or count, a bool for a count, a timestamp that does not parse, an in-flight receipt that cannot be
    closed, or a combination ``_consistent`` rejects) could lower the charged spend or lift a cooldown, so the ledger is
    treated as unreadable."""
    if not (isinstance(led, dict) and type(led.get('version')) is int and led['version'] == 1
            and isinstance(led.get('days'), dict) and isinstance(led.get('receipts'), list)
            and led.keys() <= _empty_ledger().keys()):
        return False
    days_ok = all(_day_key_ok(k) and _fields_ok(d, {'usd': _usd_ok, 'attempts': _count_ok,
                                                  'failures': _count_ok, 'unknown_usage': _count_ok},
                                             required=('usd', 'attempts'))
                  for k, d in led['days'].items())
    receipts_ok = all(_receipt_ok(r) for r in led['receipts'])
    mark, blocked = led.get('in_flight'), led.get('blocked')
    stamp = lambda v: _when(v) is not None
    return (days_ok and receipts_ok and _count_ok(led.get('consecutive_failures', 0))
            and all(led.get(k) is None or _when(led[k]) is not None for k in ('cooldown_until', 'last_attempt_at'))
            and (mark is None or _fields_ok(mark, {'id': lambda v: isinstance(v, str) and bool(v), 'started_at': stamp,
                                                   'pid': lambda v: type(v) is int and 0 < v < 2 ** 31},
                                              required=('id', 'started_at')))
            and (blocked is None or _fields_ok(blocked, {'until': stamp, 'at': stamp, 'reason': lambda v: isinstance(v, str)},
                                                 required=('until',)))
            and _consistent(led, now))


def _read_ledger(now: datetime) -> tuple[dict | None, str | None]:
    """(ledger, None), or (None, 'ledger_unreadable'): a missing ledger is a new, empty one (``_trigger`` refuses that
    while brief.json holds a Claude brief); one that cannot be read or parsed, or fails ``_ledger_ok`` as of ``now``, is
    never replaced (so its counters are never reset silently)."""
    try:
        led = json.loads(ledger_path().read_text())
    except FileNotFoundError:
        return _empty_ledger(), None
    except (OSError, ValueError, RecursionError):
        return None, 'ledger_unreadable'
    # Check before adding legacy defaults: missing days/receipts/version must not turn lost accounting into a new budget.
    return ({**_empty_ledger(), **led}, None) if _ledger_ok(led, now) else (None, 'ledger_unreadable')


def _write_ledger(led: dict, now: datetime) -> None:
    """Bounded: the last MAX_RECEIPTS receipts and KEEP_DAYS of daily totals (a month's cap needs at most 31)."""
    oldest = (now - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%d')
    led['days'] = {k: v for k, v in led['days'].items() if k >= oldest}
    led['receipts'] = led['receipts'][-MAX_RECEIPTS:]
    fsio.write_json_atomic(ledger_path(), led, fsync=False, separators=(',', ':'))


def _day(led: dict, key: str) -> dict:
    day = led['days'].setdefault(key, {'usd': 0.0, 'attempts': 0})
    for name in ('failures', 'unknown_usage'):
        day.setdefault(name, 0)
    return day


def spend(led: dict, now: datetime) -> dict:
    """Charged spend today and this month (UTC), from the ledger's daily totals."""
    today, month = now.strftime('%Y-%m-%d'), now.strftime('%Y-%m')
    d = led['days'].get(today) or {}
    return {'today_usd': d.get('usd', 0.0), 'month_usd': sum(v['usd'] for k, v in led['days'].items() if k.startswith(month)),
            'attempts_today': d.get('attempts', 0), 'failures_today': d.get('failures', 0),
            'unknown_usage_today': d.get('unknown_usage', 0)}


def _cooldown(led: dict, now: datetime) -> None:
    n = led['consecutive_failures'] = int(led.get('consecutive_failures') or 0) + 1
    minutes = min(MAX_COOLDOWN_MINUTES, FAILURE_COOLDOWN_MINUTES * 2 ** min(n - 1, 10))
    led['cooldown_until'] = _iso(now + timedelta(minutes=minutes))


def _block(led: dict, now: datetime, why: str) -> None:
    """Paid attempts stop until the first day of the next UTC month, the monthly cap's window."""
    led['blocked'] = {'reason': why, 'at': _iso(now), 'until': _iso(_next_month(now))}


def _reserve(led: dict, now: datetime, reserve: float, nbytes: int) -> str:
    """Charge an attempt's worst case to today and mark it in flight, before it starts."""
    rid = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    key = now.strftime('%Y-%m-%d')
    day = _day(led, key)
    day['usd'] += reserve
    day['attempts'] += 1
    led['receipts'].append({'id': rid, 'day': key, 'started_at': _iso(now), 'status': 'in_flight', 'model': ALLOWED_MODEL,
                            'request_bytes': nbytes, 'reserved_usd': reserve, 'charged_usd': reserve, 'priced_usd': None,
                            'usage': None, 'usage_known': False, 'answered_by': None, 'ended_at': None, 'error': None})
    led['in_flight'] = {'id': rid, 'started_at': _iso(now), 'pid': os.getpid()}
    led['last_attempt_at'] = _iso(now)
    return rid


def _close(led: dict, rid, now: datetime, status: str, error: str | None, usage: dict | None, model: str | None) -> bool:
    """Close attempt ``rid``. When its usage and price are known the priced cost replaces the reservation; otherwise the
    worst case stays charged. A failure starts the cooldown. False when it was not in flight (already abandoned):
    nothing is refunded and nothing is served."""
    if (led.get('in_flight') or {}).get('id') == rid:
        led['in_flight'] = None
    receipt = next((r for r in led['receipts'] if r.get('id') == rid), None)
    if receipt is None or receipt.get('status') != 'in_flight':
        return False
    day = _day(led, receipt['day'])
    priced = priced_usd(usage, model)
    if priced is None:
        day['unknown_usage'] += 1
        if model == ALLOWED_MODEL:  # the one model answered, but its usage is missing or malformed (_usage)
            _block(led, now, 'the response reported no valid token usage, so its cost is unknown; worst case kept')
    else:
        day['usd'] += priced - receipt['reserved_usd']
        receipt['charged_usd'] = priced
        if priced > receipt['reserved_usd']:
            _block(led, now, f"priced cost {priced:.4f} USD exceeded its reservation {receipt['reserved_usd']:.4f} USD")
    if model is not None and model != ALLOWED_MODEL:
        _block(led, now, f'answered by {str(model)[:60]}, not {ALLOWED_MODEL}')
    receipt.update(status=status, ended_at=_iso(now), error=error, usage=usage, priced_usd=priced,
                   usage_known=priced is not None, answered_by=model)
    if status == 'ok':
        led['consecutive_failures'], led['cooldown_until'] = 0, None
    else:
        day['failures'] += 1
        _cooldown(led, now)
    return True


def _worker_alive() -> bool:
    return _WORKER['thread'] is not None and _WORKER['thread'].is_alive()


def _settle(led: dict, now: datetime) -> bool:
    """Housekeeping before a decision; True when the ledger changed. A block whose month has ended is lifted (its
    receipt keeps the record). An in-flight mark that no live worker here holds and that is past
    ATTEMPT_DEADLINE_SECONDS (a restart or crash mid-call) is closed as abandoned: its worst case stays charged and the
    cooldown starts."""
    changed = False
    until = _when((led.get('blocked') or {}).get('until'))
    if until is not None and now >= until:
        led['blocked'], changed = None, True
    mark = led.get('in_flight')
    if not mark or (_WORKER['id'] == mark.get('id') and _worker_alive()):
        return changed
    started = _when(mark.get('started_at'))
    if started is not None and now < started + timedelta(seconds=ATTEMPT_DEADLINE_SECONDS):
        return changed
    if not _close(led, mark.get('id'), now, 'abandoned',
                  f'no result within {ATTEMPT_DEADLINE_SECONDS} s (restart or crash mid-call); worst case kept', None, None):
        led['in_flight'] = None
        _cooldown(led, now)
    return True


def _decide(led: dict, cfg: dict, now: datetime, market_open: bool, f: dict, last: dict | None) -> tuple[str, dict]:
    """'go' with the reservation, or why no paid attempt starts now (``REASONS``)."""
    blocked = led.get('blocked')
    if blocked and (_when(blocked.get('until')) is None or now < _when(blocked['until'])):
        return 'blocked', {}
    in_flight = 1 if led.get('in_flight') or _worker_alive() else 0  # one mark in the ledger, one worker here
    if in_flight >= MAX_IN_FLIGHT:
        return 'in_flight', {}
    cool = _when(led.get('cooldown_until'))
    if cool and now < cool:
        return 'cooldown', {}
    last_ai = _when(last.get('at')) if isinstance(last, dict) and last.get('source') == 'claude' else None
    refs = [t for t in (_when(led.get('last_attempt_at')), last_ai) if t]
    if refs:
        due = max(refs) + timedelta(minutes=BRIEF_MINUTES if market_open else CLOSED_MINUTES)
        if now < due:
            return 'waiting', {'next_attempt_after': _iso(due)}
    s = spend(led, now)
    if s['attempts_today'] >= MAX_ATTEMPTS_PER_DAY:
        return 'attempt_cap', {}
    content = user_content(f)
    if len(content.encode()) > MAX_INPUT_BYTES:
        return 'input_too_large', {}
    nbytes = request_bytes(content)
    reserve = worst_case_usd(nbytes)
    if s['today_usd'] + reserve > cfg['daily_cap_usd']:
        return 'exhausted_daily', {'next_attempt_reserve_usd': round(reserve, 4)}
    if s['month_usd'] + reserve > cfg['monthly_cap_usd']:
        return 'exhausted_monthly', {'next_attempt_reserve_usd': round(reserve, 4)}
    return 'go', {'reserve': reserve, 'bytes': nbytes}


def _view(cfg: dict, led: dict | None, now: datetime, state: str, extra: dict | None = None) -> dict:
    """The ``ai`` block served with every brief: whether paid attempts are on, this call's state and why, charged
    spend against the caps, the throttle and the last receipt. Never the key."""
    out = {'enabled': cfg['enabled'], 'state': state, 'reason': REASONS.get(state, state), 'model': ALLOWED_MODEL,
           'daily_cap_usd': cfg['daily_cap_usd'], 'monthly_cap_usd': cfg['monthly_cap_usd'], **(extra or {})}
    if led is not None:
        last = led['receipts'][-1] if led['receipts'] else None
        out.update({k: round(v, 4) if isinstance(v, float) else v for k, v in spend(led, now).items()})
        out.update(cooldown_until=led.get('cooldown_until'), last_attempt_at=led.get('last_attempt_at'),
                   blocked=led.get('blocked'),
                   last_attempt={k: last.get(k) for k in ('status', 'started_at', 'ended_at', 'error', 'charged_usd', 'usage_known')}
                   if last else None)
    return out


def _attempt(rid: str, f: dict, client) -> None:
    """The attempt's own thread: one request, then its receipt; a served answer goes to brief.json."""
    try:
        body, usage, model = write_with_claude(f, client=client)
        status, error = 'ok', None
    except AttemptFailed as e:
        body, usage, model, status, error = None, e.usage, e.model, 'failed', _error_text(e)
    except Exception as e:  # a timeout, connection or HTTP error: no usage reported, so the worst case stays charged
        body, usage, model, status, error = None, None, None, 'failed', _error_text(e)
    with _LOCK:
        now = _utcnow()
        led, err = _read_ledger(now)
        if err or not _close(led, rid, now, status, error, usage, model):
            return  # an unreadable ledger keeps attempts off; an abandoned attempt's late answer is not served
        if body is not None:
            receipt = next(r for r in led['receipts'] if r.get('id') == rid)
            try:
                fsio.write_json_atomic(STATE, {**body, 'at': receipt['started_at'], 'source': 'claude', 'label': AI_LABEL,
                                               'model': model, 'usage': usage, 'sources': f['headlines']},
                                       fsync=False, separators=(',', ':'))
            except OSError as e:
                receipt['error'] = 'brief not saved: ' + _error_text(e)
        try:
            _write_ledger(led, now)
        except OSError:
            pass  # the in-flight mark stays and is abandoned at its deadline, worst case charged


def _trigger(f: dict, market_open: bool, now: datetime, last: dict | None, client, wait: float, cfg: dict) -> dict:
    """Start at most one paid attempt (reserved first), wait at most ``wait`` seconds for it, return the ``ai`` view.
    ``last`` is the cached brief, already checked by ``_read_cached``."""
    with _LOCK:
        led, err = _read_ledger(now)
        if err:
            return _view(cfg, led, now, err)
        if not cfg['enabled']:
            return _view(cfg, led, now, cfg['state'])
        if last and last.get('source') == 'claude' and not ledger_path().exists():
            # SB-1 (#463): brief.json shows earlier Claude use, so a missing ledger is lost accounting, not a new budget
            return _view(cfg, None, now, 'ledger_missing')
        changed = _settle(led, now)
        state, extra = _decide(led, cfg, now, market_open, f, last)
        if state == 'go':
            rid, changed = _reserve(led, now, extra['reserve'], extra['bytes']), True
        if changed:
            try:
                _write_ledger(led, now)
            except OSError:
                return _view(cfg, None, now, 'ledger_unwritable')
        if state != 'go':
            return _view(cfg, led, now, state, extra)
        worker = threading.Thread(target=_attempt, args=(rid, f, client), daemon=True, name='brief-ai')
        _WORKER.update(thread=worker, id=rid)
        worker.start()
    worker.join(max(0.0, wait))
    with _LOCK:
        led, err = _read_ledger(_utcnow())  # the worker stamped its close with its own, later clock
    if err:
        return _view(cfg, None, now, err)
    status = next((r.get('status') for r in led['receipts'] if r.get('id') == rid), None)
    return _view(cfg, led, now, 'in_flight' if status == 'in_flight' else 'written' if status == 'ok' else 'failed')


def _read_cached(now: datetime | None = None) -> tuple[dict | None, str | None]:
    """A missing cache is normal; a present unreadable/non-object cache must not reopen the paid path. With ``now``, a
    Claude brief whose ``at`` does not parse or lies more than CLOCK_SKEW_SECONDS ahead (#463 F1: it would be served as
    fresh, and hold the cadence, indefinitely) is unreadable too; the writer stamps it with its reservation's time."""
    try:
        doc = json.loads(STATE.read_text())
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, RecursionError):
        return None, 'ledger_unreadable'
    if not isinstance(doc, dict):
        return None, 'ledger_unreadable'
    if now is not None and doc.get('source') == 'claude':
        at = _when(doc.get('at'))
        if at is None or at > now + timedelta(seconds=CLOCK_SKEW_SECONDS):
            return None, 'ledger_unreadable'
    return doc, None


def load() -> dict | None:
    """Compatibility view for read-only consumers; refresh also needs the error to distinguish corrupt from missing."""
    return _read_cached()[0]


def refresh(intel: dict, account: dict, kalshi: dict, activity: list[dict], forecasts: list[dict], market_open: bool,
            market_read: dict | None = None, *, client=None, wait: float = 0.0) -> dict:
    """The current brief: the Claude-written one while paid attempts are configured (``config``), both files are
    trusted, and it is at most AI_STALE_MINUTES old and in ``SCHEMA``'s shape, else the data brief (``DATA_LABEL``).
    At most one paid attempt starts per call, on its own
    thread, and this waits at most ``wait`` seconds for it. ``client``: the SDK client (tests inject a fake)."""
    f = facts(intel or {}, account or {}, kalshi or {}, activity or [], forecasts or [], market_read)
    now = _utcnow()
    cfg = config()
    last, err = _read_cached(now)
    if not err:
        ai = _trigger(f, market_open, now, last, client, wait, cfg)
        last, err = _read_cached(now)  # the worker may have written a new answer
    if err:  # stop before any reservation, worker or file write; a valid ledger's spend still shows (COMPAT-1)
        with _LOCK:
            led = _read_ledger(now)[0] if ledger_path().exists() else None
        ai = _view(cfg, led, now, err)
    written = _when((last or {}).get('at'))
    if (ai['state'] not in ('ledger_unreadable', 'ledger_missing') and cfg['enabled'] and last
            and last.get('source') == 'claude' and last.get('model') == ALLOWED_MODEL and written
            and now - written <= timedelta(minutes=AI_STALE_MINUTES)
            and not _shape_error({k: last[k] for k in SCHEMA['required'] if k in last})):  # FC-F4: only SCHEMA's shape
        return {**last, 'label': AI_LABEL, 'ai': ai}
    return {**compose(f), 'at': _iso(now), 'source': 'data', 'label': DATA_LABEL, 'sources': f['headlines'], 'ai': ai}
