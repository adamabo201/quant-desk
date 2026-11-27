"""``alphas[]`` in /api/desk and ``leaderboard.experiments[].venues/.family/.stage`` in /api/research (docs/product/ui-spec.md,
"v2: trader room" -> "New payload fields"). Read-only: joins what the desk already serves so the UI never joins.

One alpha per edge the desk trades, shadows or has proven but does not trade:
* each Alpaca sleeve the trader runs (``lab.trading.live.passing()``: tier and allocation) or ran (journal, killed): state
  ``PASS`` (promoted), ``INCUBATE`` or ``FAILING`` (killed); forward = the sleeve's forward *model* NAV per session
  (``sleeve_history``, unit ``return``, ``basis: 'model'``: target holdings marked on closes, before fees; the kill
  rules and ``risk.drawdown`` read it); ``forward_fill`` = its fill-attributed net NAV from the durable valuation
  records (``lab.accounting.fill_nav``, ``basis: 'fill'``, a point is null on a day it could not be reconciled) and
  ``divergence`` = model minus fill per valuation; backtest = its experiment's holdout, with the holdout CAGR drawn over the
  forward dates as the expectation; kill = ``registry.INCUBATION['kill_drawdown']`` for incubating sleeves and for a
  sleeve under a user allocation cap that carries a kill (``live.kill_rule``); cap = that user cap and its reason.
  ``risk.kill_basis`` (see ``kill_basis``) says what that kill rests on, so a null kill is 'none' only when proven.
* the AI-ideas sleeve (state ``AI``): forward = its closed, fill-priced ideas (USD, net of stressed costs); the
  drawdown is the kill rule's own measure, (realised + unrealised) / budget, against ``live.AI_KILL_DRAWDOWN``.
* each scanner with a scorecard: ``DEMO`` when its signals may send demo orders (``paper_book.allowed``'s rules: a
  tradeable scanner, not failing, earn-first scanners only once promising), ``AI`` for the AI
  forecasts when they may trade, ``FAILING`` when its gate says failing, else ``SHADOW``. Forward = the scorecard
  (settled signals, net, event-clustered t) and its curve; gate = the promising bar (50 settled events, net > 0, t >= 2).
* the Kalshi-bet hedge on the demo perps venue (``OVERLAY``): a risk overlay, not an edge.
* each PASS or INCUBATE experiment the bot does not trade (``RESEARCH``), with why in ``next``.

Critic round 2 (ranks 2, 13, 14), all additive and read from the plan or the served records: a sleeve's ``leanings[]``
say what it holds against what its signal says now, with explain's own rebalance date (``leanings``); ``risk.used`` is
the share of the kill used and ``risk.as_of`` the NAV point the drawdown reads (``risk``); the AI ideas' ``forward`` adds
the open mark-to-market and the net (``ai_alpha``); a scanner's ``forward.mean`` is its scorecard's mean per contract.

Critic round 3 (ranks 1, 9, 10, 12, 19, 30), read from the full desk (accounts, plan, ledger, scorecards): a leaning's
``held_*`` is what the sleeve holds now (the journal after its last executed session, checked against the Alpaca
positions) and ``planned_*`` what the next session plans, with ``pending``/``pending_at`` saying what changes and when
(``leanings``); sleeve money is paper only, the demo legs apart (``money``); ``risk.live`` is a labelled estimate of the
drawdown now (``risk_live``); a scanner's ``forward`` carries its settled ``events`` and, where it has Kalshi demo
fills, those fills as the headline with the scorecard kept as ``signals`` (``scanner_fills``).

Critique round 4 (ranks 2 and 23), from the fill ledger (``lab.accounting.ledger.sleeve_fills``) and the journal's marks:
``risk.live`` adds what a sleeve realized since its NAV point (``realized_parts``: a stop that sold a leg between
sessions left the open legs' day P&L, so the estimate missed it; a minute stop the ledger has not attributed yet counts
at the trader's own booking) and the distance to the kill (``pp_left``), read through one entry point the desk and the
bell share (``live_risk``); a leaning says whether its stop went out (``stop_status``) and, for one since the sleeve's
last session, its fill.

Money per alpha (``money``) is the sum of its positions (``lab.desk.book.holdings``: a shared position split pro rata by
targets): ``exposure_usd``, ``gross_usd``, ``today_pl`` and ``open_pl`` on the paper account only (``book.is_paper``),
``demo_usd`` and ``demo_open_pl`` on the demo venues, never summed together (AGENTS.md). ``today_pl`` is null when one of
its paper positions has no day P&L, never a partial sum.

``structure`` (``'single'|'pair'|'arb'|'hedge'``, see ``structure``): ``hedge`` for the risk overlay; a scanner whose
trade is itself a pair of questions or a bracket set keeps that (``SCANNER_STRUCTURE``: ``pair``, ``arb``); otherwise it
follows the venues the alpha executes on: one (or none) is ``single``, two or more is ``pair`` (the same signal held
on each, as a crypto sleeve on Alpaca and its perps mirror on OKX). Reference venues never count.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from lab.desk import book
from lab.paths import LAB

LEADERBOARD = LAB / 'results' / 'leaderboard.json'
CURVES = ('equity', 'benchmark_equity')
SPECS_TTL = 300  # seconds the trader's sleeve list (lab.trading.live.passing) is reused
PROMISING_EVENTS = 50  # scanners.MIN_RESOLVED: settled events before a scorecard can be promising
PROMISING_T = 2.0
DAYS_PER_MONTH = 30.44

# Strategy (experiment ``strategy``) -> family. Unknown strategies get null, never a guess.
STRATEGY_FAMILY = {
    **dict.fromkeys(('sma_trend', 'sma_trend_ls', 'vol_managed', 'tsmom', 'tsmom_ls', 'tsmom_turning_ls', 'trend_carry_ls', 'trend_multi_ls', 'dual_momentum',
                     'sector_momentum', 'sector_rs_ls', 'crypto_trend', 'crypto_trend_basket', 'crypto_trend_ls', 'crypto_xsmom',
                     'xs_momentum_ls', 'high52_ls'), 'trend'),
    **dict.fromkeys(('ibs_reversion', 'rsi2', 'st_reversal_ls'), 'reversion'),
    **dict.fromkeys(('halloween', 'overnight', 'pre_fomc', 'turn_of_month', 'crypto_weekend_reversal'), 'calendar'),
    **dict.fromkeys(('funding_carry', 'vol_carry'), 'carry'),
    **dict.fromkeys(('xvenue_dislocation', 'funding_spread'), 'cross'),
    **dict.fromkeys(('crypto_fair', 'weather_fair', 'asset_fair', 'range_arb'), 'event'),
    **dict.fromkeys(('crypto_risk_regime', 'vix_regime_ls'), 'regime'),
    'options_sentiment': 'regime',  # #632: SPY timed by the CBOE equity put/call ratio or SKEW
    'factor_score': 'factor',
    **dict.fromkeys(('news_drift', 'ai_forecast'), 'ai'),
    **dict.fromkeys(('cross_venue', 'event_consensus'), 'cross'),
}
VENUE_IDS = ('alpaca', 'kalshi', 'okx', 'binance', 'bybit', 'hyperliquid', 'coinbase', 'polymarket')  # as the UI's venue codes
SCANNERS = ('ai_forecast', 'cross_venue', 'event_consensus', 'crypto_fair', 'asset_fair', 'weather_fair', 'range_arb', 'news_drift')
# scanner -> (primary venue, venues it only reads prices from)
SCANNER_VENUES = {'crypto_fair': ('kalshi', ('coinbase',)), 'asset_fair': ('kalshi', ('alpaca',)), 'weather_fair': ('kalshi', ()),
                  'range_arb': ('kalshi', ()), 'cross_venue': ('kalshi', ('polymarket',)), 'event_consensus': ('kalshi', ('polymarket',)),
                  'ai_forecast': ('kalshi', ()), 'news_drift': ('alpaca', ())}
SCANNER_STRUCTURE = {'cross_venue': 'pair', 'event_consensus': 'pair', 'range_arb': 'arb'}
AI_SLEEVE, RATINGS_SLEEVE, HEDGE = 'ai-ideas', 'ai-ratings', book.HEDGE_ALPHA
AI_SLEEVES = (AI_SLEEVE, RATINGS_SLEEVE)  # the two AI paper sleeves: rows like any other sleeve, labelled as AI (#3008)
# The one table of a sleeve's display names (#2030): id -> (name, short, word). ``name`` is ``alphas[].name``; ``short``
# is ``alphas[].short``, the one-line label (``lab.desk.regime`` order drivers); ``word`` is the answer line's single word
# (``lab.desk.regime.market_answer``). A row without a short or word reads its name.
LABELS = {'etf-sma-trend': ('ETF SMA trend', 'ETF trend', 'trend'),
          'etf-tsmom-ls': ('ETF momentum long/short', 'ETF momentum L/S', 'momentum'),
          'crypto-trend': ('Crypto trend', 'BTC/ETH trend', 'trend'),
          'crypto-trend-basket': ('Crypto basket trend', 'Coin basket', 'basket'),
          AI_SLEEVE: ('AI ideas', 'AI ideas', 'AI idea'), RATINGS_SLEEVE: ('AI ratings', 'AI ratings', 'AI rating'), HEDGE: ('Kalshi bet hedge', None, None),
          'ai_forecast': ('AI forecasts', None, None), 'cross_venue': ('Kalshi vs Polymarket', None, None),
          'event_consensus': ('Sportsbook consensus', None, None), 'crypto_fair': ('Kalshi crypto fair value', None, None),
          'asset_fair': ('Kalshi index fair value', None, None), 'weather_fair': ('Kalshi weather', None, None),
          'range_arb': ('Kalshi range arb', None, None), 'news_drift': ('News drift', None, None),
          'treasury': ('T-bill sweep', None, None)}
NAMES = {k: v[0] for k, v in LABELS.items()}
SHORT = {k: v[1] or v[0] for k, v in LABELS.items()}
WORD = {k: v[2] or v[0] for k, v in LABELS.items()}
EDGE = {'etf-sma-trend': 'ETFs above their long moving average, else cash', 'etf-tsmom-ls': 'ETFs long or short by their own momentum',
        'crypto-trend': 'BTC/ETH momentum with vol targeting', 'crypto-trend-basket': 'Coin basket above its moving average, with stops',
        AI_SLEEVE: 'Desk analyst stock ideas with mandatory stops',
        RATINGS_SLEEVE: 'The desk’s own Overweight stock ratings, long only, weekly', HEDGE: 'Delta-hedge Kalshi crypto bets with demo perps',
        'ai_forecast': 'Routine probabilities vs Kalshi prices', 'cross_venue': 'Same macro question priced apart on two venues',
        'event_consensus': 'Kalshi games vs sportsbooks and Polymarket', 'crypto_fair': 'Kalshi BTC/ETH brackets vs a spot-vol model',
        'asset_fair': 'Kalshi WTI and gold brackets vs Alpaca proxies', 'weather_fair': 'Daily-high brackets vs the NWS point forecast',
        'range_arb': 'Kalshi bracket sets priced above $1', 'news_drift': 'Big-name headline drift',
        'treasury': 'Idle cash held in BIL instead of earning nothing'}
# Hypotheses of the alphas that have no experiment file of their own (an experiment's own hypothesis wins).
HYPOTHESIS = {
    AI_SLEEVE: 'Unproven: the desk analyst’s ideas on liquid names, with mandatory stops, judged by their own forward record '
               '(user decision 2026-09-25).',
    RATINGS_SLEEVE: 'Unproven: the top Overweights of the desk’s own ratings, volatility-weighted and rebalanced weekly, with a -20% stop '
                    'per name (ADR 0038); judged by its own forward record, never gate evidence.',
    HEDGE: 'Not an edge: a risk overlay that removes the coin exposure of the Kalshi crypto bets.',
    'treasury': 'Not an edge: cash no sleeve needs earns the T-bill rate in BIL (owner decision 2026-10-24, TREASURY_SWEEP).',
    'ai_forecast': 'Unproven: the research routine’s and desk analyst’s probabilities beat the Kalshi price by more than fees; '
                   'judged by their own forward record (user decision 2026-09-25).',
    'cross_venue': 'A macro question mapped across Kalshi and Polymarket trades at different prices; the gap closes by settlement.',
    'event_consensus': 'De-vigged sharp sportsbook odds and Polymarket price Kalshi games better than Kalshi does.',
    'asset_fair': 'Kalshi index, gold and oil brackets misprice against a fair value from Alpaca proxies (results/kalshi_assets.json).',
    'range_arb': 'A set of mutually exclusive Kalshi brackets priced above $1 plus fees can be sold for a riskless profit.',
}
EMPTY_BACKTEST = {'holdout_sharpe': None, 't': None, 'dsr': None, 'expected': None, 'range': None}
# ``backtest.range``: where the fill record's return sits among every same-length window of the holdout curve. Below the
# holdout's own 5th percentile reads ``below``, below its 20th ``watch``; a record shorter than RANGE_MIN_DAYS or a
# holdout with fewer than RANGE_MIN_WINDOWS such windows is ``too_early`` (a monitor, not a gate: nothing reads it to trade).
RANGE_BELOW, RANGE_WATCH = 5, 20
RANGE_MIN_DAYS, RANGE_MIN_WINDOWS = 7, 20
# scanner, overlay and research rows: no kill rule is read
NO_RISK = {'drawdown': None, 'kill': None, 'kill_level': None, 'kill_basis': 'unavailable', 'used': None, 'as_of': None, 'live': None}
# ``risk.live.basis`` (critic round 3, rank 12; round 4, rank 2): what the estimate is, its two parts, and that the
# kill rule does not read it. ``LIVE_BASIS_BOOKED`` when the sleeve's minute stops since its NAV point are counted at
# the trader's own booking because one of them has no attributed fill in the ledger yet (review of #747, finding 1).
_LIVE_BASIS = ("estimate: the model NAV at risk.as_of moved, over the sleeve capital and against the served peak, by two "
               "parts: its open legs' paper day P&L (Alpaca's unrealized_intraday_pl, on its own day, which need not start "
               'at that NAV point) and its realized P&L since risk.as_of, up to that Alpaca read (realized_since_usd: its '
               "own fills, attributed by split record, each priced against the sleeve's mark at that NAV point, the prior "
               'UTC close for a crypto sleeve, a session exit the journal keeps no mark for at its own price, fees '
               'included{booked}); the kill rule still checks at the session, on closes (risk.drawdown)')
LIVE_BASIS = _LIVE_BASIS.format(booked='')
LIVE_BASIS_BOOKED = _LIVE_BASIS.format(booked=(
    "; its minute stops since risk.as_of at the trader's own booking instead (the journal's realized_pnl: each stopped "
    'leg moved from its mark to the last trade that fired the stop, before fees), because one of them has no '
    'attributed fill in the ledger yet or sent no order'))

_CACHE: dict = {}


def _f(v):
    return book._f(v)


def _cached(key, ttl, fn, fallback=None):
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        value = fn()
    except Exception:
        _CACHE[('failed', key)] = True  # the latest read failed (see sleeve_specs): a stale value is served, flagged
        return hit[1] if hit else fallback
    _CACHE.pop(('failed', key), None)
    _CACHE[key] = (time.time(), value)
    return value


def leaderboard_rows(path: Path = LEADERBOARD) -> list[dict]:
    """The leaderboard's experiments (lab/results/leaderboard.json), re-read only when the file changes."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    hit = _CACHE.get(('board', str(path)))
    if hit and hit[0] == mtime:
        return hit[1]
    import json
    try:
        # The curves are most of the file; of them only the holdout's (day, level) pairs are kept (``backtest.range``).
        rows = [{**{k: v for k, v in e.items() if k not in CURVES},
                 **({'holdout_curve': holdout_curve(e['equity'])} if e.get('equity') else {})}
                for e in (json.loads(path.read_text()).get('experiments') or []) if isinstance(e, dict)]
    except (OSError, ValueError):
        return hit[1] if hit else []
    _CACHE[('board', str(path))] = (mtime, rows)
    return rows


def sleeve_specs() -> dict:
    """The sleeves the trader runs: ``{name: {tier, allocation, kill?, kill_basis, cap?, paused?}}`` (``lab.trading.live.passing``;
    ``paused`` the owner's pause in force where the sleeve trades (``live.sleeve_pause``): decided, by, reason; ``kill``
    is the sleeve's drawdown kill (``live.kill_rule``) and ``kill_basis`` what that read found: ``'rule'``, or ``'none'``
    when ``live.kill_rule`` returned no rule; ``cap`` a user allocation cap with its reason; a killed sleeve stays listed
    and is skipped by the trader, see ``killed_sleeves``), reused for SPECS_TTL. Empty when it cannot be read; when the
    latest read failed, the last good list is served with every ``'none'`` turned ``'unavailable'`` (it can still show
    a rule, never prove there is none)."""
    def load():
        from lab.trading import live
        out = {}
        for e in live.passing():
            rule, cap = live.kill_rule(e), (getattr(e, 'allocation_rule', None) or {}).get('cap')
            pause = live.sleeve_pause(e.name, live.sleeve_venue(e))  # in force where it trades now
            out[e.name] = {'tier': e.tier, 'allocation': round(float(e.allocation), 6),
                           **({'kill': rule['kill_drawdown']} if rule else {}),
                           'kill_basis': 'rule' if rule else 'none',  # decided here, where the rules were read
                           **({'cap': {k: cap[k] for k in ('max', 'decided', 'by', 'reason')}} if cap else {}),
                           **({'paused': {k: pause.get(k) for k in ('decided', 'by', 'reason')}} if isinstance(pause, dict) else {})}
        return out
    specs = _cached('specs', SPECS_TTL, load, {})
    if ('failed', 'specs') in _CACHE:
        specs = {n: {**s, 'kill_basis': 'unavailable'} if isinstance(s, dict) and s.get('kill_basis') == 'none' else s
                 for n, s in specs.items()}
    return specs


def killed_sleeves() -> dict:
    def load():
        from lab.trading import live
        return dict(live._journal().get('killed') or {})
    return _cached('killed', SPECS_TTL, load, {})


def experiment_meta(name: str) -> dict:
    """``{kind, instrument, venues}`` from the experiment file; venues null where the file names none and the
    experiment is not an Alpaca backtest (perps research, for instance)."""
    def load():
        import tomllib
        raw = tomllib.loads((LAB / 'experiments' / f'{name}.toml').read_text())
        kind, instrument = raw.get('kind', 'backtest'), raw.get('instrument', 'spot')
        named = []  # every venue id named under a *venue* key of [fixed] or [grid] ("cex3+hyperliquid" names hyperliquid)
        for section in (raw.get('fixed') or {}, raw.get('grid') or {}):
            for key, value in section.items():
                if 'venue' in key:
                    for item in value if isinstance(value, list) else [value]:
                        named += [t for t in str(item).split('+') if t in VENUE_IDS]
        named = list(dict.fromkeys(named))
        if kind == 'kalshi_study':
            venues = ['kalshi']
        elif named:
            venues = [str(v) for v in named]
        elif kind == 'backtest' and instrument == 'spot':
            venues = ['alpaca']
        else:
            venues = None
        return {'kind': kind, 'instrument': instrument, 'venues': venues, 'live': raw.get('live', True)}
    return _cached(('meta', name), SPECS_TTL, load, {'kind': None, 'instrument': None, 'venues': None, 'live': None})


def stage(row: dict, trading) -> str | None:
    """Pipeline stage: 'live' (the bot trades it), 'pass', 'incubate', 'fail', 'holdout' (developed, holdout not yet
    looked at), 'develop' (trials recorded, not developed), 'idea' (nothing run); null for an ERROR row."""
    verdict, name = row.get('verdict'), row.get('experiment')
    if verdict in ('PASS', 'INCUBATE'):
        return 'live' if name in trading else verdict.lower()
    if verdict == 'FAIL':
        return 'fail'
    if verdict == 'DEVELOPED':
        return 'holdout'
    if verdict == 'NOT_RUN':
        return 'develop' if (_f(row.get('trials')) or 0) > 0 else 'idea'
    return None


def annotate_leaderboard(board: dict, trading=None, files: list[str] | None = None) -> dict:
    """The leaderboard with ``venues``, ``family`` and ``stage`` on every experiment. ``trading``: the sleeves the bot
    trades now (default: ``sleeve_specs()`` minus killed sleeves). ``files``: the experiment files
    (the caller's checkout, ``terminal/research_routes.py`` ``experiment_files``); each one with no row yet (``leaderboard.json`` is rebuilt only by ``python -m lab board``)
    is served as a ``NOT_RUN`` row with ``board: 'pending'``, so every view counts the same experiments (#2360). The
    rows the board holds, and their verdicts, are unchanged."""
    if not isinstance(board, dict):
        return board
    if trading is None:
        trading = set(sleeve_specs()) - set(killed_sleeves())
    out = []
    for e in board.get('experiments') or []:
        if not isinstance(e, dict):
            continue
        meta = experiment_meta(e['experiment']) if e.get('experiment') else {}
        out.append({**e, 'venues': meta.get('venues'), 'family': STRATEGY_FAMILY.get(e.get('strategy')), 'stage': stage(e, trading)})
    have = {e.get('experiment') for e in out}
    for name in files or []:
        if name not in have:
            row = {'experiment': name, 'verdict': 'NOT_RUN', 'trials': 0, 'board': 'pending',
                   'reasons': ['not on the board yet: lab/results/leaderboard.json predates this experiment file']}
            out.append({**row, 'venues': experiment_meta(name).get('venues'), 'family': None, 'stage': stage(row, trading)})
    return {**board, 'experiments': out}


# ------------------------------------------------------------------ pieces

def _iso(t: datetime) -> str:
    return book.iso(t)


def _t_stat(xs: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    mean = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (len(xs) - 1))
    return round(mean / (sd / math.sqrt(len(xs))), 2) if sd else None


def sleeve_forward(history: dict | None) -> dict:
    """The sleeve's forward NAV per executed session as cumulative return, with a t over its session returns."""
    nav = [[at, v] for at, v in ((history or {}).get('nav') or []) if _f(v) is not None]
    rets = [nav[i][1] / nav[i - 1][1] - 1 for i in range(1, len(nav)) if nav[i - 1][1]]
    return {'n': len(nav), 'pnl': round(nav[-1][1] - 1, 6) if nav else None, 't': _t_stat(rets),
            'since': (history or {}).get('first') or (nav[0][0] if nav else None), 'unit': 'return',
            'series': [[at, round(v - 1, 6)] for at, v in nav]}


# ``alphas[].forward.basis`` of the rows that are not Alpaca sleeves (those say ``'model'``): the AI ideas' record is
# priced from the bot's fills; research rows and the overlay have none. A scanner sets its own (``scanner_alpha``):
# ``'fills'`` when it has Kalshi demo fills, else ``'scorecard'`` (its settled signals), whatever its state.
AI_RETURN_BASIS = 'net P&L (closed after stressed costs, plus open) over today’s budget: allocation × equity'
FORWARD_BASIS = {'AI': 'fills', 'DEMO': 'scorecard', 'SHADOW': 'scorecard', 'FAILING': 'scorecard'}


# Freshness of the daily forward records (``meta.status: 'stale'`` beyond it): a weekend plus a market holiday.
FORWARD_STALE_H = 96
FILL_SOURCE = 'valuations.jsonl (lab/fill_nav.py)'
MODEL_SOURCE = 'state.json runs (lab/live.py)'


def fact_meta(series: list, source: str, basis: str, now: datetime | None, *, error: str | None = None,
              missing: str | None = None, env: str = 'paper') -> dict:
    """The #160 evidence contract (as amended on #122, 5847772265) for one served series: ``{as_of, source, env, basis,
    status, reason?}``. ``env`` is the account environment (the Alpaca sleeves trade ``paper``), ``basis`` what the
    number is (``broker-confirmed`` fills, ``modelled``). ``as_of`` is the
    latest record's time; ``status`` is ``failed`` when the source could not be read (``error``), ``missing`` when it
    has no records or its latest point is null (``missing`` gives the reason), ``stale`` when the latest record is older
    than ``FORWARD_STALE_H`` hours, else ``ok``. Never inferred by the UI."""
    as_of = series[-1][0] if series else None
    out = {'as_of': as_of, 'source': source, 'env': env, 'basis': basis}
    if error:
        return out | {'status': 'failed', 'reason': error}
    if not series:
        return out | {'status': 'missing', 'reason': missing or 'no records yet'}
    if series[-1][1] is None:
        return out | {'status': 'missing', 'reason': missing or 'the latest record has no value'}
    t = book._when(as_of)
    age_h = (now - t).total_seconds() / 3600 if t and now else None
    if age_h is not None and age_h > FORWARD_STALE_H:
        return out | {'status': 'stale', 'reason': f'latest record {age_h / 24:.1f} days old'}
    return out | {'status': 'ok'}


def fill_estimates(v: dict) -> list[str]:
    """The parts of a fill NAV epoch that are not broker-confirmed (``lab.accounting.fill_nav.history``): a pro-rata inception seed
    no seed attestation proves (#2826), fees taken from the schedule, regulatory fees booked as 0 before the catch-up
    line, and regulatory fees not read yet (``fee pending``). Empty when every input is a broker fill with its
    reported fee."""
    out = []
    att = v.get('seed_attestation') or {}
    if v.get('seeded') and att.get('status') != 'attested':
        out.append('inception holdings allocated pro rata from account positions, not filled'
                   + (f" ({att['reason']})" if att.get('reason') else ''))
    fees = v.get('estimated_fees') or []
    if fees:
        bases = sorted({b for _, bs in fees for b in bs})
        out.append(f"fees estimated ({', '.join(bases)}) on {len(fees)} valuation{'s' if len(fees) != 1 else ''}: the account reported none")
    unbooked = v.get('fees_unbooked') or 0
    if unbooked:
        out.append(f"regulatory fees (REG/TAF/CAT) booked as 0 on {unbooked} valuation{'s' if unbooked != 1 else ''}: "
                   'the catch-up line is not booked yet')
    if v.get('fees_pending'):
        out.append(f"fee pending: regulatory fees for {', '.join(v['fees_pending'])} not read yet"
                   + (f" ({v['fee_error']})" if v.get('fee_error') else ''))
    return out


def fill_forward(valuation: dict | None, *, error: str | None = None, now: datetime | None = None) -> dict:
    """``alphas[].forward_fill``: the sleeve's fill-attributed net NAV from its valuation records (``lab.accounting.fill_nav.history``)
    as cumulative return, null on an unavailable day (never 0), with a t over the returns between consecutive
    available points, the epoch's ``since`` (inception), the latest ``status``/``reason``, ``available_n`` of ``n``
    and ``fees_total`` (USD). ``model_nav`` is the model NAV (a level, not rebased) on the same valuation dates, so
    the two lines' gap is ``divergence``. ``pnl`` is the last *available* point and ``pnl_at`` its time (#138: a stale value is
    never read as today's). Without records: ``status: 'unavailable'`` and an empty series. ``meta`` (``fact_meta``)
    says ``failed`` when the records could not be read (``error``), not "no records yet". Its ``basis`` is
    ``broker-confirmed`` only when every input is a broker fill with its reported fee; a pro-rata seed no attestation
    proves, a scheduled fee, a regulatory fee booked as 0 or one not read yet makes it ``modelled`` with
    ``basis_reason`` (``estimated`` lists the same, #162 review). An attested seed adds ``seed_basis_residual_usd``
    (the inception marks against the fill prices, USD) and ``seed_attestation`` to ``meta`` (#2826)."""
    from lab.accounting import fill_nav
    v = valuation or {}
    series = [[at, round(x - 1, 6) if _f(x) is not None else None] for at, x in v.get('fill') or []]
    points = [x for _, x in series if x is not None]
    rets = [(1 + points[i]) / (1 + points[i - 1]) - 1 for i in range(1, len(points)) if 1 + points[i - 1]]
    reason = error and f'valuation records unreadable: {error}' or (v.get('reason') if v else 'no valuation records yet')
    estimated = fill_estimates(v)
    meta = fact_meta(series, FILL_SOURCE, 'modelled' if estimated else 'broker-confirmed', now, error=error, missing=reason)
    if estimated:  # broker fills in, but a component is estimated: the derived NAV is not broker-confirmed evidence
        meta['basis_reason'] = '; '.join(estimated)
    att = v.get('seed_attestation') or {}
    if att.get('status') == 'attested':  # #2826: the seed is the sleeve's own fills; its cost basis gap is shown
        meta['seed_basis_residual_usd'] = att.get('residual_usd')
        meta['seed_attestation'] = {k: att.get(k) for k in ('id', 'at', 'fills', 'mark_source')}
    return {'basis': 'fill', 'label': fill_nav.FILL_LABEL, 'model_label': fill_nav.MODEL_LABEL, 'n': len(series), 'available_n': len(points),
            'pnl': points[-1] if points else None, 'pnl_at': next((at for at, x in reversed(series) if x is not None), None),
            't': _t_stat(rets), 'since': v.get('inception'), 'unit': 'return',
            'status': v.get('status') or 'unavailable', 'reason': reason,
            'fees_total': v.get('fees_total'), 'config': v.get('config'), 'series': series,
            'model_nav': [[at, _f(x)] for at, x in v.get('model') or []],
            'fill_nav': [[at, _f(x)] for at, x in v.get('fill') or []],
            'estimated': estimated, 'meta': meta}


def divergence(valuation: dict | None, *, error: str | None = None, now: datetime | None = None) -> dict:
    """``alphas[].divergence``: model NAV minus fill NAV per valuation (null where the fill NAV is unavailable) and
    the latest available value, with its ``meta`` (basis ``modelled``: one side is the model NAV)."""
    v = valuation or {}
    series = [[at, _f(x)] for at, x in v.get('divergence') or []]
    latest = next((x for _, x in reversed(series) if x is not None), None)
    return {'latest': latest, 'unit': 'nav', 'series': series,
            'meta': fact_meta(series, FILL_SOURCE, 'modelled', now, error=error,
                              missing=v.get('reason') if v else 'no valuation records yet')}


def expected_curve(cagr, series: list) -> list | None:
    """The holdout CAGR compounded over the forward series' dates (cumulative return from the first date)."""
    cagr = _f(cagr)
    if cagr is None or not series or cagr <= -1:
        return None
    t0 = book._when(series[0][0])
    out = []
    for at, _ in series:
        t = book._when(at)
        if t0 is None or t is None:
            return None
        out.append([at, round((1 + cagr) ** ((t - t0).total_seconds() / 86400 / 365.25) - 1, 6)])
    return out


def holdout_curve(equity) -> tuple | None:
    """A results file's holdout ``equity`` ([[date, level], ...]) as (ordinal day, level) pairs, or None."""
    out = []
    for p in equity or []:
        t = book._when(p[0]) if isinstance(p, (list, tuple)) and len(p) == 2 else None
        v = _f(p[1]) if t else None
        if t is None or v is None or v <= 0:
            return None
        out.append((t.toordinal(), v))
    return tuple(out) or None


def pace_range(curve, ret, days, cash=None) -> dict | None:
    """``backtest.range``: the share (percent) of the holdout's windows of ``days`` calendar days whose return is under
    ``ret`` (ties count half), each window starting at a holdout point and ending at the first point ``days`` or more later. This asks
    whether a live record is behind its backtest by more than chance, which the expected line alone cannot (a strategy
    sits under its own average about half the time). ``cash(start, end)`` (ordinal days), when given, is what T-bills
    paid over a window: each window's return is then net of it, and ``ret`` must be too (``lab.research.drift``); a window it
    returns None for is left out."""
    ret, days = _f(ret), _f(days)
    if not curve or ret is None or days is None:
        return None
    out = {'days': round(days), 'windows': 0, 'percentile': None, 'p5': None, 'p50': None, 'verdict': 'too_early'}
    if days < RANGE_MIN_DAYS:
        return out
    rets, j = [], 0
    for i, (t0, v0) in enumerate(curve):
        j = max(j, i + 1)
        while j < len(curve) and curve[j][0] - t0 < days:
            j += 1
        if j == len(curve):
            break
        bill = cash(t0, curve[j][0]) if cash else 0.0
        if bill is not None:
            rets.append(curve[j][1] / v0 - 1 - bill)
    out['windows'] = len(rets)
    if len(rets) < RANGE_MIN_WINDOWS:
        return out
    rets.sort()
    pct = round(100 * (sum(r < ret for r in rets) + sum(r == ret for r in rets) / 2) / len(rets))  # ties at mid-rank
    out.update(percentile=pct, p5=round(rets[int(0.05 * (len(rets) - 1))], 6), p50=round(rets[(len(rets) - 1) // 2], 6),
               verdict='below' if pct < RANGE_BELOW else 'watch' if pct < RANGE_WATCH else 'in_range')
    return out


def fill_range(row: dict | None, fill: dict | None) -> dict | None:
    """``pace_range`` of a reconciled fill record (``forward_fill``): its return from inception to ``pnl_at``."""
    f = fill or {}
    start = book._when(f.get('since') or next((at for at, _ in f.get('series') or []), None))
    end = book._when(f.get('pnl_at'))
    if f.get('status') != 'reconciled' or start is None or end is None:
        return None
    return pace_range((row or {}).get('holdout_curve'), f.get('pnl'), (end - start).total_seconds() / 86400)


def backtest(row: dict | None, series: list | None = None, fill: dict | None = None) -> dict:
    if not row:
        return dict(EMPTY_BACKTEST)
    return {'holdout_sharpe': _f(row.get('holdout_sharpe')), 't': _f(row.get('holdout_t')), 'dsr': _f(row.get('dev_dsr')),
            'expected': expected_curve(row.get('holdout_cagr'), series or []), 'range': fill_range(row, fill)}


def money(items: list[dict], alpha: str) -> dict:
    """One alpha's money from ``book.holdings`` rows (critic round 3, rank 10: paper and demo money are never summed,
    AGENTS.md). On the paper account only (``book.is_paper``: Alpaca): ``exposure_usd`` (signed), ``gross_usd`` (each
    position's absolute value), ``today_pl`` and ``open_pl``. On the demo venues (the OKX/Bybit demo perps, the Kalshi
    demo bets): ``demo_usd`` and ``demo_open_pl`` (they report no day P&L, so there is no demo day figure).
    ``positions_n`` counts its positions on every venue, as before. Each sum is 0 when it holds nothing there and null
    when one of its positions lacks the figure (never a partial sum)."""
    mine = [i for i in items if i.get('alpha') == alpha]
    paper = [i for i in mine if book.is_paper(i.get('venue'))]
    demo = [i for i in mine if not book.is_paper(i.get('venue'))]

    def total(rows, k, size=False):
        s = book._sum(None if _f(i.get(k)) is None else abs(_f(i.get(k))) if size else _f(i.get(k)) for i in rows)
        return round(s, 2) if s is not None else None
    return {'exposure_usd': total(paper, 'usd'), 'gross_usd': total(paper, 'usd', size=True),
            'positions_n': len({(i['venue'], i['symbol']) for i in mine}), 'today_pl': total(paper, 'day_pnl'),
            'open_pl': total(paper, 'pnl'), 'demo_usd': total(demo, 'usd'), 'demo_open_pl': total(demo, 'pnl')}


def structure(venues: list[dict], own: str | None = None) -> str:
    """``alphas[].structure``: the alpha's own structure where it has one (``'hedge'`` for the overlay, a scanner's
    ``'pair'``/``'arb'``), else by the venues it executes on: two or more is ``'pair'`` (the same signal carried on each
    venue, e.g. a crypto sleeve on Alpaca and its OKX perps mirror), else ``'single'``. Reference venues never count."""
    if own:
        return own
    return 'pair' if len({v.get('id') for v in venues or [] if v.get('role') == 'execute'}) >= 2 else 'single'


def _universe_text(universe) -> str | None:
    if isinstance(universe, str):
        return universe[:60]
    u = [str(s) for s in universe or []]
    if not u:
        return None
    text = ', '.join(u[:4]) + (f' +{len(u) - 4}' if len(u) > 4 else '')
    return text[:60]


# Strategies whose signal has a hysteresis band, with the band ``live.explain`` and the strategy apply when the config
# names none (``exp.fixed.get('band', 0.0)``; ``strategies.sma_trend``, ``crypto_trend``, ``crypto_trend_basket``).
BANDED = {'sma_trend': 0.0, 'crypto_trend': 0.0, 'crypto_trend_basket': 0.0}
SIDES = ('long', 'short')


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def sleeve_config(name: str, row: dict | None) -> dict:
    """``{band, rebalance}`` of a sleeve as the trader runs it (``live.passing``: the experiment file's ``[fixed]`` under
    the leaderboard row's ``selected`` config). ``band`` is the signal's hysteresis band as a fraction (of the SMA for an
    SMA sleeve, of momentum for ``crypto_trend``): a banded strategy whose config names none gets its default, 0.0;
    null for any other strategy (``tsmom_ls``: the sign of momentum picks the side). Null where nothing is known."""
    def load():
        import tomllib
        return dict(tomllib.loads((LAB / 'experiments' / f'{name}.toml').read_text()).get('fixed') or {})
    config = {**_cached(('fixed', name), SPECS_TTL, load, {}), **((row or {}).get('selected') or {})}
    strategy = (row or {}).get('strategy')
    band = _number(config.get('band'))
    rebalance = _number(config.get('rebalance'))
    return {'band': band if band is not None else BANDED.get(strategy),
            'rebalance': int(rebalance) if rebalance is not None else None}


# ``live.run``'s note on a refused short that keeps an existing one (``shorts_skipped``): the account's whole short
KEPT_SHORT = re.compile(r'holding the existing (\d+(?:\.\d+)?)-share short')
SLEEVE_KEEPS = re.compile(r'this sleeve keeps (\d+)')  # the trader's own split, named in the reason since #2677


def _skipped_short(reason, q, refused: list | None = None):
    """What a sleeve holds of a short the trader refused (``live.run``: ``check_shorts`` found it not shortable or hard
    to borrow). The trader opens or enlarges no short then: the sleeve's target drops to 0, or, when the account already
    holds a short there (``keep``, which the reason names: ``holding the existing N-share short``), to its pro rata part
    of it, ``int(q * keep / total)`` with ``q`` the sleeve's refused target and ``total`` the sum of the refused targets
    of every sleeve that skipped it (a part that truncates to 0 is dropped). The plan's ``shares`` keep the refused
    target, so they are not what the sleeve holds. ``refused``: those sleeves' refused targets from the plan (this
    sleeve's alone by default), None where a sleeve's is not served. Returns the signed whole shares: 0 with no existing
    short, the trader's own split otherwise, null when a sharer's refused target is not in the plan (the AI sleeve's
    shares are not served there), so no split is guessed. A reason that names the sleeve's own part (``this sleeve
    keeps N``, since #2677 the split nets other sleeves' longs and puts the rounding remainder on the largest short) is
    read as is; the arithmetic above is for older reports."""
    m = KEPT_SHORT.search(str(reason or ''))
    if not m:
        return 0
    if (own := SLEEVE_KEEPS.search(str(reason))):  # the trader names what this sleeve kept (#2677: net of longs)
        return -int(own.group(1))
    refused = [q] if refused is None else refused
    if not refused or any(_number(r) is None or r >= 0 for r in refused):
        return None
    keep, total = -float(m.group(1)), sum(refused)
    return int(q * keep / total)  # live.run's arithmetic, in its order


def _held(sleeve: dict, asset: str, refused: list | None = None) -> tuple:
    """``(planned_qty, unit)``: the sleeve's planned holding of ``asset`` after the next session, signed whole shares
    from the plan's ``shares`` (ETFs) or signed USD from its ``notional`` (crypto); 0 when that book has no entry for the
    asset, and ``(None, None)`` when the plan serves neither book (nothing is claimed). A short the trader refused
    (``shorts_skipped``) is held as ``_skipped_short`` says, not at the refused target; ``refused`` is the refused
    targets of the plan's sleeves that skipped it. (Until critic round 3 this was ``held_qty``.)"""
    skipped = sleeve.get('shorts_skipped') if isinstance(sleeve.get('shorts_skipped'), dict) else {}
    for key, unit in (('shares', 'shares'), ('notional', 'usd')):
        book_ = sleeve.get(key)
        if isinstance(book_, dict):
            if asset in skipped:
                return _skipped_short(skipped[asset], book_.get(asset), refused), unit
            q = book_.get(asset)
            return (0 if q is None else _number(q)), unit
    return None, None


def _side(q) -> str | None:
    return 'long' if q and q > 0 else 'short' if q and q < 0 else None


# ``leanings[].held_basis`` (critic round 3, rank 1): what ``held_qty`` reads (see ``_current``).
HELD_BASES = ('journal', 'broker_none', 'journal_unverified')


def broker_holdings(accounts: dict | None) -> dict | None:
    """What the Alpaca strategy account holds, for ``leanings``' ``held_*``: ``{'held': {symbol key}, 'net': {symbol key:
    Σ journal targets}}`` by ``book._sym`` key ('BTC/USD' and 'BTCUSD' are one). ``held`` is every symbol of
    ``accounts.alpaca_positions`` with a non-zero quantity; ``net`` sums every sleeve's journal target
    (``accounts.sleeves[*].targets``, the AI ideas included): the sleeves share one account, which holds only their
    net, so a target the sleeves net to zero is held although the broker shows none. None when the positions are not a
    current read (``accounts.alpaca_strategy.status`` other than 'current': not read yet, or a failed read, when the
    service serves no positions), so no target is called unfilled on a read that did not happen."""
    acc = accounts if isinstance(accounts, dict) else {}
    account, positions = acc.get('alpaca_strategy'), acc.get('alpaca_positions')
    if not isinstance(account, dict) or account.get('status') != 'current' or account.get('error') or not isinstance(positions, list):
        return None
    held = set()
    for p in positions:
        if isinstance(p, dict):
            q = _f(p.get('qty'))
            if q if q is not None else _f(p.get('market_value')):
                held.add(book._sym(p.get('symbol')).upper())
    net: dict = {}
    for s in (acc.get('sleeves') or {}).values():
        for sym, t in ((s.get('targets') if isinstance(s, dict) else None) or {}).items():
            key = book._sym(sym).upper()
            net[key] = net.get(key, 0.0) + (_f(t) or 0.0)
    return {'held': held, 'net': net}


def _current(asset: str, journal: dict | None, broker: dict | None) -> tuple:
    """``(held_qty, held_basis)``: what the sleeve holds of ``asset`` now. ``held_qty`` is its target in the journal after
    its last executed session (``journal``: ``accounts.sleeves[sleeve]``, its ``targets`` in shares or USD; 0 when it
    has none), basis ``'journal'``; ``'journal_unverified'`` when the Alpaca positions are not a current read
    (``broker`` None); 0 with basis ``'broker_none'`` when the journal targets it but the Alpaca positions hold none of
    the symbol (and the sleeves' targets do not net to zero there: ``broker_holdings``). ``(None, None)`` when the
    journal serves no targets for the sleeve: nothing held is claimed."""
    targets = journal.get('targets') if isinstance(journal, dict) else None
    if not isinstance(targets, dict):
        return None, None
    key = book._sym(asset).upper()
    q = next((_number(v) for k, v in targets.items() if book._sym(k).upper() == key), None)
    q = 0 if q is None else q
    if broker is None:
        return q, 'journal_unverified'
    if q and key not in broker['held'] and abs(broker['net'].get(key) or 0.0) > 1e-9:
        return 0, 'broker_none'
    return q, 'journal'


def _pending(held, planned, *, skipped: bool, unfilled: bool, ls: bool, signal, raw, weight, shares: bool) -> tuple:
    """``(pending, by_signal)`` of a leaning (critic round 3, ranks 1, 19 and 30), from what the sleeve holds now
    (``held``), what the next session plans (``planned``) and explain. In this order:

    * 'short_skipped': a short the trader refused (unchanged);
    * 'unfilled': a journal target the Alpaca positions do not hold (``_current``'s 'broker_none');
    * 'flip': held and planned on opposite sides; 'exit': held, planned 0; 'entry': held 0, planned non-zero;
    * while the plan keeps the holding's side (or serves no book), what the signal says now acts at the next rebalance
      (``by_signal``): for a cadence sleeve explain's 'exit' (its daily target left the asset: the signal is out, or the
      sizing gave it none, so whatever ``signal`` says; dated by explain even when the session plans a resize) or 'entry';
      for tsmom_ls 'flip' (held against the signal's side), 'exit' (momentum flat) or 'entry' (a side, no target weight
      yet);
    * 'below_one_share': a share sleeve with a target weight whose planned shares round to 0 (was 'unfilled');
    * else null.

    With no journal (``held`` None: ``accounts.sleeves`` not served yet, e.g. before the account job's first run after
    a start) there is no held-vs-planned change and nothing is 'unfilled'; the signal rule reads the plan's holding
    instead (``planned``, as before round 3), so a plan-only exit or entry is still served. Null when the plan serves
    no book either."""
    held_side, planned_side = _side(held), _side(planned)
    small = shares and bool(weight) and planned == 0
    if skipped:
        return 'short_skipped', False
    if unfilled:
        return 'unfilled', False
    if held is None and planned is None:
        return None, False  # neither a journal nor a book: nothing is claimed
    if held is not None and planned is not None:
        if held_side and planned_side and held_side != planned_side:
            return 'flip', False
        if held_side and not planned_side:
            return 'exit', False
        if planned_side and not held_side:
            return 'entry', False
    side = held_side if held is not None else planned_side  # no journal: the plan's holding is the reference
    if side:
        if ls:
            return ('exit' if signal == 'flat' else 'flip' if signal in SIDES and signal != side else None), True
        return ('exit' if raw == 'exit' else None), True
    if small:
        return 'below_one_share', False
    if ls:
        return ('entry' if signal in SIDES and not weight else None), True
    return ('entry' if raw == 'entry' else None), True


def _stop_status(stopped, fired: bool, fill) -> str | None:
    """``leanings[].stop_status`` (critique round 4, rank 23): ``'executed'`` when the stop went out (the sleeve's own
    stop fill since its last session is in the ledger, ``fill``, or the trader holds the coin blocked from a stop that
    fired, ``fired``), ``'preview'`` for a stop only the preview's exit rule makes (the plan's ``stopped`` list), else
    null (no stop)."""
    if fill:
        return 'executed'
    if stopped:
        return 'executed' if fired else 'preview'
    return None


def _leaning(asset: str, x: dict, sleeve: dict, config: dict, refused: list | None = None, blocked: bool | None = False,
             journal: dict | None = None, broker: dict | None = None, session_at: str | None = None,
             stop_fill: dict | None = None) -> dict:
    """One ``leanings[]`` row: the served inputs (``momentum``, ``distance_pct``, ``side``, ``in``: the asset has a
    weight in the sleeve's target), what the sleeve holds now (``journal``, checked against ``broker``), what the next
    session plans and what its signal says now. Every value is read from the plan's ``explain``, books, ``stopped`` and
    ``shorts_skipped``, the journal's targets, the Alpaca positions, the trader's stop state (``blocked``: None when it
    was not served for a sleeve with an exit rule), the sleeve's stop fill since its last session (``stop_fill``) or the
    sleeve's config, never recomputed (see ``leanings``)."""
    weight = _f((sleeve.get('weights') or {}).get(asset))
    planned, unit = _held(sleeve, asset, refused)
    if unit is None and isinstance(journal, dict) and journal.get('unit') in ('shares', 'usd'):
        unit = journal['unit']
    held, basis = _current(asset, journal, broker)
    skipped = asset in (sleeve.get('shorts_skipped') if isinstance(sleeve.get('shorts_skipped'), dict) else {})
    ls = x.get('side') is not None  # tsmom_ls: the sign of momentum picks the side; explain serves no cadence for it
    signal = x.get('side') if ls else x.get('signal') if x.get('signal') in ('in', 'out') else None
    raw = x.get('pending') if x.get('pending') in ('exit', 'entry') else None
    # explain reads the strategy's targets, before the exit rule: a coin the rule stopped (this session, or earlier and
    # still blocked) is planned at none of it. A blocked stop counts while the plan holds none and explain does not say
    # 'entry' (the strategy's own target left it, which unblocks the coin: ``live.apply_exit_rule``). Without the
    # trader's stop state (``blocked`` None) an earlier stop cannot be ruled out: unknown, never a false no.
    if asset in ((sleeve.get('stopped') if isinstance(sleeve.get('stopped'), list) else None) or []):
        stopped, fired = True, bool(blocked)
    else:
        stopped = None if blocked is None else bool(blocked) and not planned and raw != 'entry'
        fired = bool(stopped)  # not on the preview's list: only the trader's block can have stopped it
    pending, by_signal = _pending(held, planned, skipped=skipped, unfilled=basis == 'broker_none', ls=ls, signal=signal, raw=raw,
                                  weight=weight, shares=unit == 'shares')
    rebalance = _number(x.get('rebalance'))
    rebalance = int(rebalance) if rebalance is not None else config.get('rebalance')
    when = x.get('next_rebalance') if isinstance(x.get('next_rebalance'), str) and x.get('next_rebalance') else None
    if when:
        note = None
    elif ls:
        note = f"the plan's explain serves no rebalance date for this sleeve{f'; its targets change every {rebalance} bars' if rebalance else ''}"
    elif rebalance == 1:
        note = 'rebalances daily: the target follows the signal at every session'
    else:
        note = "the plan's explain serves no rebalance date"
    differs = held is not None and planned is not None and held != planned
    pending_at = None if pending is None else session_at if differs and not by_signal else when
    return {'asset': asset, 'momentum': x.get('momentum'), 'distance_pct': x.get('distance_pct'), 'side': x.get('side'),
            'in': bool(weight), 'signal': signal, 'held_side': _side(held), 'held_qty': held, 'held_unit': unit, 'held_basis': basis,
            'planned_side': _side(planned), 'planned_qty': planned, 'pending': pending, 'pending_at': pending_at,
            'stopped': stopped, 'stop_status': _stop_status(stopped, fired, stop_fill), 'stop_fill': stop_fill or None,
            'rebalance': rebalance, 'next_rebalance': when, 'next_rebalance_note': note, 'band': config.get('band')}


def leanings(plan: dict | None, name: str, config: dict | None = None, stops: dict | None = None,
             journal: dict | None = None, broker: dict | None = None, fills: list | None = None) -> list | None:
    """The sleeve's per-asset rows from the plan, the journal and the Alpaca positions (critic round 2, rank 2; round 3,
    ranks 1, 19 and 30: what the sleeve holds now, what the next session plans, and what its signal says); null when
    the plan has no entry for it. Each row keeps ``momentum``, ``distance_pct``, ``side`` and ``in`` (a weight in the
    sleeve's planned target, which a held position keeps until the rebalance row) and adds:

    * ``signal``: ``explain.signal`` ('in'|'out', the daily band state) for sma_trend, crypto_trend and
      crypto_trend_basket; ``explain.side`` ('long'|'short'|'flat') for tsmom_ls;
    * ``held_side`` ('long'|'short'|null), ``held_qty``, ``held_unit`` and ``held_basis``: what the sleeve holds now, its
      target in the journal after its last executed session (``journal``: ``accounts.sleeves[name]``, whose ``targets``
      are signed whole shares or signed USD), 0 when it has none, or 0 when the Alpaca positions hold none of the
      symbol (``broker``: ``broker_holdings``); ``held_basis`` says which (``_current``: 'journal', 'broker_none',
      'journal_unverified' when the positions are not a current read); ``held_qty``, ``held_side`` and ``held_basis``
      null when the journal serves no targets for the sleeve. The trader journals a refused short at what it kept.
      ``held_unit`` is the plan's book's unit ('shares' for ETFs, 'usd' for crypto), else the journal's;
    * ``planned_side`` and ``planned_qty``: the next session's holding from the plan's ``shares`` or ``notional``
      (``_held``, until round 3 served as ``held_*``); 0 when the book has no entry, null when the plan serves no book.
      A short the trader refused (``shorts_skipped``) is planned at what it keeps (``_skipped_short``: 0, or its part of
      the existing short as ``live.run`` splits it), not the refused target; null when that split cannot be read;
    * ``pending`` ('flip'|'exit'|'entry'|'unfilled'|'below_one_share'|'short_skipped'|null, see ``_pending``) and
      ``pending_at``: the preview's ``session_at`` (``plan.value.session_at``, or ``plan.value.crypto.session_at`` for a
      crypto sleeve) when the change is the planned one (planned differs from held), otherwise explain's
      ``next_rebalance`` (a signal that acts at the next rebalance; null where explain serves no date); null when
      nothing is pending. Without a journal (a cold start) the signal rule reads ``planned`` and ``pending_at`` is
      ``next_rebalance``;
    * ``stopped``: the exit rule stopped the coin (the plan's ``stopped``, this session) or holds it blocked from an
      earlier stop (``stops``: ``live.stop_levels`` of the sleeve, from the account job; ``{}`` when served with no
      state for the sleeve), so the plan holds none of it until a fresh signal, whatever ``signal`` says; false for a
      sleeve without an exit rule (``exits.rule_for``); null for a sleeve with one when ``stops`` is None (not served:
      the account job has not run, or its Alpaca read failed before it) and the plan's list does not name the coin;
    * ``stop_status`` and ``stop_fill`` (critique round 4, rank 23; ``stopped`` keeps its meaning): ``stop_status`` is
      ``'executed'`` when the stop went out, ``'preview'`` for a stop only the preview's exit rule makes (``_stop_status``),
      null with no stop; ``stop_fill`` ``{at, price, qty}`` is the sleeve's own stop fill of the coin since its last
      session (``journal.updated``, its NAV point), from the ledger (``fills``: ``lab.accounting.ledger.sleeve_fills``, split path
      ``intraday_stop``; ``stop_fills``), null otherwise (none, an earlier one, or the ledger not read);
    * ``rebalance`` (rows between target changes: explain's, else the config's), ``next_rebalance`` (explain's own
      estimated date, never recomputed here; null when explain serves none, with ``next_rebalance_note`` saying why;
      the note is null when a date is served) and ``band`` (``sleeve_config``)."""
    v = (plan or {}).get('value') if isinstance((plan or {}).get('value'), dict) else plan if isinstance(plan, dict) else {}
    crypto = ((v or {}).get('crypto') or {}) if isinstance((v or {}).get('crypto'), dict) else {}
    books = [(v or {}).get('sleeves') or {}, crypto.get('sleeves') or {}]
    s, session_at = books[0].get(name), (v or {}).get('session_at')
    if not isinstance(s, dict):
        s, session_at = books[1].get(name), crypto.get('session_at')
    if not isinstance(s, dict) or not isinstance(s.get('explain'), dict):
        return None
    from lab.trading import exits
    config = config or {'band': None, 'rebalance': None}
    known = isinstance(stops, dict) or exits.rule_for(name) is None  # no exit rule: no coin of it is ever blocked
    stops = stops if isinstance(stops, dict) else {}

    def refused(asset):  # the refused targets of the plan's sleeves (the AI sleeve included) that skipped this short
        return [sl['shares'].get(asset) if isinstance(sl.get('shares'), dict) else None
                for b in books for sl in b.values() if isinstance(sl, dict) and asset in (sl.get('shorts_skipped') or {})]
    executed = stop_fills(name, (journal or {}).get('updated') if isinstance(journal, dict) else None, fills)
    return [_leaning(a, x, s, config, refused(a), bool((stops.get(a) or {}).get('blocked')) if known else None,
                     journal, broker, session_at if isinstance(session_at, str) and session_at else None,
                     executed.get(book._sym(a).upper()))
            for a, x in s['explain'].items() if isinstance(x, dict)]


def next_session(plan: dict | None, name: str, crypto: bool) -> dict:
    v = (plan or {}).get('value') if isinstance((plan or {}).get('value'), dict) else {}
    part = (v.get('crypto') or {}) if crypto else v
    orders = [o for o in part.get('orders') or [] if isinstance(o, dict) and any(isinstance(s, dict) and s.get('name') == name for s in o.get('sleeves') or [])]
    if not part.get('session_at'):
        return {'at': None, 'text': None}
    session = 'crypto session' if crypto else f"{v.get('session') or 'next'} session"
    return {'at': part['session_at'], 'text': f"{session}: {len(orders)} order{'s' if len(orders) != 1 else ''} planned"}


def kill_basis(kill, read=None) -> str:
    """``risk.kill_basis`` (#538 B2): what ``risk.kill`` rests on. ``'rule'`` when ``kill`` is a finite number (a user
    sleeve kill, a cap's kill, the incubation kill, a spec's kill, the AI sleeve's kill); ``'none'`` only when ``kill`` is
    null and ``read`` is ``'none'``: the sleeve list and the live kill rules were read and ``live.kill_rule`` found no rule
    for this sleeve (``sleeve_specs``); otherwise ``'unavailable'``: a read failed, the sleeve has no entry in the list
    read, or the row reads no kill rule. A missing kill is never 'none' by itself."""
    if isinstance(kill, (int, float)) and not isinstance(kill, bool) and math.isfinite(kill):
        return 'rule'
    return 'none' if kill is None and read == 'none' else 'unavailable'


def risk_used(drawdown, kill) -> float | None:
    """``risk.used`` (critic round 2, rank 14): the share of the kill drawdown used, ``drawdown ÷ kill`` (0.2: a fifth
    of the way to the kill; above 1 once past it, never capped). 0 when the alpha is not down (a positive AI-ideas
    measure); null without a finite drawdown and a negative kill."""
    d, k = _f(drawdown), _f(kill)
    if d is None or k is None or k >= 0:
        return None
    return round(max(0.0, d / k), 4)


def risk(drawdown, kill, read=None, as_of=None, live=None, kill_level=None) -> dict:
    """``alphas[].risk``: ``{drawdown, kill, kill_level, kill_basis, used, as_of, live}``. ``kill_level``: the model NAV level at the kill, ``peak × (1 + kill)``, from the same peak the drawdown reads (null without both). ``as_of`` is the time of the NAV point (or
    the plan read, for the AI ideas) the drawdown reads; null with no drawdown. ``live``: ``risk_live``, null where it is
    not estimated."""
    return {'drawdown': drawdown, 'kill': kill, 'kill_level': kill_level, 'kill_basis': kill_basis(kill, read), 'used': risk_used(drawdown, kill),
            'as_of': as_of if drawdown is not None else None, 'live': live}


def risk_live(nav, peak, kill, today_pl, capital, account: dict | None, *, realized, basis: str = LIVE_BASIS) -> dict | None:
    """``risk.live`` (critic round 3, rank 12; round 4, rank 2): ``{drawdown_est, used_est, realized_since_usd, pp_left,
    at, basis}``, a labelled estimate of a sleeve's drawdown now, between its sessions. The model NAV at ``risk.as_of``
    (``nav``) moved by two parts over its journal capital, ``nav × (1 + (today_pl + realized) / capital)``, against the
    served ``peak`` (0 at or above it): the open legs' paper day P&L (``today_pl``, ``money``: Alpaca's
    ``unrealized_intraday_pl`` of its positions) and what it realized since that NAV point (``realized``,
    ``realized_parts``, served as ``realized_since_usd``). ``used_est`` is its share of the kill (``risk_used``),
    ``pp_left`` the distance to it, ``drawdown_est − kill`` (0.156: 15.6 points left; negative past it); ``at`` the Alpaca
    read the day P&L comes from (``accounts.alpaca_strategy.asOf``); ``basis`` ``LIVE_BASIS`` (``LIVE_BASIS_BOOKED``
    when the minute stops are the trader's booking). Null without a kill rule, a model NAV and peak, a capital, a paper
    day P&L, a current Alpaca read (a failed read serves no positions, whose empty sum is no day P&L) or the realized part
    (null: not a partial estimate). ``realized`` is keyword-only and required: a caller from before it (the six
    positional arguments) fails loudly instead of serving the open legs alone. Callers use ``live_risk``, which reads
    both parts as the desk does. The kill rule never reads it: it checks at the session, on closes (``risk.drawdown``,
    unchanged)."""
    nav, peak, kill, pl, capital, realized = _f(nav), _f(peak), _f(kill), _f(today_pl), _f(capital), _f(realized)
    acct = account if isinstance(account, dict) else {}
    if (None in (nav, peak, kill, pl, capital, realized) or peak <= 0 or capital <= 0 or kill >= 0
            or acct.get('status') != 'current'):
        return None
    drawdown = round(min(0.0, nav * (1 + (pl + realized) / capital) / peak - 1), 6)
    return {'drawdown_est': drawdown, 'used_est': risk_used(drawdown, kill), 'realized_since_usd': round(realized, 2),
            'pp_left': round(drawdown - kill, 6), 'at': acct.get('asOf'), 'basis': basis}


def live_risk(name: str, sleeve: dict | None, kill, items: list | None, account: dict | None, *, fills: list | None,
              journal: dict | None) -> dict | None:
    """``risk.live`` of Alpaca sleeve ``name``: the one entry point the desk (``sleeve_alpha``) and the bell
    (``lab.core.notifications``' kill_near on the estimate) both call, so they read the same estimate from the same inputs
    (review of #747, finding 2). ``sleeve``: the sleeve's journal record as served (``accounts.sleeves[name]``) or as the
    account job holds it (``nav``, ``peak``, ``capital``, ``updated``); ``kill``: its kill drawdown; ``items``:
    ``book.holdings`` (``money``: the open legs' paper day P&L); ``account``: the Alpaca strategy read
    (``accounts.alpaca_strategy``, the account job's ``account``); ``fills``: ``ledger_fills`` (None: not read);
    ``journal``: the account job's journal record of the sleeve (``JOBS['account'].value.sleeves[name]``: its ``marks``,
    ``weights``, ``notional`` and ``realized_pnl``; the bell passes the same record as ``sleeve``). Null where
    ``risk_live`` is: without the ledger, or a journal record of the same NAV point where the realized part needs one."""
    s = sleeve if isinstance(sleeve, dict) else {}
    nav, peak = _f(s.get('nav')), _f(s.get('peak'))
    crypto = (True if s.get('unit') == 'usd' or s.get('kind') == 'crypto' or isinstance(s.get('notional'), dict)
              else False if s.get('unit') == 'shares' or isinstance(s.get('shares'), dict) else None)
    realized, booked = realized_parts(name, s.get('updated') if nav and peak else None, fills, journal_at(s, journal),
                                      until=(account or {}).get('asOf') if isinstance(account, dict) else None, crypto=crypto)
    return risk_live(nav, peak, kill, money(items or [], name)['today_pl'], s.get('capital'), account, realized=realized,
                     basis=LIVE_BASIS_BOOKED if booked else LIVE_BASIS)


def journal_at(sleeve: dict | None, journal: dict | None) -> dict | None:
    """The account job's journal record of a sleeve (``journal``: ``JOBS['account'].value.sleeves[name]``: its marks,
    weights, notional and the stops' ``realized_pnl``, which ``accounts.sleeves`` does not serve) when it names the same
    NAV point (``updated``) as ``sleeve`` (``accounts.sleeves[name]``); None otherwise, so a later session's record never
    prices or explains an earlier NAV point."""
    s, j = sleeve if isinstance(sleeve, dict) else {}, journal if isinstance(journal, dict) else None
    if j is None or not s.get('updated') or s.get('updated') != j.get('updated'):
        return None
    return j


def nav_marks(sleeve: dict | None, journal: dict | None) -> dict | None:
    """The sleeve's marks at its NAV point (``risk.as_of``): the journal's ``marks`` (the closes its model NAV was
    marked at, by symbol: for a crypto sleeve the prior UTC day's close, ``lab.trading.live``), which ``accounts.sleeves`` does
    not serve. ``sleeve``: ``accounts.sleeves[name]``; ``journal``: the account job's journal entry of the same sleeve.
    None unless both name the same NAV point (``journal_at``)."""
    return _marks(journal_at(sleeve, journal))


def _marks(journal: dict | None) -> dict | None:
    j = journal if isinstance(journal, dict) else {}
    if not isinstance(j.get('marks'), dict):
        return None
    return {book._sym(k).upper(): _f(v) for k, v in j['marks'].items() if _f(v)}


def stopped_since(journal: dict | None) -> set | None:
    """The coins the trader's minute stop sold for a sleeve since its NAV point, from its journal record (``journal_at``):
    the session writes ``notional`` for every coin of ``weights``, and ``lab.trading.live.check_intraday_stops`` drops a coin from
    ``notional`` the moment its stop fires (booking the leg's move into ``realized_pnl``), so they are the coins of
    ``weights`` missing from ``notional``. None when the record cannot tell (not read, or no ``weights`` and
    ``notional``)."""
    j = journal if isinstance(journal, dict) else {}
    if not isinstance(j.get('weights'), dict) or not isinstance(j.get('notional'), dict):
        return None
    return {book._sym(k).upper() for k in j['weights'] if k not in j['notional']}


def minute_stops(name: str) -> bool:
    """Whether sleeve ``name`` has a minute-checked stop (``lab.trading.exits.rule_for``, trigger ``'intraday'``): the only stop
    ``lab.trading.live.check_intraday_stops`` sells between sessions, and the only sender of ``lab-stop-`` orders. True when the
    rule cannot be read (never a false no)."""
    try:
        from lab.trading import exits
        rule = exits.rule_for(name)
    except Exception:
        return True
    return bool(rule) and getattr(rule, 'trigger', None) == 'intraday'


def _mine(fills, name: str, as_of) -> list | None:
    """``(fill, fraction, time)`` of the fills since ``as_of`` that their split record gives sleeve ``name``
    (``fills``: ``lab.accounting.ledger.sleeve_fills``), oldest first; None when that cannot be told (no fills read, no NAV point,
    or one of the sleeve's fills has no readable time)."""
    t0 = book._when(as_of) if as_of else None
    if not isinstance(fills, list) or t0 is None:
        return None
    out = []
    for f in fills:
        frac = _f(((f.get('sleeves') if isinstance(f, dict) else None) or {}).get(name))
        if not frac:
            continue
        t = book._when(f.get('at')) if f.get('at') else None
        if t is None:
            return None
        if t >= t0:
            out.append((f, frac, t))
    return out


SESSION_PATHS = ('crypto_session', 'equity_session')  # split record paths of the orders a session sends
FINAL = ('split', 'inferred', 'direct')  # attribution statuses that say whose a fill is (``lab.accounting.ledger.STATUSES``)


def _unresolved(f: dict) -> bool:
    """A fill whose sleeves are not known yet and that may be a sleeve's: not attributed (status None before
    ``lab.accounting.ledger.attribute`` reaches it, or ``'unattributed'``: its split record not read, not found, ambiguous or not
    matching the fill) and not known to be another placer's (``bot`` False: a probe, or an order the bot did not place)
    or no sleeve's (``split_empty``: its split record was read and gives no sleeve a part, final, as ``lab.accounting.fill_nav``
    books it; #760, review of #747: it held the estimate of every sleeve of its asset class until the next session)."""
    return f.get('status') not in FINAL and f.get('bot') is not False and not f.get('split_empty')


def _crypto_symbol(symbol) -> bool:
    s = str(symbol or '')
    return '/' in s or (s.endswith('USD') and len(s) > 5)  # lab.accounting.ledger._is_crypto


def realized_parts(name: str, as_of, fills, journal: dict | None, *, until=None, crypto: bool | None = None) -> tuple:
    """``(realized_since_usd, booked)`` for ``risk.live`` (critique round 4, rank 2; review of #747, finding 1): what
    sleeve ``name`` realized since its NAV point (``as_of``, ``risk.as_of``), in USD, up to ``until`` (the Alpaca read
    its open legs come from, so a fill after it, still in those legs, is not counted twice), and whether its minute
    stops are the trader's booking (``booked``).

    For each fill in that window that its split record gives the sleeve (``fills``: ``lab.accounting.ledger.sleeve_fills``, a
    signed fraction ``sleeves[name]``), the sleeve's part ``q`` (+ bought, − sold) priced against the sleeve's mark of
    the symbol at ``as_of`` (``journal['marks']``: for a crypto sleeve the prior UTC day's close, not the session's fill
    price): ``−q × (fill price − mark)``, less its share of the fill's fee (by absolute fraction, as ``lab.accounting.fill_nav``
    splits fees). A sale books the leg's move from its mark to the exit, which the open legs' day P&L no longer carries;
    a buy books what it paid over the mark. The journal keeps marks only for the session's new targets, so a session
    order's fill of a symbol the new target left (``SESSION_PATHS``) is priced at itself: its fee only (the model NAV
    takes that exit at the mark).

    A minute stop (``minute_stops``) can sell a leg the ledger does not show yet: ``lab.trading.live`` drops the coin from the
    journal at once, so the open legs no longer carry it, while the ledger syncs every 5 minutes and attributes the fill
    to the sleeve only once its split record is read. So for a sleeve with a minute stop, when a coin its journal record
    says was stopped since the NAV point (``stopped_since``) has no fill attributed to the sleeve in the window, or a
    stop fill of such a coin is not attributed yet, every minute stop of the sleeve since the NAV point is counted at
    the trader's own booking, the journal's ``realized_pnl`` (its fills of path ``intraday_stop`` are then left out, never
    counted twice), and ``booked`` is True. 0.0 when it has nothing in the window.

    Null (not 0, never a partial sum) when it cannot be told: the ledger was not read, there is no NAV point, a fill
    that may be the sleeve's has no readable time, a fill since the NAV point that may be a sleeve's is not attributed
    yet (``_unresolved``: a bot order of the sleeve's asset class, ``crypto``, that is not a stop another sleeve's
    journal accounts for; usually for one ledger sync, but until the next session's NAV point when its split record is
    missing, ambiguous or does not match it), a sleeve with a minute stop has no journal record that tells its stopped
    coins, its booking is needed and missing, or a fill to price has no mark (the journal record not read included)."""
    t0 = book._when(as_of) if as_of else None
    t1 = book._when(until) if until else None
    if not isinstance(fills, list) or t0 is None:
        return None, False
    j = journal if isinstance(journal, dict) else None
    minute = minute_stops(name)
    stopped = stopped_since(j) if minute else set()
    if stopped is None:
        return None, False  # a stop since the NAV point that the ledger has not got cannot be ruled out
    mine, stop_coins, pending = [], set(), False
    for f in fills:
        if not isinstance(f, dict):
            continue
        frac = _f((f.get('sleeves') or {}).get(name))
        if not frac and not _unresolved(f):
            continue  # another sleeve's, or a probe's, or not the bot's
        if not frac and crypto is not None and _crypto_symbol(f.get('symbol')) != crypto:
            continue  # not attributed yet, but of the other asset class: never this sleeve's
        t = book._when(f.get('at')) if f.get('at') else None
        if t is None:
            return None, False
        if t < t0 or (t1 is not None and t > t1):
            continue
        sym = book._sym(f.get('symbol')).upper()
        if frac:
            mine.append((f, frac))
            if f.get('path') == 'intraday_stop':
                stop_coins.add(sym)
        elif str(f.get('client_order_id') or '').startswith('lab-stop-'):
            # only a sleeve with a minute stop sends one, and its journal names every coin it stopped since the NAV point
            pending = pending or (minute and sym in stopped)
        else:
            return None, False  # a bot order since the NAV point whose sleeves are not known yet
    booked = bool(stopped) and (pending or not stopped <= stop_coins)
    total = 0.0
    if booked:
        total = _f((j or {}).get('realized_pnl'))
        if total is None:
            return None, False
        mine = [(f, frac) for f, frac in mine if f.get('path') != 'intraday_stop']
    marks = _marks(j)
    if mine and marks is None:
        return None, False
    for f, frac in mine:
        qty, price, fee = _f(f.get('qty')), _f(f.get('price')), _f(f.get('fee')) or 0.0
        mark = marks.get(book._sym(f.get('symbol')).upper())
        if mark is None and f.get('path') in SESSION_PATHS:
            mark = price
        if mark is None or qty is None or price is None:
            return None, False
        gross = sum(abs(_f(v) or 0.0) for v in f['sleeves'].values()) or abs(frac)
        q = (1 if f.get('side') == 'buy' else -1) * qty * frac
        total += -q * (price - mark) - fee * abs(frac) / gross
    return total, booked


def realized_since(name: str, as_of, fills, journal: dict | None, *, until=None, crypto: bool | None = None) -> float | None:
    """``risk.live.realized_since_usd``: the value of ``realized_parts``."""
    return realized_parts(name, as_of, fills, journal, until=until, crypto=crypto)[0]


def stop_fills(name: str, as_of, fills) -> dict:
    """The stops sleeve ``name`` executed since its last session (``as_of``): its fills of split path ``intraday_stop``
    at or after it, ``{symbol key: {at, price, qty}}`` per coin (``at`` the last fill's time, ``price`` the average of
    its part, ``qty`` its part sold). Empty when none is known (the ledger not read included)."""
    out: dict = {}
    for f, frac, _ in _mine(fills, name, as_of) or []:
        qty, price = _f(f.get('qty')), _f(f.get('price'))
        if f.get('path') != 'intraday_stop' or not qty or price is None:
            continue
        s = out.setdefault(book._sym(f.get('symbol')).upper(), {'at': None, 'qty': 0.0, 'usd': 0.0})
        s.update(at=f.get('at'), qty=s['qty'] + abs(qty * frac), usd=s['usd'] + abs(qty * frac) * price)
    return {k: {'at': s['at'], 'price': round(s['usd'] / s['qty'], 6), 'qty': round(s['qty'], 9)} for k, s in out.items() if s['qty']}


def ledger_fills(sleeves: dict | None) -> list | None:
    """The fills ``build`` reads (``lab.accounting.ledger.sleeve_fills``) since the earliest NAV point of the served sleeves
    (``accounts.sleeves[*].updated``); None when no sleeve has one or the ledger cannot be read."""
    times = [(book._when(s.get('updated')), s.get('updated')) for s in (sleeves or {}).values() if isinstance(s, dict) and s.get('updated')]
    times = [x for x in times if x[0] is not None]
    if not times:
        return None
    try:
        from lab.accounting import ledger
        return ledger.sleeve_fills(min(times)[1])
    except Exception:
        return None


# ------------------------------------------------------------------ the rows

def sleeve_alpha(name: str, *, spec, killed, sleeve, history, row, items, plan, hedge_value, now, valuation=None,
                 valuation_error: str | None = None, hedge=None, stops: dict | None = None, account: dict | None = None,
                 broker: dict | None = None, fills: list | None = None, journal: dict | None = None, forward_benchmark=None,
                 drift: dict | None = None) -> dict:
    """One Alpaca sleeve's row. ``sleeve``: ``accounts.sleeves[name]`` (the journal: NAV, peak, capital, targets);
    ``account``: ``accounts.alpaca_strategy`` (``live_risk``'s read); ``broker``: ``broker_holdings`` (``leanings``);
    ``fills``: ``lab.accounting.ledger.sleeve_fills`` (``live_risk``, ``stop_fills``; None when not read); ``journal``: the account
    job's journal entry of the sleeve (``live_risk``: its marks, weights, notional and the stops' booking)."""
    crypto = (sleeve or {}).get('unit') == 'usd' or (sleeve or {}).get('kind') == 'crypto'
    tier = (spec or {}).get('tier') or (sleeve or {}).get('tier') or (history or {}).get('tier')
    state = 'FAILING' if killed else {'promoted': 'PASS', 'incubation': 'INCUBATE', 'treasury': 'OVERLAY'}.get(tier, 'RESEARCH')
    nav, peak = _f((sleeve or {}).get('nav')), _f((sleeve or {}).get('peak'))
    drawdown = round(nav / peak - 1, 6) if nav and peak else (_f((killed or {}).get('drawdown')) if killed else None)
    as_of = (sleeve or {}).get('updated') if nav and peak else (killed or {}).get('at') if killed else None
    from lab.research import registry
    kill = (spec or {}).get('kill', registry.INCUBATION['kill_drawdown'] if tier == 'incubation' else None)
    forward = {**sleeve_forward(history), 'basis': 'model'}
    forward['meta'] = fact_meta(forward['series'], MODEL_SOURCE, 'modelled', now, missing='no executed session yet')
    venues = [{'id': 'alpaca', 'role': 'execute'}]
    mirror_failed = crypto and (hedge or {}).get('state') == 'unknown' and (hedge or {}).get('failed_source') == 'hedge'
    current_hedge = {} if mirror_failed else hedge_value or {}
    mirror = current_hedge.get('mirror') or {}
    held = {str(k).replace('/', '-') for k in ((sleeve or {}).get('targets') or {})}
    perps_venue = book.VENUE_OF_LABEL.get(current_hedge.get('venue'))
    if crypto and perps_venue and any(_f(mirror.get(p)) for p in held):
        venues.append({'id': perps_venue, 'role': 'execute'})
    nxt = next_session(plan, name, crypto)
    if mirror_failed:
        nxt = {**nxt, 'text': '; '.join(filter(None, [nxt['text'], 'perps mirror unknown: the hedge job failed']))}
    gate = []
    if tier == 'incubation':
        first = book._when((history or {}).get('first'))
        months = round((now - first).total_seconds() / 86400 / DAYS_PER_MONTH, 1) if first else 0.0
        need = registry.INCUBATION['forward_months_to_graduate']
        gate = [{'label': 'forward months', 'value': months, 'need': need, 'ok': months >= need},
                {'label': 'drawdown vs kill', 'value': drawdown, 'need': kill, 'ok': drawdown is not None and drawdown > kill}]
    cash = money(items, name)
    live = None if killed else live_risk(name, sleeve, kill, items, account, fills=fills, journal=journal)
    forward_fill = fill_forward(valuation, error=valuation_error, now=now)
    return {'id': name, 'name': NAMES.get(name, name), 'family': STRATEGY_FAMILY.get((row or {}).get('strategy')),
            'edge': EDGE.get(name) or _universe_text((row or {}).get('universe')), 'hypothesis': (row or {}).get('hypothesis'),
            'venues': venues, 'structure': structure(venues), 'state': state,
            'allocation': (spec or {}).get('allocation') if not killed else 0.0, 'cap': (spec or {}).get('cap'), **cash,
            # the owner's pause (live.SLEEVE_PAUSES): the trader skips the sleeve, so no page counts it as live (#2360)
            'paused': (spec or {}).get('paused'),
            'risk': risk(drawdown, kill, (spec or {}).get('kill_basis'), as_of, live,
                         round(peak * (1 + kill), 6) if nav and peak and kill is not None and -1 < kill < 0 else None), 'forward': forward,
            'forward_fill': forward_fill, 'forward_benchmark': forward_benchmark, 'drift': drift,
            'divergence': divergence(valuation, error=valuation_error, now=now),
            'backtest': backtest(row, forward['series'], forward_fill), 'gate': gate,
            'next': {'at': None, 'text': ' '.join(filter(None, ('killed', str(killed.get('at') or '')[:10]))) + ': stopped until revived by hand'}
            if killed else nxt,
            **({'mirror_state': 'unknown', 'mirror_failed_at': hedge.get('failed_at')} if mirror_failed else {}),
            'experiment': name if row else None,
            'leanings': leanings(plan, name, sleeve_config(name, row), stops, journal=sleeve, broker=broker, fills=fills)}


def ai_alpha(book_raw: dict | None, plan_ai: dict | None, items: list, limits: dict, plan_at: str | None = None,
             read_failed: bool = False) -> dict:
    """The AI-ideas sleeve, shaped like every other sleeve's row (#3008). Its P&L is the closed, fill-priced ideas (net of
    stressed costs) plus the broker's open P&L, so ``forward`` reads in the unit of a sleeve's: ``unit`` ``'return'``,
    ``pnl`` the net P&L over the sleeve's budget (``plan_ai.budget``: the allocation × equity the trader sizes from today;
    ``forward.return_basis`` says so) and ``series`` the cumulative closed P&L over that budget. ``forward.usd`` carries
    the dollars the return is made of, one identity: ``gross`` (closed ideas before costs) − ``costs`` = ``realized``,
    ``realized`` + ``open`` (the broker's unrealized P&L of the sleeve's positions, before exit costs) = ``net``,
    ``net`` ÷ ``budget`` = ``pnl``. ``open``, ``net`` and ``pnl`` are null, never the realized part alone, when the mark is
    not whole: a position lacks its P&L, the Alpaca read failed (``read_failed``: ``accounts.alpaca_strategy.status``
    'failed', when the service passes no positions and ``book.holdings`` would sum none to 0), or an open idea's symbol
    has no holdings row of the sleeve. ``forward.n`` (= ``n_closed``) counts closed ideas, not sessions (``noun``).
    ``risk.drawdown`` is the loss against the budget that the kill rule reads (``(realized + unrealized) ÷ budget`` from
    the plan, ``plan_at`` when it was read), floored at 0: negative is down, as for every sleeve. The rule is a loss against
    the budget since the start, not a fall from a peak."""
    b = book_raw if isinstance(book_raw, dict) else {}
    record = sorted([c for c in b.get('closed') or [] if isinstance(c, dict) and c.get('status') == 'closed' and _f(c.get('pnl')) is not None],
                    key=lambda c: str(c.get('exited_at') or ''))
    start = _f(b.get('realized_before')) or 0.0
    p = plan_ai if isinstance(plan_ai, dict) else {}
    budget, realized, unrealized = _f(p.get('budget')), _f(p.get('realized')), _f(p.get('unrealized'))
    budget = budget if budget and budget > 0 else None
    series, cum = [], start
    for c in record:
        cum += c['pnl']
        if budget:
            series.append([c.get('exited_at'), round(cum / budget, 6)])
    net_loss = (realized + unrealized) / budget if budget and realized is not None and unrealized is not None else None
    drawdown = round(min(0.0, net_loss), 6) if net_loss is not None else None
    kill = limits.get('kill_drawdown')
    killed = bool(b.get('killed') or p.get('killed'))
    venues = [{'id': 'alpaca', 'role': 'execute'}]
    held = money(items, AI_SLEEVE)
    pnl = round(cum, 2) if record or start else 0.0
    costs = round(sum(_f(c.get('costs')) or 0.0 for c in record), 2)
    ideas = b.get('ideas') if isinstance(b.get('ideas'), dict) else {}
    holding = [i for i in ideas.values() if isinstance(i, dict) and i.get('status') in ('open', 'exiting')]
    n_open = len(holding)
    marked = {book._sym(i.get('symbol')) for i in items if i.get('alpha') == AI_SLEEVE and i.get('venue') == 'alpaca'}
    whole = not read_failed and all(book._sym(i.get('symbol')) in marked for i in holding)
    open_pl = held['open_pl'] if whole else None
    net = round(pnl + open_pl, 2) if open_pl is not None else None
    usd = {'gross': round(pnl + costs, 2), 'costs': costs, 'realized': pnl, 'open': open_pl, 'net': net, 'budget': round(budget, 2) if budget else None}
    return {'id': AI_SLEEVE, 'name': NAMES[AI_SLEEVE], 'family': 'ai', 'edge': EDGE[AI_SLEEVE], 'hypothesis': HYPOTHESIS[AI_SLEEVE],
            'venues': venues, 'structure': structure(venues), 'state': 'FAILING' if killed else 'AI',
            'allocation': limits.get('allocation'), **held,
            'risk': risk(drawdown, kill, as_of=plan_at),
            'forward': {'n': len(record), 'noun': 'closed ideas', 'pnl': round(net / budget, 6) if net is not None and budget else None,
                        't': _t_stat([c['pnl'] for c in record]), 'since': series[0][0] if series else None, 'unit': 'return',
                        'return_basis': AI_RETURN_BASIS, 'series': series, 'usd': usd,
                        'n_closed': len(record), 'n_open': n_open, 'open_pl': open_pl, 'net': net},
            'backtest': dict(EMPTY_BACKTEST),
            'gate': [{'label': 'drawdown vs kill', 'value': drawdown, 'need': kill, 'ok': drawdown is not None and kill is not None and drawdown > kill and not killed}],
            'next': {'at': None, 'text': 'stopped: kill rule hit, revived by hand' if killed else
                     f"{len(b.get('ideas') or {})} idea{'s' if len(b.get('ideas') or {}) != 1 else ''} open or pending"},
            'experiment': None, 'leanings': None}


def ratings_alpha(view: dict | None, valuation: dict | None, items: list, *, plan: dict | None = None, killed: dict | None = None,
                  valuation_error: str | None = None, now: datetime | None = None) -> dict:
    """The AI-ratings sleeve (ADR 0038), shaped like an Alpaca sleeve's row (#3008). ``view``: ``terminal.service.ai_ratings_view``
    (the trader's book of the sleeve: its fill NAV, peak, drawdown, realized and unrealized USD, ``holdings`` and ``budget``);
    ``valuation``: its fill valuation records (``lab.accounting.fill_nav.history``). The sleeve has no model NAV, so its
    record is the fill NAV: ``forward`` (unit ``'return'``, ``basis`` ``'fills'``) and ``forward_fill`` carry the same
    available points, and ``risk.drawdown`` is the fill NAV's fall from its peak (negative is down) against the kill rule
    the book checks (``live.SLEEVE_KILLS``). ``ai`` carries what the strategy detail shows: the book's USD figures and the
    holdings with the rating each came from."""
    from lab.trading import live
    now = now or datetime.now(timezone.utc)
    v = view if isinstance(view, dict) else {}
    bk = v.get('book') if isinstance(v.get('book'), dict) else {}
    nav, peak = _f(bk.get('nav')), _f(bk.get('peak'))
    drawdown = round(nav / peak - 1, 6) if nav and peak else None
    kill = (live.SLEEVE_KILLS.get(RATINGS_SLEEVE) or {}).get('kill')
    killed = killed or v.get('killed')
    ff = fill_forward(valuation, error=valuation_error, now=now)
    series = [pt for pt in ff['series'] if pt[1] is not None]
    venues = [{'id': 'alpaca', 'role': 'execute'}]
    forward = {'n': ff['available_n'], 'noun': 'sessions', 'pnl': ff['pnl'], 't': ff['t'], 'since': ff['since'] or (series[0][0] if series else None),
               'unit': 'return', 'return_basis': 'fill NAV of the sleeve’s own fills, net of fees', 'series': series, 'basis': 'fills',
               'meta': ff['meta']}
    holdings = [h for h in v.get('holdings') or [] if isinstance(h, dict)]
    nxt = next_session(plan, RATINGS_SLEEVE, False)
    waiting = 'rebalances weekly on the newest Overweights' if holdings else 'waiting for its first Overweights'
    return {'id': RATINGS_SLEEVE, 'name': NAMES[RATINGS_SLEEVE], 'family': 'ai', 'edge': EDGE[RATINGS_SLEEVE], 'hypothesis': HYPOTHESIS[RATINGS_SLEEVE],
            'venues': venues, 'structure': structure(venues), 'state': 'FAILING' if killed else 'AI',
            'allocation': 0.0 if killed else live.RATINGS_ALLOCATION, **money(items, RATINGS_SLEEVE),
            'risk': risk(drawdown, kill, 'rule' if kill is not None else None, bk.get('as_of'), None,
                         round(peak * (1 + kill), 6) if nav and peak and kill is not None and -1 < kill < 0 else None),
            'forward': forward, 'forward_fill': ff, 'divergence': None, 'backtest': dict(EMPTY_BACKTEST),
            'gate': [{'label': 'drawdown vs kill', 'value': drawdown, 'need': kill, 'ok': drawdown is not None and kill is not None and drawdown > kill and not killed}],
            'next': {'at': None, 'text': 'stopped: kill rule hit, revived by hand'} if killed else {'at': nxt['at'], 'text': nxt['text'] or waiting},
            'ai': {'kind': 'ratings', 'budget': v.get('budget'), 'book': dict(bk), 'holdings': holdings, 'stops': v.get('stops') or {},
                   'rebalance': v.get('rebalance')},
            'experiment': None, 'leanings': None}


def scanner_state(name: str, statuses: dict) -> str:
    from lab.predmarkets import paper_book
    status = statuses.get(name)
    if status == 'failing':
        return 'FAILING'
    if not paper_book.allowed({'scanner': name, 'market': ''}, statuses):
        return 'SHADOW'
    return 'DEMO'


def scanner_fills(ledger: dict | None, name: str) -> dict | None:
    """``forward.fills`` of a scanner (critic round 3, rank 9): its closed Kalshi demo trades from the fill ledger
    (``ledger.by['kalshi:<name>']``, ``lab.accounting.ledger.summary``: round trips and settlements, P&L net of fees),
    ``{trades, net_usd, fees_usd, wins}``. Null when it has none: money the demo account made or lost, not a scorecard."""
    b = ((ledger if isinstance(ledger, dict) else {}).get('by') or {}).get(f'kalshi:{name}')
    trades = _number((b or {}).get('trades')) if isinstance(b, dict) else None
    if not trades:
        return None
    net, fees, wins = _f(b.get('pnl')), _f(b.get('fees')), _number(b.get('wins'))
    return {'trades': int(trades), 'net_usd': round(net, 2) if net is not None else None,
            'fees_usd': round(fees, 2) if fees is not None else None, 'wins': int(wins) if wins is not None else None}


def scanner_alpha(name: str, card: dict, curve: list | None, statuses: dict, row: dict | None, items: list,
                  fills: dict | None = None) -> dict:
    """A scanner's row. ``forward`` stays its scorecard (``n`` settled contracts, ``pnl`` their summed P&L per contract,
    ``t`` event-clustered, ``mean`` per contract, ``series``) and adds ``events`` (settled events: the gate's unit, a
    ``t`` needs about 10) and ``signals`` (``{n, events, mean, t}``, the same scorecard figures); ``fills`` is its Kalshi
    demo fills (``scanner_fills``, null without any) and ``basis`` says which is the headline: ``'fills'`` when it has
    demo fills, else ``'scorecard'``. The promising gate still reads the scorecard (whether its 'net > 0' should read
    the demo fills is the user's call)."""
    state = scanner_state(name, statuses)
    primary, refs = SCANNER_VENUES.get(name, ('kalshi', ()))
    venues = [{'id': primary, 'role': 'execute' if state in ('DEMO', 'AI') and primary == 'kalshi' else 'reference'}]
    venues += [{'id': v, 'role': 'reference'} for v in refs]
    events, total, t = card.get('events') or 0, _f(card.get('total_pnl')), _f(card.get('t_stat'))
    mean = _f(card.get('mean_pnl'))  # the scorecard's own mean per settled signal, in ``unit``; never derived here
    series = [p for p in curve or [] if isinstance(p, list) and len(p) == 2]
    pending = card.get('pending') or 0
    n, served_events = card.get('resolved') or 0, _number(card.get('events'))
    served_events = int(served_events) if served_events is not None else None
    t2, mean = (round(t, 2) if t is not None else None), (round(mean, 6) if mean is not None else None)
    return {'id': name, 'name': NAMES.get(name, name), 'family': STRATEGY_FAMILY.get(name), 'edge': EDGE.get(name),
            'hypothesis': (row or {}).get('hypothesis') or HYPOTHESIS.get(name), 'venues': venues,
            'structure': structure(venues, SCANNER_STRUCTURE.get(name)), 'state': state, 'allocation': None, **money(items, name),
            'risk': dict(NO_RISK),
            'forward': {'n': n, 'pnl': round(total, 4) if total is not None else None,
                        't': t2, 'since': series[0][0] if series else None, 'unit': card.get('unit'),
                        'series': series, 'mean': mean, 'events': served_events,
                        'signals': {'n': n, 'events': served_events, 'mean': mean, 't': t2},
                        'fills': fills, 'basis': 'fills' if fills else 'scorecard'},
            'backtest': {**backtest(row), 'expected': None},  # a study's holdout is per contract, not a return path
            'gate': [{'label': 'settled events', 'value': events, 'need': PROMISING_EVENTS, 'ok': events >= PROMISING_EVENTS},
                     {'label': 'net > 0', 'value': round(total, 4) if total is not None else None, 'need': 0, 'ok': bool(total and total > 0)},
                     {'label': 't ≥ 2', 'value': t2, 'need': PROMISING_T, 'ok': t is not None and t >= PROMISING_T}],
            'next': {'at': None, 'text': f"{pending} signal{'s' if pending != 1 else ''} awaiting settlement"},
            'experiment': (row or {}).get('experiment'), 'leanings': None}


def hedge_alpha(hedge: dict | None, hedge_value: dict | None, items: list) -> dict | None:
    """The Kalshi-bet hedge overlay. When the hedge view is unknown (``hedge.state``: the latest hedge run or Kalshi read
    failed) nothing is counted from the last good run's value: the alpha carries ``hedge_state: 'unknown'`` and
    ``failed_at``, and ``next.text`` says the state is unknown."""
    hedge = hedge if isinstance(hedge, dict) else {}
    unknown = hedge.get('state') == 'unknown'
    hv = {} if unknown and hedge.get('failed_source') == 'hedge' else hedge_value if isinstance(hedge_value, dict) else {}
    venue = book.VENUE_OF_LABEL.get(hv.get('venue') or (hedge.get('venue') if unknown else None))
    if not venue and not any(i.get('alpha') == HEDGE for i in items):
        return None
    bets = [c for c in hedge.get('coins') or [] if isinstance(c, dict) and c.get('bets')]
    working = [t for t in hv.get('trades') or [] if isinstance(t, dict) and _f(t.get('exposure_coins'))]
    venues = [{'id': 'kalshi', 'role': 'reference'}] + ([{'id': venue, 'role': 'execute'}] if venue else [])
    if unknown:
        why = 'the hedge job failed' if hedge.get('failed_source') == 'hedge' else 'the Kalshi read failed'
        nxt = {'at': None, 'text': f'hedge state unknown: {why}'}
    else:
        nxt = {'at': None, 'text': f"{len(bets)} coin{'s' if len(bets) != 1 else ''} with Kalshi bets; "
                                   f"{len(working)} hedge order{'s' if len(working) != 1 else ''} this minute"}
    return {'id': HEDGE, 'name': NAMES[HEDGE], 'family': 'overlay', 'edge': EDGE[HEDGE], 'hypothesis': HYPOTHESIS[HEDGE],
            'venues': venues, 'structure': structure(venues, 'hedge'), 'state': 'OVERLAY', 'allocation': None, **money(items, HEDGE), 'risk': dict(NO_RISK),
            'forward': {'n': 0, 'pnl': None, 't': None, 'since': None, 'unit': 'USD', 'series': []}, 'backtest': dict(EMPTY_BACKTEST),
            'gate': [], 'next': nxt, 'experiment': None, 'leanings': None,
            **({'hedge_state': 'unknown', 'failed_at': hedge.get('failed_at')} if unknown else {})}


RESEARCH_VERDICTS = ('PASS', 'INCUBATE')  # a leaderboard row with one of these and no live row is a research row


def research_why(row: dict, meta: dict | None = None) -> str:
    """Why a leaderboard row that passes the gate is not traded: its experiment's toml (``live``) or the row itself."""
    meta = experiment_meta(row['experiment']) if meta is None else meta
    return ('validation-only experiment (live = false)' if meta.get('live') is False or row.get('live') is False
            else 'holdout stale since selection changed' if row.get('stale') else 'passes the gate; not in the trader')


def research_alpha(row: dict) -> dict:
    name = row['experiment']
    meta = experiment_meta(name)
    why = research_why(row, meta)
    venues = [{'id': v, 'role': 'execute'} for v in meta.get('venues') or []]
    return {'id': name, 'name': NAMES.get(name, name), 'family': STRATEGY_FAMILY.get(row.get('strategy')),
            'edge': _universe_text(row.get('universe')), 'hypothesis': row.get('hypothesis'),
            'venues': venues, 'structure': structure(venues), 'state': 'RESEARCH',
            'allocation': None, 'exposure_usd': 0.0, 'gross_usd': 0.0, 'positions_n': 0, 'today_pl': None, 'open_pl': None,
            'demo_usd': 0.0, 'demo_open_pl': None, 'risk': dict(NO_RISK),
            'forward': {'n': 0, 'pnl': None, 't': None, 'since': None, 'unit': None, 'series': []}, 'backtest': backtest(row),
            'gate': [], 'next': {'at': None, 'text': f"not traded: {why}"}, 'experiment': name, 'leanings': None}


def vs_tbills(rec: dict | None) -> dict | None:
    """``alphas[].vs_tbills``: the sleeve's fill return against what T-bills paid over the same days, accrued once by
    ``lab.research.drift.accrual`` (the drift job's record): ``fill_return``, ``cash_return``, ``excess`` (fractions),
    ``days``, ``as_of`` (the fill record's latest valuation), ``source`` and ``basis``. Null without a drift record;
    ``reason`` says why the numbers are null when the record has no accrual."""
    if not isinstance(rec, dict):
        return None
    from lab.research import drift
    ok = rec.get('cash_return') is not None and rec.get('excess') is not None
    return {'fill_return': rec.get('fill_return'), 'cash_return': rec['cash_return'] if ok else None,
            'excess': rec['excess'] if ok else None, 'days': rec.get('days') if ok else None,
            'as_of': rec.get('pnl_at'), 'source': drift.TBILL_SOURCE, 'basis': drift.TBILL_BASIS,
            'reason': None if ok else rec.get('reason') or 'no T-bill accrual in the drift record'}


def vs_benchmark(summary: dict | None) -> dict | None:
    """``alphas[].vs_benchmark``: the sleeve's fill return beside its own pre-registered benchmark over the same sessions,
    projected from the forward benchmark job's fill leg (``lab.accounting.forward_benchmark.compare``: the first and
    last valuation dates that have both a fill NAV and a benchmark close, never interpolated). ``benchmark`` is the
    experiment toml's declared ``benchmark`` (``forward_benchmark.declaration``), never a per-sleeve constant here.
    ``fill_return`` and ``benchmark_return`` (fractions) are null together, with ``reason``, when the job failed, is
    stale, the declaration names no series the job reads (the buy-and-hold universe ``EW``, a sentence) or fewer than
    two sessions match; ``note`` carries the job's caveats on a served pair. No difference is served: the job keeps
    the pair as context until its marks are verified (``basis_check``). Null without a job summary."""
    if not isinstance(summary, dict):
        return None
    leg = summary.get('fill') if isinstance(summary.get('fill'), dict) else {}
    meta = summary.get('meta') if isinstance(summary.get('meta'), dict) else {}
    declared = summary.get('declared') if isinstance(summary.get('declared'), dict) else {}
    reference = summary.get('reference') if isinstance(summary.get('reference'), dict) else {}
    ok = _f(leg.get('sleeve_return')) is not None and _f(leg.get('reference_return')) is not None
    return {'benchmark': declared.get('symbol'), 'declared_in': declared.get('file'),
            'fill_return': leg['sleeve_return'] if ok else None, 'benchmark_return': leg['reference_return'] if ok else None,
            'start': leg.get('start') if ok else None, 'end': leg.get('end') if ok else None,
            'sessions': leg.get('matched') if ok else None, 'state': leg.get('state'),
            'as_of': meta.get('as_of'), 'source': ' · '.join(filter(None, (reference.get('provider'), reference.get('feed')))) or None,
            'basis': reference.get('basis'), 'label': summary.get('label'),
            'note': leg.get('reason') if ok else None,
            'reason': None if ok else (declared.get('error') or leg.get('reason') or meta.get('reason') or 'no benchmark pair')}


def build(full: dict, items: list, hedge: dict | None, *, specs: dict | None = None, rows: list | None = None,
          latched=(), now: datetime | None = None, stops: dict | None = None, fills: list | None = None,
          journal: dict | None = None, forward_benchmarks: dict | None = None, drifts: dict | None = None,
          listing: dict | None = None) -> list[dict]:
    """``alphas[]`` from a full desk payload (before it is slimmed), the positions split by owner (``book.holdings``) and
    the hedge view. ``specs``: ``sleeve_specs()``; ``rows``: the leaderboard's experiments; ``latched``: latched scanner
    stops (``scanners.latched_stops``); ``stops``: the trader's exit-rule state per sleeve and coin (``live.stop_levels``,
    the account job's ``stops``), which marks a coin still blocked from an earlier stop in ``leanings``; None when it
    was not served, which leaves ``stopped`` unknown (null) on a sleeve with an exit rule. ``fills``: the strategy
    account's fills since the sleeves' earliest NAV point with their splits (``ledger_fills``), and ``journal``: the
    account job's journal sleeves (``JOBS['account'].value.sleeves``, with their ``marks``, ``weights``, ``notional`` and
    the minute stops' ``realized_pnl``); together they give ``risk.live`` its realized part (``live_risk``) and the
    leanings their executed stops. Without them (None: not read) ``risk.live`` is null wherever the realized part cannot
    be told, never a partial estimate. ``drifts``: ``lab.research.drift.served()`` (``alphas[].drift``: the daily check of the
    sleeve's fill record against its backtest above T-bills; None without one). ``listing``: ``lab.desk.sleeves.cached()``,
    which gives each row its ``sleeve_state`` (``unavailable`` without it)."""
    from lab.trading import live
    from lab.scanners import engine as scanners
    from lab.desk import sleeves as sleeve_list
    now = now or datetime.now(timezone.utc)
    specs = sleeve_specs() if specs is None else specs
    rows = leaderboard_rows() if rows is None else rows
    by_name = {r.get('experiment'): r for r in rows}
    acc = full.get('accounts') or {}
    sleeves = acc.get('sleeves') or {}
    history = full.get('sleeve_history') or {}
    valuations = full.get('sleeve_valuations') or {}
    plan = full.get('plan')
    hedge_value = full.get('hedge_job')
    killed = {n: h['killed'] for n, h in history.items() if isinstance(h, dict) and isinstance(h.get('killed'), dict)}
    served = isinstance(stops, dict)  # None: the account job served no stop state (not yet run, or its read failed)
    names = [n for n in dict.fromkeys(list(specs) + list(sleeves) + list(killed)) if n != AI_SLEEVE and not (n == RATINGS_SLEEVE and n not in specs)]
    broker = broker_holdings(acc)  # what the Alpaca account holds: leanings' held_* (None: not a current read)
    out = [sleeve_alpha(n, spec=specs.get(n), killed=killed.get(n), sleeve=sleeves.get(n), history=history.get(n), row=by_name.get(n),
                        items=items, plan=plan, hedge_value=hedge_value, now=now, valuation=valuations.get(n),
                        valuation_error=full.get('sleeve_valuations_error'), hedge=hedge, stops=(stops.get(n) or {}) if served else None,
                        account=acc.get('alpaca_strategy'), broker=broker, fills=fills,
                        journal=(journal or {}).get(n) if isinstance(journal, dict) else None,
                        forward_benchmark=(forward_benchmarks or {}).get(n, (forward_benchmarks or {}).get('_default')),
                        drift=(drifts or {}).get(n)) for n in names]
    plan_v = (plan or {}).get('value') if isinstance((plan or {}).get('value'), dict) else {}
    plan_ai = plan_v.get('ai_ideas')
    if AI_SLEEVE in sleeves or isinstance(acc.get('ai_ideas'), dict):
        account = acc.get('alpaca_strategy') if isinstance(acc.get('alpaca_strategy'), dict) else {}
        out.append(ai_alpha(acc.get('ai_ideas'), plan_ai, items, live.ai_limits(), plan_at=plan_v.get('computed_at') or plan_v.get('at'),
                            read_failed=account.get('status') == 'failed'))
    ratings = full.get('ai_ratings')
    if RATINGS_SLEEVE not in names and (RATINGS_SLEEVE in sleeves or isinstance(ratings, dict)):
        out.append(ratings_alpha(ratings, valuations.get(RATINGS_SLEEVE), items, plan=plan, killed=killed.get(RATINGS_SLEEVE),
                                 valuation_error=full.get('sleeve_valuations_error'), now=now))
    cards = full.get('scorecards') or {}
    statuses = scanners.gates(cards, latched)
    curves = full.get('scorecard_curves') or {}
    by_strategy = {}
    for r in rows:
        by_strategy.setdefault(r.get('strategy'), r)
    for name in SCANNERS:
        if isinstance(cards.get(name), dict):
            out.append(scanner_alpha(name, cards[name], curves.get(name), statuses, by_strategy.get(name), items,
                                     scanner_fills(full.get('ledger'), name)))
    overlay = hedge_alpha(hedge, hedge_value, items)
    if overlay:
        out.append(overlay)
    taken = {a['id'] for a in out} | {a['experiment'] for a in out if a.get('experiment')}
    out += [research_alpha(r) for r in rows if r.get('verdict') in RESEARCH_VERDICTS and r.get('experiment') not in taken]
    for a in out:  # one contract for every row: only a capped Alpaca sleeve has a user cap, only an Alpaca sleeve a fill NAV
        a.setdefault('cap', None)
        # where the trader stands on it (trading, paused, killed, retired, ...), from the one sleeve list (#3011);
        # ``state`` stays the verdict
        a['sleeve_state'] = sleeve_list.state_of(str(a['id']), listing)['state'] if listing else 'unavailable'
        a.setdefault('paused', None)  # only an Alpaca sleeve the owner paused (live.SLEEVE_PAUSES)
        a.setdefault('forward_fill', None)
        a.setdefault('forward_benchmark', None)
        a.setdefault('drift', None)
        a['short'] = SHORT.get(a['id'], a.get('name'))
        a['vs_tbills'] = vs_tbills(a['drift'])
        a['vs_benchmark'] = vs_benchmark(a['forward_benchmark'])
        a.setdefault('divergence', None)
        a['forward'].setdefault('basis', FORWARD_BASIS.get(a.get('state')))
        a['forward'].setdefault('meta', None)  # #160 meta: served for an Alpaca sleeve's model NAV (fact_meta), null elsewhere
    return out
