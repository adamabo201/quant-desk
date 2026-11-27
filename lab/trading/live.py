"""Automated paper trading of strategies that PASSed their holdout.

Runs on a *separate* Alpaca paper account (``ALPACA_STRATEGY_KEY`` /
``ALPACA_STRATEGY_SECRET``) so it never collides with manual/Agent Mode trades.
Dry-run unless ``LAB_LIVE_EXECUTE=1``; only the paper endpoint is ever used.

Each trading day has two sessions, matching how the backtests execute:

* ``open``  (30 to 3 minutes before the open): strategies with ``next_open``
  execution, signals from yesterday's close, market day orders at 10:00-10:10 ET.
* ``close`` (25 to 12 minutes before the close, so before the 15:50 MOC cutoff
  on normal days): strategies with ``close`` execution, signals from today's bar
  so far (Alpaca snapshot), market-on-close (``cls``) orders.

Session times come from Alpaca's trading calendar, so holidays and early closes
are handled.

* ``crypto`` (from 00:10 UTC, every day): crypto strategies, signals from the
  completed UTC daily bar, dollar-notional market orders (fees are taken in kind).
  Normally it runs at 00:10; a session missed by a deploy or outage runs as soon as the
  bot notices (same completed-bar signal, later fill), and one blocked by stale data
  retries every 15 minutes instead of being skipped for the day. A buy goes out only when the
  coin's Alpaca last trade is at most ``STALE_QUOTE`` old and within ``PRICE_MISMATCH_BP`` of a
  fresh Coinbase mid (``crypto_buy_holds``); otherwise it is held and reported (``held_buys``,
  and a ``crypto_buy_guard`` constraint in the decision trace). Sells are never held.

INCUBATE strategies get a fixed small allocation (``registry.INCUBATION``); PASS
strategies ("sleeves") share the rest in proportion to their stressed holdout Sharpe, each at most
``MAX_SLEEVE_SHARE`` of that budget. A user decision can then cap one sleeve's share of equity
(``ALLOCATION_CAPS``, with its reason and date); the freed weight goes to the named sleeves within
the same 70% limit, and what does not fit stays in cash (``plan['allocation']``). A retired sleeve (``RETIRED``) is
left out whatever its verdict. Each sleeve's
desired share counts are stored in the journal; the account order for a symbol
is (sum over sleeves) - (current position), so overlapping symbols net out.
A session runs at most once per day (journal + deterministic client order ids).

Shorts (equity sleeves only; spot crypto is long-only): a negative sleeve weight becomes a
negative share count, rounded toward zero, and sleeves net with their signs. Orders follow
Alpaca semantics: selling below zero opens a short, buying back covers it. Before a short is
opened or enlarged, ``/v2/assets/{symbol}`` must report ``shortable`` and ``easy_to_borrow``
(one lookup per symbol per session); otherwise the sleeves' short in that symbol is dropped
for the session and the reason is reported. Alpaca rejects an order that would flip a
position from long to short (or back) in one go, so a flip first goes flat and the new side
opens at the next session (the same day's close auction for an open-session flip).
Perpetual-futures experiments (``instrument = "perp"``) are never traded here.

Exits: a sleeve with a validated exit rule (``exits.rule_for``; experiments ``*-atr-stop``) keeps,
per held coin, its entry price, entry ATR and running high in ``state.json['exits']``. The
basket's trailing stop is checked on each completed daily close at the crypto session; the
BTC/ETH sleeve's fixed stop is checked against the last trade every minute, 24/7, and sells
the sleeve's share at once. A stopped coin stays in cash until the strategy's own target for
it resets to zero and turns positive again. No sleeve uses a take-profit (they all hurt).

Each sleeve keeps a forward *model* NAV (its target holdings marked session to session, before fees) and, beside it,
a fill-attributed net NAV (``lab.accounting.fill_nav``: the broker's fills of the bot's orders attributed to the sleeves that sent
them, marked on the same closes, net of fees; ``unavailable`` on a day it cannot be reconciled), with one durable
valuation record per sleeve and session in ``valuations.jsonl``. Every order sent also leaves one record in
``fill_splits.jsonl`` (``fill_nav.record_split``, #321/#372). The record holds the order's sleeve split, the exact
inputs the split read in the order it read them, and the positions snapshot the planner consumed (``_read_positions``:
the same single read, with its times and hash). With these the split replays bit for bit after its pending entry has
settled. The capture is guarded and runs after the order: it never changes or blocks one. In the crypto session the
fill NAV's price lookup, size, planner capture and split also run in guards once the order is built
(``_crypto_fill_inputs``, #138): if one raises, the same order is sent and the failure is logged and recorded.
The kill rules read the model NAV (unchanged until a risk-reviewed migration). An
INCUBATE sleeve that falls more than ``registry.INCUBATION['kill_drawdown']`` from its peak (or a sleeve
held to a user kill: a cap's ``kill`` or ``SLEEVE_KILLS``, see ``kill_rule``) is killed: its targets go to zero and it stays out until someone removes it from
``state.json['killed']``.

Every executed decision (sessions, reconcile orders, fired stops) is also recorded, after its orders are sent, in the
decision trace (``lab.trading.decision_trace``, ``decision_trace.jsonl``): inputs, constraints and order ids. The hooks only read
and are guarded; a trace failure never changes or blocks an order or ``state.json``. An executed reconcile that sent an
order also leaves its report in ``state.json['reconcile_runs']`` (``reconcile_history``, display only), never in
``runs`` or ``last``.

Post-restore entry fence (#373): ``lab.core.backup.restore`` writes ``restore-fence.json`` next to ``state.json``. While it
exists (``restore_fence``; an unreadable or unrecognised marker counts as present), every run still cancels, fires stops,
kills and flattens, and sends each order that brings a position closer to zero, but withholds every order that opens or
adds to one (``report['restore_fence']['withheld']``) and books no new AI idea. A sleeve's exit (a kill, a stop, a
retirement, a cut) that the plan netted into another sleeve's open or add of the same symbol still goes out, as an
order of its own, sized as develop sizes an exit: from the broker's position and the journal's sleeve holdings, never
from the fill book (``_fence_exit``; ``restore_fence_holds`` keeps a withheld increase from counting as held). It goes
out when the net order would add, and also when the net order is in line or a smaller reduction: then the larger
reduction goes out, so another sleeve's add never takes over an exit's shares (``_fence_replace``, #446). Targets,
sizing and exits are planned as without it. It clears only through ``reconcile_restore`` (the broker's positions and
open orders match the restored journal, and every bot order since the backup is one the journal records sending) or
the owner's ``clear_restore_fence``, each logged to ``restore-fence.jsonl`` (``python3 -m lab fence``, docs/operations/ops.md).
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import logging
import math
import os
import random
import http.client
import re
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from lab.trading import decision_trace, exits, pretrade, safety
from lab.research import registry
from lab.analyst import vetoes
from lab.accounting import fill_nav
from lab.data import loaders as data
from lab.core.backup import FENCE, FENCE_SCHEMA
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.trading.live_errors import (  # the split plan (#2491): bound back
    RECONCILE_HISTORY, broker_error, _submitted, _raised, submission_errors, run_summary, last_submit_error,
    reconcile_history, reconcile_flagged,
)
from lab.trading.live_ai import (  # the split plan (#2491): bound back
    _ai_class, ai_idea_pnl, BENCH_FILL_MINUTE, BENCH_CLOSE_CROSS, BENCH_OPEN_CROSS, BENCH_FALLBACK, BENCH_ORDER,
    REGULAR_HOURS, FALLBACK_REVIEW_AFTER, FALLBACK_REVIEW_SHARE, auction_minutes, bench_at, _still_held, _ai_wait,
    allocate_fills, _bot_orders, _ai_close, refresh_ai_sleeve, ai_stop_exits, ai_exit_call, IGNORED_EXITS_KEPT,
    ignored_exit_reviews, _count_ignored_exits, alpha_basis, _mean_t, _alpha_stats, _veto_rate, ai_limits,
    ai_book_view, _ai_short_refused,
)
from lab.trading.live_fills import (  # the split plan (#2491): bound back
    _fill_split, _crypto_fill_inputs, _fill_failed, _decision_capture, _exit_capture, _annotate, _capture_now,
    _read_positions, _snapshot_meta, _planner_capture, _mark_of, _fill_sync, _fill_skip, _short_costs,
    _marks_basis, _fill_value,
)
from lab.trading.live_fence import (  # the split plan (#2491): bound back
    _fence_text, _fence_view, restore_fence, _reduces, _fence_block, _withhold, _fence_name, _fence_in_line,
    _fence_adds, _fence_id, _fence_record, _fence_holdings, _fence_prune, _fence_prior, _fence_replace,
    _fence_planned, _fence_exit_split, _fence_split, _order_text, _fence_log, _restored_journal, _when_utc,
    _compare_holdings, _compare_open_orders, _journal_order_ids, _order_row, _compare_order_history,
    _RestoreBrokers, reconcile_restore, clear_restore_fence,
)
from lab.trading.live_view import (  # the split plan (#2491): bound back
    preview, plan_sleeves, plan_limits, WHY_MAX, CADENCE, _pending_text, _signal_text, _sleeve_why, _weight_text,
    _reweight_text,
    annotate_orders, _held_before, _cadence, _explain_fields, _served_price, explain, _band_state, position_owners,
    position_row, options_view, flag_stale_quotes, review_position, order_row, last_good_at, baseline_wait,
    status as status,  # the alias marks a re-export: two staying functions have a local named status (ruff F811)
)
from lab.trading.live_sleeves import (  # the split plan (#2491): bound back
    RATINGS_MAX_NAME_SHARE, treasury_on, _free_cash, treasury_shares, refresh_treasury, _tokenized_gap_held,
    _book_held, _entry_session, _book_fills, _book_summary, _guarded_tokenized_gap_book, _guarded_book,
    value_tokenized_gap_book, value_sleeve_book, _stop_level, tokenized_gap_holdings, sleeve_holdings,
    check_tokenized_gap_stops, check_sleeve_stops, refresh_tokenized_gap_sleeve, ratings_trade_on, _stored_ratings,
    _ratings_universe, ratings_weights, refresh_ratings_sleeve, check_ratings_stops, ratings_committed, ratings_exits,
    ratings_selection, _rating_age_days,
)
from lab.trading.live_stops import (  # the split plan (#2491): bound back
    _stop_eval, stop_eval, stop_levels, STOP_ID_MAX, stop_client_id, check_intraday_stops, _stop_failed,
    _follow_stop_limits,
)
from lab.trading.live_crypto import (  # the split plan (#2491): bound back
    _crypto_symbol, _balance, sell_qty, crypto_api, alpaca_crypto_held, VENUE_CHECK_CLOSED, venue_crypto_check,
    venue_crypto_held, crypto_api_detail, FLAT_DUST_USD, PROBE_GUARD, _venue_not_flat, _settle_crypto_pending,
    _venue_baseline, _seed_sale_skip, _session_open_orders, _plan_crypto,
)

log = logging.getLogger(__name__)
NY = ZoneInfo('America/New_York')
PAPER = 'https://paper-api.alpaca.markets'
DATA_API = 'https://data.alpaca.markets'
STATE_DIR = Path(os.environ.get('LAB_LIVE_DIR', data.ROOT / 'data' / 'live'))
# ADR 0010: the venue the crypto session trades on. ``alpaca`` (default) is the strategy account as before; ``bybit`` runs
# the same session through an Alpaca-shaped broker over Bybit demo spot (lab.venues.broker_shape), whose orders also need
# BYBIT_SPOT_TRADE=1. Equities, the calendar and the account's other reads stay on Alpaca whatever this says.
CRYPTO_VENUE = os.environ.get('CRYPTO_VENUE', 'alpaca').strip().lower() or 'alpaca'
# session -> (anchor, minutes before anchor window opens, ... closes, execution, time_in_force)
# The open session trades right AFTER the bell with ordinary market orders: Alpaca paper let 3 of
# 4 opening-auction (OPG) orders expire unfilled on 2026-09-25, so auction orders are not reliable here.
# The ETF open session trades at 10:00-10:10 ET: the execution-timing study (lab/results/execution_timing.md)
# found 10:00 as cheap as the official open (within noise) with the narrowest spreads of the morning, and
# pre-market or the evening before 16-30 bp worse for etf-sma-trend.
SESSIONS = {'open': ('open', -30, -40, 'next_open', 'day'),
            'close': ('close', 25, 12, 'close', 'cls')}
RECONCILE_EVERY = timedelta(minutes=5)
RECONCILE_ATTEMPTS = 2  # per symbol per day
MIN_TRADE_FRACTION = 0.005  # ignore rebalances smaller than 0.5% of sleeve capital
# Treasury sweep (owner decision 2026-10-24, revised 2026-11-07): cash no sleeve needs was held in BIL.
# Owner decision (2026-11-07): leave BIL and treasuries to free cash for active edges (tokenized gap,
# prediction markets, agentic ideas); only keep a 5% defensive buffer (TREASURY_BUFFER). With TREASURY_SWEEP off
# (default), target is zero, so it winds BIL down a step per open session until flat.
TREASURY = 'treasury'
TREASURY_SYMBOL = 'BIL'
TREASURY_BUFFER = 0.05
TREASURY_STEP = 0.9  # of the per-order ceiling: the most the account's netted BIL order moves per session

# Tokenized stock overnight gap execution (owner decision 2026-11-07):
# 24/7 tokenized equities (Bybit/OKX) overnight delta relative to regular NYSE close
# trades on Alpaca paper in the open session (open +30..+40 min, ``SESSIONS``; the decision's 09:30 is #2353).
# Bounded by TOKENIZED_GAP_ALLOCATION and order ceiling.
TOKENIZED_GAP_SLEEVE = 'tokenized-gap'
TOKENIZED_GAP_ALLOCATION = 0.15  # maximum 15% of equity across overnight tokenized basket
TOKENIZED_GAP_MAX_SYMBOL_ALLOCATION = 0.05  # maximum 5% of equity per individual name
TOKENIZED_GAP_UNAVAILABLE_HOLD = 3  # open sessions in a row with the book unavailable: held flat, not latched (Q1, #2647)
# Risk officer, Q2 on PR #2657 (#2405): each position's stop, this fraction adverse from the sleeve's own average entry
# fill, checked every reconcile pass on the latest trade (``check_tokenized_gap_stops``).
TOKENIZED_GAP_STOP = 0.03
TOKENIZED_GAP_PROTECTION = (f'stop {TOKENIZED_GAP_STOP:.0%} adverse from the entry fill, checked each reconcile pass '
                            'on the last trade; the exit is a market order')
# The sleeve has no registry experiment; its fill book is valued under this name (``value_sleeve_book``, #2405). An
# owned book also names its journal key (``state``), its per-name stop and its unavailable-valuation hold.
TOKENIZED_GAP_BOOK: Any = SimpleNamespace(name=TOKENIZED_GAP_SLEEVE, strategy='tokenized-overnight-gap', universe=[], fixed={},
                                     tier='owner_decision', allocation=TOKENIZED_GAP_ALLOCATION, state='tokenized_gap',
                                     stop=TOKENIZED_GAP_STOP, hold=TOKENIZED_GAP_UNAVAILABLE_HOLD)

# Quant Desk ratings sleeve (ADR 0038, owner's go 2026-11-13 and 2026-11-14, #2478): the desk's own Overweights, long
# only, on the strategy account, with ``AI_RATINGS_TRADE=1``. Targets come from the ratings stored in the desk database
# (``lab.ratings.store``), never from a model call here. Unproven and labelled: a forward record, never gate evidence.
RATINGS_SLEEVE = 'ai-ratings'
RATINGS_ENV = 'AI_RATINGS_TRADE'
RATINGS_ALLOCATION = 0.10    # of account equity, funded from cash above TREASURY_BUFFER
RATINGS_TOP_N = 20           # the Overweights held, by conviction
RATINGS_VOL_DAYS = 60
RATINGS_DRIFT_BAND = 0.25    # at the weekly rebalance a held name within +-25% of its new target keeps its shares
RATINGS_STOP = 0.20          # per name, adverse from the sleeve's own average entry fill, checked each reconcile pass
RATINGS_MAX_AGE_DAYS = 14    # a rating older than this opens or adds nothing; a held name on it is held
RATINGS_STALE_EXIT_DAYS = 30  # a held name whose newest rating is older than this is sold (#2764)
RATINGS_BOOK: Any = SimpleNamespace(name=RATINGS_SLEEVE, strategy='ai-ratings', universe=[], fixed={}, tier='ai',
                               allocation=RATINGS_ALLOCATION, state='ai_ratings', stop=RATINGS_STOP,
                               hold=TOKENIZED_GAP_UNAVAILABLE_HOLD)
CRYPTO_START = dtime(0, 10)  # UTC, after the daily bar closes
CRYPTO_RETRY = timedelta(minutes=15)
MIN_CRYPTO_ORDER = 10.0  # USD
STALE_ORDER = timedelta(minutes=15)  # continuous-session orders still unfilled after this are cancelled
# Crypto buy guard (#261): a buy goes out only on a fresh Alpaca price that agrees with the Coinbase mid; sells never wait.
# STALE_QUOTE: in 14 days of Alpaca 1-minute bars (2026-09-13..26) every traded coin (the 32 of crypto-trend-basket and
# crypto-trend) printed a trade at a median of 1 minute, at most 7 minutes apart at the 99th percentile of the thinnest
# coin, and never more than 28 minutes apart. 30 minutes is above every observed gap and 12x tighter than the 6 h of #233.
STALE_QUOTE = timedelta(minutes=30)  # a coin with no Alpaca trade for this long has a stale mark: no crypto buys on it
# PRICE_MISMATCH_BP: Alpaca vs Coinbase 1-minute closes over 48 h (2026-09-25..26), per coin: 99th percentile at most
# 61 bp (LDO; BTC 1.5, ETH 5.3, SOL 7.2), 99.9th at most 102 bp except BAT (264 bp, a thin book the guard should stop).
# Isolated prints of 340-660 bp (BAT, DOT, ONDO) are what it holds. 150 bp is 6x the stressed 25 bp/side crypto cost.
PRICE_MISMATCH_BP = 150.0
REFERENCE_MAX_AGE = timedelta(seconds=120)  # a Coinbase mid older than this is stale (lab.marketdata.cross.STALE_S)
FUTURE_SKEW = timedelta(seconds=60)  # a stamp later than now by more than this is unreadable, not fresh (#328 risk note)
# Stale-mark crypto sells (#856): a sell on a coin whose Alpaca mark is older than STALE_QUOTE (a signal exit, a rebalance
# trim or a minute stop) goes out as a marketable limit, limit_price = fresh Coinbase mid x (1 - SELL_BAND_BP / 1e4), gtc.
# The limit sits below the live mid, so a normal book fills it at once; it only refuses a print more than the band through
# the mid. SELL_BAND_BP = PRICE_MISMATCH_BP, on the same measured evidence (Alpaca vs Coinbase 1-minute closes over 48 h:
# 99.9th percentile at most 102 bp except BAT 264 bp; isolated prints of 340-660 bp): every normal print is inside the
# band with 48 bp to spare, the sell refuses exactly the prints the buy guard refuses, and 150 bp is 6x the stressed
# 25 bp/side crypto cost. Without a fresh Coinbase mid (REFERENCE_MAX_AGE) the sell goes as market, as before: a sell never
# waits on a reference the desk lacks. A stop limit still unfilled after STALE_ORDER is cancelled and re-sent as market
# (``_follow_stop_limits``), so a stop exit waits at most one STALE_ORDER window. Fresh-mark sells are unchanged.
SELL_BAND_BP = PRICE_MISMATCH_BP
STOP_UNFILLED = ('canceled', 'expired', 'rejected', 'done_for_day', 'stopped', 'suspended', 'not_found')  # Alpaca statuses

# Per-order notional ceiling (product review 2026-10-23 rank 1; docs/strategy/live-roadmap.md section 5 "a hard notional ceiling in
# code"): the last check before any order leaves ``_send``, the one place every order of this module passes (sessions,
# the reconciler, the minute stops, the AI sleeve). An order whose estimated notional is over ``MAX_ORDER_NOTIONAL_USD``
# (default ORDER_CEILING_DEFAULT) is withheld, never trimmed: its row says so, an ``error`` activity row names it and the
# session goes on with the other symbols. The estimate is the order's own ``notional``, else ``qty`` x the price the call
# site passed (crypto) or the equity planner's decision price (``_annotate``); without a price the order goes out as before
# with ``ceiling: {checked: False}`` on its row, never silently. The default is above the largest order the book builds
# (one third of the biggest sleeve, about $18.5k on $99k) and below a 2x sizing error. ``0`` or ``off`` turns it off,
# recorded as such; a value that is not a number falls back to the default. Sizing, stops, kills and caps are untouched.
ORDER_CEILING_VAR = 'MAX_ORDER_NOTIONAL_USD'
ORDER_CEILING_DEFAULT = 25_000.0


def transient_error(e: BaseException) -> bool:
    """True for an Alpaca request that failed in transit or on Alpaca's side and is worth retrying next cycle: a
    timeout, a dropped or refused connection, a 5xx or a 429. A 4xx (a bad request, a rejected order) and a bug are not."""
    if 'tests.netguard' in str(e):
        return False
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500 or e.code == 429
    return isinstance(e, (TimeoutError, ConnectionError, urllib.error.URLError, http.client.HTTPException))


class Alpaca:
    def __init__(self, key: str | None = None, secret: str | None = None):
        self.key: str = (key or os.environ.get('ALPACA_STRATEGY_KEY') or '')
        self.secret: str = (secret or os.environ.get('ALPACA_STRATEGY_SECRET') or '')

    @property
    def configured(self) -> bool:
        return self.key.startswith('PK') and bool(self.secret)

    def _call(self, url: str, method: str = 'GET', body: dict | None = None, raw: bool = False):
        if method != 'GET':
            safety.guard(f'alpaca {method} {url.split("?")[0]}')  # STAGING=1: no order or cancel leaves the process
        safety.explore_guard(self.key, f'alpaca {method} {url.split("?")[0]}')  # explore key: refused until partitioned
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={'APCA-API-KEY-ID': self.key, 'APCA-API-SECRET-KEY': self.secret,
                                              'Content-Type': 'application/json'})
        max_attempts = 3 if (method in ('GET', 'DELETE') and url.startswith(PAPER)) else 1
        for attempt in range(max_attempts):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    if raw:
                        return r.status, r.read()
                    return json.load(r) if r.status != 204 else None
            except Exception as e:
                if attempt < max_attempts - 1 and transient_error(e):
                    backoff = 0.05 * (2 ** attempt) + random.uniform(0.01, 0.05)
                    log.warning("transient Alpaca %s %s dropped (attempt %d/%d): %s; retrying in %.2fs",
                                method, url.split('?')[0], attempt + 1, max_attempts, e, backoff)
                    time.sleep(backoff)
                    continue
                raise

    def get(self, path: str):
        return self._call(PAPER + path)

    def get_bytes(self, path: str) -> tuple[int, bytes]:
        """A GET as ``(HTTP status, the exact response bytes)``, the same wire and guards as ``get``: for a receipt
        over the bytes themselves (``lab.accounting.snapshot``), never for a decision."""
        return self._call(PAPER + path, raw=True)

    def snapshots(self, symbols: list[str]) -> dict:
        return self._call(f"{DATA_API}/v2/stocks/snapshots?feed=iex&symbols={','.join(symbols)}")

    def order(self, body: dict):
        return self._call(PAPER + '/v2/orders', 'POST', body)

    def cancel(self, order_id: str):
        return self._call(f'{PAPER}/v2/orders/{order_id}', 'DELETE')


def failure_text(e: BaseException) -> str:
    """A failed request as one short line (the exception's type and message; Alpaca's errors carry no credentials)."""
    return re.sub(r'\s+', ' ', f'{type(e).__name__}: {e}').strip()[:120]


def is_crypto(exp: registry.Experiment) -> bool:
    return all(s in data.CRYPTO for s in exp.universe)


def passing() -> list[registry.Experiment]:
    """Live sleeves with their share of account equity (``exp.allocation``) and tier."""
    out = []
    for name in registry.list_experiments():
        state = registry.load_state(name)
        exp = registry.Experiment.load(name)
        # Perpetual-futures experiments need a perps venue (Kalshi), not this Alpaca trader.
        # A retired sleeve (``RETIRED``) stays out whatever its results file says: only a PR removing its entry
        # brings it back, never a re-run. A PASS or INCUBATE trades only with a holdout result behind it (#3635): one
        # without can only be a hand edit, and ``holdout_refusal`` refuses its look (#3608).
        if (name not in RETIRED and exp.live and exp.instrument == 'spot'
                and state.get('verdict') in ('PASS', 'INCUBATE') and registry.has_holdout_result(state)
                and not state.get('holdout_stale')):
            exp.fixed = {**exp.fixed, **state['selected']}
            exp.grid = {}
            exp.tier = 'incubation' if state['verdict'] == 'INCUBATE' else 'promoted'
            out.append(exp)
    incubating = [e for e in out if e.tier == 'incubation']
    promoted = [e for e in out if e.tier == 'promoted']
    for e in incubating:
        e.allocation = registry.INCUBATION['allocation']
        e.allocation_rule = {'rule': 'incubation', 'rule_allocation': e.allocation}
    budget = 1 - len(incubating) * registry.INCUBATION['allocation']
    for e, w in zip(promoted, promoted_weights([holdout_sharpe(e.name) for e in promoted])):
        e.allocation = budget * w
        e.allocation_rule = {'rule': 'sharpe', 'rule_allocation': e.allocation}
    apply_caps(promoted, budget, incubating=incubating)
    return out


MAX_SLEEVE_SHARE = 0.70  # no promoted sleeve takes more than 70% of the promoted budget

# User decisions that cap one promoted sleeve's share of account equity. They apply after the Sharpe-proportional
# rule; the freed weight goes to the live sleeves named in ``freed_to`` (pro rata to their rule allocation, each
# still at most MAX_SLEEVE_SHARE of the promoted budget) and what does not fit stays in cash. A cap only lowers a
# weight; it never changes a verdict, the gate or the incubation tier.
ALLOCATION_CAPS: dict[str, dict[str, Any]] = {
    # The owner approved 2026-10-23 (PR #1171): ADR 0019 OD1, a PASS whose holdout era was seen.
    'credit-spread-equity-filter': {
        'max': 0.10, 'decided': '2026-10-23', 'by': 'user',
        'reason': 'PASS (PR #1145), but its 2007-2017 holdout was inside the ETF trend dev windows and the 2008 credit '
                  'crisis was known (ADR 0019 OD1): 10% with the -25% incubation kill until its forward record matches',
        'freed_to': ['etf-sma-trend', 'etf-sma-trend-volmanaged'],  # the robust ETF trend sleeves, whichever are live
        'incubating_taker_limit': 0.35,
        'kill': registry.INCUBATION['kill_drawdown'],
    },
}
CASH_REASON = '70% single-sleeve cap binds; freed by the {names} cap'

# Drawdown kills that hold a sleeve without capping it, set by the user or, tightening only, by the risk officer
# (``by``). The kill latches and flattens like an incubation kill and is cleared only by hand (``state.json['killed']``).
SLEEVE_KILLS: dict[str, dict[str, Any]] = {
    'etf-sma-trend': {
        'kill': -0.20, 'decided': '2026-09-26', 'by': 'user',
        'reason': 'automatic kill at a -20% sleeve drawdown, about 2.3x its worst holdout drawdown (-8.5%); '
                  'latched until the user clears it',
    },
    # Risk officer, Q1 on PR #2647 (#2405): checked on the sleeve's fill NAV by value_tokenized_gap_book.
    'tokenized-gap': {
        'kill': -0.20, 'decided': '2026-11-14', 'by': 'risk-officer',
        'reason': 'a dev FAIL (overnight-perp-lead, t -0.72) trading on the owner\'s 2026-11-07 decision: the explore '
                  'tier\'s -20% member kill, so at most 3% of equity at the 15% sleeve cap; latched until the owner clears it',
    },
    # ADR 0038 (#2478): checked on the sleeve's fill NAV by value_sleeve_book at each open session.
    'ai-ratings': {
        'kill': -0.15, 'decided': '2026-11-14', 'by': 'user',
        'reason': 'an unproven AI sleeve (ADR 0038, the AI-ideas kill of ADR 0035): a -15% drawdown of its fill NAV '
                  'from the peak, at most 1.5% of equity at the 10% cap; latched until the owner clears it',
    },
}

# User decisions that pause a sleeve: it plans no target, so its positions are sold at its next session, and it stays
# out until its entry is removed here (a PR). Unlike a kill nothing latches in state.json and no drawdown is checked.
# ``venue`` limits a pause to the sleeve trading there (a crypto sleeve trades on CRYPTO_VENUE, every other on Alpaca);
# without it the pause holds on every venue. ``sleeve_pause`` is the one reader of that rule.
SLEEVE_PAUSES = {
    'crypto-trend': {
        'decided': '2026-10-24', 'by': 'user', 'venue': 'alpaca',
        'reason': 'the crypto sleeves are the measured source of the paper loss (about -$1,560 realized since '
                  '2026-09-25, ~25 bp a side on Alpaca); paused there, resumed on Bybit demo spot (owner 2026-11-14, '
                  'ADR 0025, ADR 0010)',
    },
    'crypto-trend-basket': {
        'decided': '2026-10-24', 'by': 'user', 'venue': 'alpaca',
        'reason': 'paused on Alpaca with crypto-trend, resumed on Bybit demo spot (owner 2026-11-14, ADR 0025)',
    },
    'tokenized-gap': {
        'decided': '2026-11-15', 'by': 'user',
        'reason': 'the owner did not mandate a standalone gap sleeve (ledger 2026-11-15, #2915): the 24/7 price is an '
                  'input to the day\'s decisions (#2916); the rule as traded failed its develop bar (#2767)',
    },
}

# Sleeves retired for good: ``passing()`` leaves them out even if their results file says PASS or INCUBATE, so a
# retired sleeve plans no target and its positions are sold. Only a risk-reviewed PR changes this (owner, 2026-11-23,
# #3011); ``decided`` is the day it left the live allocation.
RETIRED: dict[str, dict[str, Any]] = {
    'etf-tsmom-ls': {
        'decided': '2026-10-25', 'by': 'user',
        'reason': 'ADR 0022 retires it unless it beats the 13-week T-bill; the ADR 0027 rescore (#1469, owner "Apply '
                  'now") set its verdict to FAIL on 2026-10-25, and #2803 set live = false in its experiment',
    },
}


def sleeve_venue(exp: registry.Experiment) -> str:
    """Where ``exp`` trades: CRYPTO_VENUE for a crypto sleeve (ADR 0010), Alpaca for every other."""
    return CRYPTO_VENUE if is_crypto(exp) else 'alpaca'


def sleeve_pause(name: str, venue: str) -> dict | None:
    """The owner's pause of sleeve ``name`` when it is in force while the sleeve trades on ``venue``, else None. A
    ``venue`` that names no known venue (a typo such as ``'Alpaca'``) holds on every venue: a typo never lifts a
    pause (#2750)."""
    pause = SLEEVE_PAUSES.get(name)
    if not pause:
        return None
    where = pause.get('venue')
    return pause if where in (None, venue) or where not in PAUSE_VENUES else None


def _paused(journal: dict, exp: registry.Experiment, report: dict) -> bool:
    """A paused sleeve (``sleeve_pause``) leaves the journal, so the session sells what it held, and is reported."""
    pause = sleeve_pause(exp.name, sleeve_venue(exp))
    if not pause:
        return False
    journal['sleeves'].pop(exp.name, None)
    # its stop records go too, so an unpause starts fresh; a stale-mark stop limit still pending is kept and followed
    coins = (journal.get('exits') or {}).get(exp.name) or {}
    for sym in [s for s, st in coins.items() if not (st.get('blocked') and (st.get('exit_order') or {}).get('type') == 'limit')]:
        del coins[sym]
    if not coins:
        (journal.get('exits') or {}).pop(exp.name, None)
    report['sleeves'][exp.name] = {'skipped': 'paused', 'tier': exp.tier, **pause}
    return True


def apply_caps(promoted: list[registry.Experiment], budget: float, caps: dict | None = None,
               incubating: list[registry.Experiment] | None = None) -> float:
    """Clip capped sleeves to their ``max`` share of equity and route the freed weight to their ``freed_to``
    sleeves up to MAX_SLEEVE_SHARE of ``budget`` each (the same cap ``promoted_weights`` uses). If freed weight
    remains and named takers are in incubation, routes to them up to ``incubating_taker_limit`` (default 0.35).
    Records the cap on each sleeve's ``allocation_rule`` and returns the share of equity left in cash."""
    caps = ALLOCATION_CAPS if caps is None else caps
    limit = budget * max(MAX_SLEEVE_SHARE, 1 / len(promoted)) if promoted else 0.0
    cash = 0.0
    for e in promoted:
        cap = caps.get(e.name)
        if not cap or e.allocation <= cap['max'] + 1e-12:
            continue
        freed = e.allocation - cap['max']
        e.allocation = cap['max']
        e.allocation_rule['cap'] = {k: cap[k] for k in ('max', 'decided', 'by', 'reason')} | {'freed': freed}
        if cap.get('kill') is not None:
            e.allocation_rule['cap']['kill'] = cap['kill']
        takers = [t for t in promoted if t.name in cap.get('freed_to', ()) and t.name not in caps]
        while freed > 1e-12:  # water-filling: pro rata to the rule allocation, clipped at the 70% limit
            room = {t.name: limit - t.allocation for t in takers if limit - t.allocation > 1e-12}
            if not room:
                break
            base = sum(t.allocation for t in takers if t.name in room)
            given = 0.0
            for t in takers:
                if t.name in room:
                    share = freed * (t.allocation / base if base else 1 / len(room))
                    add = min(share, room[t.name])
                    t.allocation += add
                    if not hasattr(t, 'allocation_rule') or t.allocation_rule is None:
                        t.allocation_rule = {}
                    t.allocation_rule['freed_in'] = t.allocation_rule.get('freed_in', 0.0) + add
                    t.allocation_rule.setdefault('freed_from', []).append(e.name)
                    given += add
            freed -= given
        if freed > 1e-12 and incubating:
            inc_limit = cap.get('incubating_taker_limit', 0.35)
            if inc_limit is None:
                inc_limit = 0.35
            inc_takers = [t for t in incubating if t.name in cap.get('freed_to', ()) and t.name not in caps]
            while freed > 1e-12:
                room = {t.name: inc_limit - t.allocation for t in inc_takers if inc_limit - t.allocation > 1e-12}
                if not room:
                    break
                base = sum(t.allocation for t in inc_takers if t.name in room)
                given = 0.0
                for t in inc_takers:
                    if t.name in room:
                        share = freed * (t.allocation / base if base else 1 / len(room))
                        add = min(share, room[t.name])
                        t.allocation += add
                        if not hasattr(t, 'allocation_rule') or t.allocation_rule is None:
                            t.allocation_rule = {}
                        t.allocation_rule['freed_in'] = t.allocation_rule.get('freed_in', 0.0) + add
                        t.allocation_rule.setdefault('freed_from', []).append(e.name)
                        given += add
                freed -= given
        cash += freed
        e.allocation_rule['cap']['to_cash'] = freed
    return cash


def allocation_view(sleeves: list[registry.Experiment]) -> dict:
    """Each live sleeve's share of equity, the rule that set it and any user cap with its reason, plus the share
    left in cash by a cap that could not be routed (``plan['allocation']``). The AI sleeve is budgeted apart."""
    out = {e.name: {'tier': e.tier, 'allocation': e.allocation,
                    **{k: v for k, v in (getattr(e, 'allocation_rule', None) or {}).items()}} for e in sleeves}
    for v in out.values():
        if 'freed_from' in v:
            v['freed_from'] = sorted(set(v['freed_from']))
    sources = {n: v['cap']['to_cash'] for n, v in out.items() if (v.get('cap') or {}).get('to_cash', 0) > 1e-9}
    return {'sleeves': out, 'cash': max(0.0, 1 - sum(e.allocation for e in sleeves)),
            'cap_cash': sum(sources.values()),  # the part of the cash the user caps leave uninvested
            'cash_reason': CASH_REASON.format(names=' and '.join(sources)) if sources else None}


def kill_rule(exp: registry.Experiment) -> dict | None:
    """The drawdown kill a sleeve is held to: the incubation tier's, a user cap's ``kill`` while that cap stands, or
    a user sleeve kill (``SLEEVE_KILLS``), with its reason and date; the tightest applies when several do. None: no
    kill rule (a promoted sleeve with neither)."""
    rules: list[dict[str, Any]] = []
    if exp.tier == 'incubation':
        rules.append({'kill_drawdown': registry.INCUBATION['kill_drawdown'], 'rule': 'incubation'})
    for source, entry in (('allocation_cap', ALLOCATION_CAPS.get(exp.name)), ('sleeve_kill', SLEEVE_KILLS.get(exp.name))):
        if entry and entry.get('kill') is not None:
            rules.append({'kill_drawdown': entry['kill'], 'rule': source, 'decided': entry['decided'], 'by': entry['by'],
                          'reason': entry['reason']})
    return max(rules, key=lambda r: float(r['kill_drawdown'])) if rules else None


def holdout_sharpe(name: str) -> float:
    """The stressed holdout Sharpe the weights use: over T-bills once the look carries it (ADR 0027), else raw."""
    h = (registry.load_state(name).get('holdout') or {}).get('stress') or {}
    excess = (h.get('excess') or {}).get('sharpe')
    return float(excess if excess is not None else h.get('sharpe') or 0)


def promoted_weights(sharpes: list[float]) -> list[float]:
    """Portfolio rule (2026-09-25): promoted sleeves share the budget in proportion to their
    stressed holdout Sharpe (floored at 0), each capped at MAX_SLEEVE_SHARE with the excess
    spread over the others. Equal split before: a marginal PASS halved the strongest sleeve."""
    n = len(sharpes)
    if not n:
        return []
    raw = [max(x, 0.0) for x in sharpes]
    if not sum(raw):
        return [1 / n] * n
    w = [x / sum(raw) for x in raw]
    if n == 1:
        return [1.0]
    cap = max(MAX_SLEEVE_SHARE, 1 / n)
    for _ in range(n):  # water-filling: clip at the cap, redistribute the rest pro rata
        over = [i for i, x in enumerate(w) if x > cap + 1e-12]
        if not over:
            break
        spare = sum(w[i] - cap for i in over)
        free = [i for i in range(n) if i not in over and w[i] < cap]
        for i in over:
            w[i] = cap
        base = sum(w[i] for i in free)
        for i in free:
            w[i] += spare * (w[i] / base if base else 1 / len(free))
    return w


def _with_today(prices: dict, snaps: dict, today: pd.Timestamp) -> dict:
    """Append today's partial bar (IEX feed) as the latest row."""
    rows = {}
    for sym, snap in snaps.items():
        bar, last = snap.get('dailyBar') or {}, (snap.get('latestTrade') or {}).get('p')
        if bar and last:
            rows[sym] = {'open': bar['o'], 'high': max(bar['h'], last), 'low': min(bar['l'], last),
                         'close': last, 'volume': bar['v']}
    out: dict[str, Any] = {}
    for field, frame in prices.items():
        frame = frame.loc[:today - pd.Timedelta(days=1)].copy()
        frame.loc[today] = {s: rows.get(s, {}).get(field, float('nan')) for s in frame.columns}
        out[field] = frame
    return out


# Strategies whose signal is a FRED series read through ``spread_loader``. Research reads the committed snapshot
# (``data.fred``); a live sleeve needs today's observations, so ``strategy_targets`` hands these ``live_fred``.
FRED_SIGNALS = frozenset({'credit_filter', 'curve_duration'})


FRED_WARN_EVERY = 3600  # seconds between fallback warnings per series
_FRED_WARNED: dict[str, float] = {}


def live_fred(series: str) -> pd.Series:
    """A FRED series for a live sleeve: fetched keyless from fred.stlouisfed.org (reachable from production), cached for
    ``data.MAX_AGE_HOURS`` and served from that cache when a fetch fails. With neither, the committed research snapshot,
    logged: its last observation ages past the strategy's ``max_stale_sessions`` and the sleeve then holds its safe
    asset (``credit_state``/``usable_spread``), so a FRED outage never raises inside a session or blocks other sleeves."""
    try:
        return data.fred(series, snapshot=False)
    except Exception as e:
        snap = data.fred(series)
        data.note_snapshot_fallback(series, str(snap.index[-1].date()) if len(snap) else '')
        now = time.monotonic()
        if now - _FRED_WARNED.get(series, -FRED_WARN_EVERY) >= FRED_WARN_EVERY:  # once an hour, not every 5 minutes
            _FRED_WARNED[series] = now
            log.warning('FRED %s unavailable live (%s); using the committed snapshot', series, failure_text(e))
        return snap


def strategy_targets(exp: registry.Experiment, prices: dict, **override) -> pd.DataFrame:
    """The strategy's target weights on every row of ``prices`` (``override`` replaces fixed parameters)."""
    if exp.strategy in FRED_SIGNALS:
        override = {'spread_loader': live_fred, **override}
    target = STRATEGIES[exp.strategy](prices if exp.signal_symbols else
                                      {k: v[exp.universe] for k, v in prices.items()}, **{**exp.fixed, **override})
    if not isinstance(target, pd.DataFrame):
        raise ValueError(f'{exp.name}: leg-based strategies are not supported live yet')
    return target.reindex(columns=exp.universe).fillna(0)


def sleeve_targets(exp: registry.Experiment, prices: dict) -> dict[str, float]:
    """The sleeve's weights now: the last row of ``strategy_targets`` (``explain`` reads the same frame)."""
    last = strategy_targets(exp, prices).iloc[-1]
    return {s: float(w) for s, w in last.items() if abs(w) > 1e-9}


def stale_symbols(close: pd.DataFrame, expected: pd.Timestamp | None) -> list[str]:
    """Listed symbols without a bar on the expected (latest) session."""
    if expected is None or close.empty or close.index[-1] != expected:
        return list(close.columns)
    last = close.iloc[-1]
    return [s for s in close.columns if pd.isna(last[s]) and close[s].notna().any()]


def stale_quotes(api, symbols: list[str], now: datetime, trades: dict | None = None) -> dict[str, dict]:
    """Coins whose Alpaca price is stale at ``now``: ``{symbol: {last_trade_at, reason}}`` for each coin with no
    latest trade on Alpaca, or one older than ``STALE_QUOTE``. Alpaca marks a position at its last trade, so such a
    coin's ``market_value`` (what the crypto session sizes the gap on) is stale and a market buy would meet a thin
    book. An execution-safety guard, not a signal: the sleeve's targets are unchanged. Raises if the read fails."""
    if not symbols:
        return {}
    trades = latest_crypto_trades(api, symbols) if trades is None else trades
    out: dict[str, dict] = {}
    for s in symbols:
        trade = trades.get(s)
        if trade is None:
            out[s] = {'last_trade_at': None, 'reason': 'no Alpaca trade'}
        elif trade.get('t') and now - _ts(trade['t']) > STALE_QUOTE:
            out[s] = {'last_trade_at': trade['t'], 'reason': f"no Alpaca trade for {_age_text(now - _ts(trade['t']))}"}
    return out


def latest_crypto_trades(api, symbols: list[str]) -> dict:
    """``{symbol: {p, t, ...}}``: Alpaca's latest trade of each coin (a coin with none is absent). Raises if the read fails."""
    if not symbols:
        return {}
    return api._call(f"{DATA_API}/v1beta3/crypto/us/latest/trades?symbols={','.join(symbols)}").get('trades') or {}


def _age(now: datetime, at) -> timedelta | None:
    """How old a stamp is at ``now`` (negative when it is later than ``now``); None when it is missing or unreadable."""
    try:
        return now - _ts(at) if at else None
    except (TypeError, ValueError):
        return None


def _age_text(age: timedelta) -> str:
    return f'{age.total_seconds() / 3600:.0f} h' if age >= timedelta(hours=2) else f'{age.total_seconds() / 60:.0f} min'


def coinbase_mid(symbol: str, now: datetime) -> dict:
    """``{mid, at, source}``: the Coinbase spot mid of ``symbol`` (USD), the reference price of the Markets board and
    ``lab.marketdata.cross``. The point the marketdata job records every minute (``lab.marketdata.board``, for
    ``cross.COINS``) is used when it is at most ``REFERENCE_MAX_AGE`` old at ``now``; otherwise the Coinbase book is read
    through ``lab.marketdata`` (the same source). ``at`` is the quote's own time. Raises when neither gives a mid."""
    from lab import marketdata
    from lab.marketdata import board
    coin, quote = symbol.split('/')
    since = int((now - REFERENCE_MAX_AGE).timestamp() * 1000)
    try:
        recorded = [(t, p['ref']) for t, p in board.history(coin, since) if quote == 'USD' and p.get('ref')]
    except Exception:  # an unreadable history falls back to reading the book
        log.exception('coinbase_mid: recorded history of %s not read', coin)
        recorded = []
    if recorded:
        t, mid = recorded[-1]
        return {'mid': float(mid), 'at': marketdata.iso(t), 'source': 'recorded Coinbase mid (lab.marketdata.board)'}
    tick = marketdata.quote('coinbase', symbol)
    if tick.mid is None:
        raise ValueError('Coinbase book has no two-sided quote')
    return {'mid': float(tick.mid), 'at': marketdata.iso(tick.ts or tick.fetched), 'source': 'Coinbase book (lab.marketdata)'}


def _finite(v) -> float | None:
    """``v`` as a finite float, else None: a NaN or infinite price reads as missing, so the guard holds the buy."""
    x = _num(v)
    return x if x is not None and math.isfinite(x) else None


def crypto_buy_holds(buys: dict[str, float], now: datetime, trades: dict, trades_error: str | None = None,
                     reference=None) -> dict[str, dict]:
    """The crypto buys (``{symbol: USD}``) that must not go out now, each with why: ``{symbol: {reason, detail, buy_usd,
    alpaca_price, alpaca_at, coinbase_mid, coinbase_at, coinbase_source, diff_bp, limit_bp}}``. Fails closed:

    * ``stale_price``: Alpaca's latest trade is missing, has no price or time, or is older than ``STALE_QUOTE``
      (or the latest-trades read failed: ``trades_error``);
    * ``reference_unavailable``: the Coinbase mid (``reference``, default ``coinbase_mid``) could not be read or is
      older than ``REFERENCE_MAX_AGE``;
    * ``price_mismatch``: the two differ by more than ``PRICE_MISMATCH_BP``.

    Sells never come here. An execution-safety guard: targets, sizing, exits, stops and kill rules are unchanged."""
    reference = reference or coinbase_mid
    out, down = {}, None
    for sym, usd in buys.items():
        trade = trades.get(sym) or {}
        price, at = _finite(trade.get('p')), trade.get('t')
        rec = {'buy_usd': round(float(usd), 2), 'alpaca_price': price, 'alpaca_at': at, 'coinbase_mid': None,
               'coinbase_at': None, 'coinbase_source': None, 'diff_bp': None, 'limit_bp': PRICE_MISMATCH_BP}
        ref_error = down
        if down is None:
            try:
                ref = reference(sym, now)
                rec.update(coinbase_mid=_finite(ref.get('mid')), coinbase_at=ref.get('at'), coinbase_source=ref.get('source'))
            except Exception as e:
                ref_error = f'Coinbase mid unavailable ({type(e).__name__})'
                if not isinstance(e, (KeyError, ValueError)):
                    down = ref_error  # one failed read (a timeout, a refused host) is not retried per coin this session
        if price and rec['coinbase_mid']:
            rec['diff_bp'] = round((price / rec['coinbase_mid'] - 1) * 1e4, 1)
        alpaca_age, ref_age = (a if a is None or a >= -FUTURE_SKEW else None
                               for a in (_age(now, at), _age(now, rec['coinbase_at'])))
        if trades_error or price is None or price <= 0 or alpaca_age is None:
            why = trades_error or ('no Alpaca trade' if trades.get(sym) is None else 'Alpaca trade has no price or time')
            out[sym] = {**rec, 'reason': 'stale_price', 'detail': why}
        elif alpaca_age > STALE_QUOTE:
            out[sym] = {**rec, 'reason': 'stale_price',
                        'detail': f'no Alpaca trade for {_age_text(alpaca_age)} (limit {_age_text(STALE_QUOTE)})'}
        elif ref_error or not rec['coinbase_mid'] or rec['coinbase_mid'] <= 0 or ref_age is None:
            out[sym] = {**rec, 'reason': 'reference_unavailable', 'detail': ref_error or 'Coinbase mid missing'}
        elif ref_age > REFERENCE_MAX_AGE:
            out[sym] = {**rec, 'reason': 'reference_unavailable', 'detail': f'Coinbase mid {ref_age.total_seconds():.0f} s old '
                                                                          f'(limit {REFERENCE_MAX_AGE.total_seconds():.0f} s)'}
        elif rec['diff_bp'] is not None and abs(float(rec['diff_bp'])) > PRICE_MISMATCH_BP:
            out[sym] = {**rec, 'reason': 'price_mismatch', 'detail': f"Alpaca {price:g} vs Coinbase mid {rec['coinbase_mid']:g}: "
                                                                    f"{rec['diff_bp']:+.0f} bp (limit {PRICE_MISMATCH_BP:g})"}
    return out


def _limit_text(px: float) -> str:
    """A sell's limit price as Alpaca takes it: six significant figures, plain notation (never exponent form for a sub-cent
    coin), cut down to the nine decimals Alpaca allows (a PEPE sell at 0.00000449775 was refused, 2026-10-25); cutting
    down keeps a sell limit marketable."""
    return format(Decimal(f'{px:.6g}').quantize(Decimal('1e-9'), rounding=ROUND_DOWN).normalize(), 'f')


def stale_sell_terms(symbols: list[str], now: datetime, stale: dict[str, dict], reference=None) -> dict[str, dict]:
    """How each crypto sell in ``symbols`` whose Alpaca mark is stale (``stale``: ``stale_quotes``) goes out (#856):
    ``{symbol: {type, limit_price, coinbase_mid, coinbase_at, coinbase_source, band_bp, text}}``. ``type`` is ``limit``,
    with ``limit_price`` = mid x (1 - SELL_BAND_BP / 1e4), when the Coinbase mid (``reference``, default ``coinbase_mid``)
    reads, is positive and is at most ``REFERENCE_MAX_AGE`` old at ``now``; otherwise ``market``, with ``text`` saying why
    (a sell never waits on a reference the desk lacks). A coin with a fresh mark is absent. Never raises."""
    reference = reference or coinbase_mid
    out, down = {}, None
    for sym in symbols:
        if sym not in stale:
            continue
        reason = (stale[sym] or {}).get('reason') or 'stale mark'
        rec = {'type': 'market', 'limit_price': None, 'coinbase_mid': None, 'coinbase_at': None, 'coinbase_source': None,
               'band_bp': SELL_BAND_BP}
        why = down
        if down is None:
            try:
                ref = reference(sym, now)
                rec.update(coinbase_mid=_finite(ref.get('mid')), coinbase_at=ref.get('at'), coinbase_source=ref.get('source'))
            except Exception as e:
                why = f'Coinbase mid unavailable ({type(e).__name__})'
                if not isinstance(e, (KeyError, ValueError)):
                    down = why  # one failed read (a timeout, a refused host) is not retried per coin this session
        age = _age(now, rec['coinbase_at'])
        cb_mid = rec['coinbase_mid']
        if why is None and (cb_mid is None or not isinstance(cb_mid, (int, float)) or cb_mid <= 0 or age is None or age < -FUTURE_SKEW):
            why = 'Coinbase mid missing'
        elif why is None and age is not None and age > REFERENCE_MAX_AGE:
            why = f'Coinbase mid {age.total_seconds():.0f} s old (limit {REFERENCE_MAX_AGE.total_seconds():.0f} s)'
        if why:
            out[sym] = {**rec, 'text': f'market ({reason}; no fresh Coinbase mid: {why})'}
        else:
            mid_val = float(cb_mid) if isinstance(cb_mid, (int, float)) else 0.0
            px = _limit_text(mid_val * (1 - SELL_BAND_BP / 1e4))
            out[sym] = {**rec, 'type': 'limit', 'limit_price': px,
                        'text': f"limit at {px} ({reason}; Coinbase mid {mid_val:g} less {SELL_BAND_BP:g} bp)"}
    return out


def _journal() -> dict:
    path = STATE_DIR / 'state.json'
    return json.loads(path.read_text()) if path.exists() else {'sleeves': {}, 'runs': []}


def track_sleeve(prev: dict | None, last: pd.Series) -> tuple[float, float]:
    """Forward NAV and peak of a sleeve: its previous holdings marked from the previous
    session's closes to today's (before fees). Starts at 1.0."""
    prev = prev or {}
    nav, peak, marks, capital = prev.get('nav', 1.0), prev.get('peak', 1.0), prev.get('marks') or {}, prev.get('capital')
    if marks and capital:
        held = prev.get('notional') or {s: q * marks[s] for s, q in prev.get('shares', {}).items() if s in marks}
        pnl = sum(v * (float(last[s]) / marks[s] - 1) for s, v in held.items()
                  if marks.get(s) and s in last.index and pd.notna(last[s]))
        # Holdings sold between sessions (intraday stops) left `held`; their move from the mark to the
        # exit is booked here, or the kill rule would never see a stopped-out loss.
        pnl += float(prev.get('realized_pnl') or 0.0)
        nav *= 1 + pnl / capital
    return nav, max(peak, nav)


def _killed(journal: dict, exp: registry.Experiment, nav: float, peak: float, at: str) -> bool:
    """Enforce the kill rule (``kill_rule``: incubation, or a user cap's): a sleeve down more than its kill
    drawdown from its forward peak stops trading (its positions are sold) until a human revives it in state.json."""
    killed = journal.setdefault('killed', {})
    rule = kill_rule(exp)
    # 1e-12: a drawdown of exactly the limit (nav 0.8 of peak 1.0 is -0.19999999999999996 in floats) kills.
    if exp.name not in killed and rule and nav / peak - 1 <= rule['kill_drawdown'] + 1e-12:
        killed[exp.name] = {'at': at, 'nav': nav, 'peak': peak, 'drawdown': nav / peak - 1}
        if rule['rule'] != 'incubation':  # an incubation kill keeps its record as before
            killed[exp.name].update(rule)
    if exp.name in killed:
        journal['sleeves'].pop(exp.name, None)
        return True
    return False


def apply_exit_rule(journal: dict, name: str, rule: exits.ExitRule, prices: dict, weights: dict[str, float],
                    at: str, evals: dict | None = None) -> tuple[dict[str, float], list[str]]:
    """Session step of a sleeve's exit rule (completed bars only). Returns the weights with
    stopped coins held at zero (their share stays in cash) and the coins stopped this session.
    ``evals`` (display only; only a run that sends nothing passes it, ``_plan_crypto``): each coin a ``close``-trigger rule
    evaluated gets what that evaluation used (``_stop_eval``). It is written after each decision and read by nothing here,
    so the weights, the stopped coins and the journal are the same with or without it."""
    state = journal.setdefault('exits', {}).setdefault(name, {})
    close = prices['close'].iloc[-1]
    a = exits.atr(prices['high'], prices['low'], prices['close'], rule.atr_window).iloc[-1]
    stopped = []
    for sym in list(state):
        st, w = state[sym], weights.get(sym, 0.0)
        if st.get('blocked'):
            if w <= 0:  # the strategy's own target reset: a later positive target is a fresh entry
                del state[sym]
            continue
        if w <= 0 or pd.isna(close.get(sym)):  # the strategy exited by itself
            del state[sym]
            continue
        pos = exits.roll(exits.Position(st['entry_price'], st['entry_date'], st['entry_atr'], st['running_high']), float(close[sym]))
        st.update(running_high=pos.running_high, atr=float(a[sym]) if pd.notna(a.get(sym)) else st.get('atr'))
        if rule.trigger == 'close' and exits.evaluate(rule, pos, st['atr'], float(close[sym])).exit:
            st.update(blocked=True, blocked_at=at, reason=f'close {float(close[sym]):.6g} at or below the stop')
            stopped.append(sym)
        if evals is not None and rule.trigger == 'close':
            evals[sym] = _stop_eval(rule, pos, st['atr'], float(close[sym]), close.name)
    out: dict[str, Any] = {}
    for sym, w in weights.items():
        if state.get(sym, {}).get('blocked'):
            continue
        if w > 0 and sym not in state and pd.notna(close.get(sym)) and pd.notna(a.get(sym)):
            pos = exits.start(float(close[sym]), close.name, float(a[sym]))
            state[sym] = {'entry_price': pos.entry_price, 'entry_date': pos.entry_date, 'entry_atr': pos.entry_atr,
                          'running_high': pos.running_high, 'atr': pos.entry_atr, 'blocked': False}
        out[sym] = w
    return out, stopped


_SIGTERM_STATE: dict = {'depth': 0, 'received': False, 'prev': None}


@contextmanager
def _defer_sigterm():
    """Defer SIGTERM on the main thread until the current journal save or run finishes, then exit cleanly."""
    on_main = threading.current_thread() is threading.main_thread() and hasattr(signal, 'SIGTERM')
    if on_main:
        if _SIGTERM_STATE['depth'] == 0:
            _SIGTERM_STATE['prev'] = signal.getsignal(signal.SIGTERM)
            _SIGTERM_STATE['received'] = False
            signal.signal(signal.SIGTERM, lambda _s, _f: _SIGTERM_STATE.update(received=True))
        _SIGTERM_STATE['depth'] += 1
    try:
        yield
    finally:
        if on_main:
            _SIGTERM_STATE['depth'] -= 1
            if _SIGTERM_STATE['depth'] == 0:
                prev, got = _SIGTERM_STATE['prev'], _SIGTERM_STATE['received']
                _SIGTERM_STATE.update(prev=None, received=False)
                signal.signal(signal.SIGTERM, prev)
                if got:
                    if callable(prev):
                        prev(signal.SIGTERM, None)
                    elif prev != signal.SIG_IGN:
                        raise SystemExit(0)


def _save(journal: dict) -> None:
    with _defer_sigterm():
        _save_now(journal)


def _save_now(journal: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:  # the valuation records first: a crash in between repeats a key, never loses one
        fill_nav.flush(journal, STATE_DIR)
    except Exception:  # never let the ledger stop state.json (executed runs, fired stops) from being saved
        try:  # a malformed fill_book value in state must not crash the save itself (#177): the count is best-effort
            n = len((journal.get('fill_book') or {}).get('outbox') or [])
        except Exception:
            n = -1
        log.exception('fill_nav: valuation ledger not written; %d records kept for the next save', n)
    try:  # the decision trace the same way: a failure keeps its queue, leaves a marker and never stops state.json
        decision_trace.flush(journal, STATE_DIR)
    except Exception:
        try:  # a malformed decision_trace value in state must not crash the save itself (#177)
            queued = (journal.get('decision_trace') or {}).get('outbox') or []
        except Exception:
            queued = []
        try:
            n = len(queued)
        except Exception:
            n = -1
        log.exception('decision_trace: not written; %d records kept for the next save', n)
        try:
            decision_trace.mark_failed(journal, 'write', datetime.now(timezone.utc).isoformat(timespec='seconds'),
                                       [c for r in queued if isinstance(r, dict) for c in r.get('orders') or []])
        except Exception:
            log.exception('decision_trace: failure marker not kept')
    try:  # the veto record (lab.analyst.vetoes) the same way: a failure keeps its queue and never stops state.json
        vetoes.flush(journal, STATE_DIR)
    except Exception:
        log.exception('vetoes: not written; kept for the next save')
    try:  # the orders' split records (fill_splits.jsonl, #321/#372) last, the same way: a failure keeps the queue
        fill_nav.flush_splits(journal, STATE_DIR)
    except Exception:
        try:  # a malformed fill_book value must not crash the save itself: the count is best-effort
            n = len((journal.get('fill_book') or {}).get('split_outbox') or [])
        except Exception:
            n = -1
        log.exception('fill_nav: split records not written; %d kept for the next save', n)
    tmp = STATE_DIR / 'state.json.tmp'
    with tmp.open('w', encoding='utf-8') as f:
        f.write(json.dumps(journal, indent=1, default=str))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(STATE_DIR / 'state.json')


def due_session(now: datetime, calendar_day: dict | None) -> str | None:
    """Which session window `now` falls in, given Alpaca's calendar row for today."""
    if not calendar_day:
        return None
    local = now.astimezone(NY)
    for name, (anchor, before, until, _, _) in SESSIONS.items():
        hh, mm = map(int, calendar_day[anchor].split(':'))
        at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if at - timedelta(minutes=before) <= local <= at - timedelta(minutes=until):
            return name
    return None


def crypto_due(journal: dict, utc: datetime) -> bool:
    """Today's crypto session has not executed, the daily bar is closed, and we are not
    inside the retry pause after an attempt that was blocked by stale data."""
    if utc.time() < CRYPTO_START:
        return False
    if any(r['id'] == f'{utc.date().isoformat()}-crypto' and r.get('executed') for r in journal['runs']):
        return False
    last = journal.get('crypto_attempt')
    return not last or utc - datetime.fromisoformat(last) >= CRYPTO_RETRY


CRYPTO_MISSED_AFTER = dtime(1, 10)  # UTC: an hour after CRYPTO_START without an executed session is an alert


def crypto_session_record(journal: dict, expected: bool | None = None) -> dict:
    """The last executed crypto session's UTC date, and whether crypto sessions are expected. ``expected`` is
    whether a crypto sleeve is live now (``status`` passes it from ``passing()``, so a retired crypto sleeve's old
    runs never raise a missed-session alert); without it, the journal's crypto runs and sleeves stand in.
    ``venue_mismatch`` (#2179): the newest crypto run's (``_plan_crypto``), its two venue ids only, else None; the
    crypto-venue alert (ops/jobs/alerts.py ``eval_crypto_venue``) reads it from ``/healthz``. ``last_failure``
    (#3039): ``{at, error}`` of the newest failed attempt (``_crypto_failed``) on a UTC day after the last executed
    session, else None; /healthz serves its class only, /api/system its text."""
    runs = [r for r in journal.get('runs') or [] if r.get('session') == 'crypto']
    done = sorted(str(r['id'])[:10] for r in runs if r.get('executed') and r.get('id'))
    if expected is None:
        expected = bool(runs) or any(sl.get('kind') == 'crypto' for sl in (journal.get('sleeves') or {}).values())
    m = runs[-1].get('venue_mismatch') if runs else None
    fail = journal.get('crypto_failure')
    fail = fail if isinstance(fail, dict) and str(fail.get('at') or '')[:10] > (done[-1] if done else '') else None
    return {'last': done[-1] if done else None, 'expected': bool(expected),
            'venue_mismatch': {k: m.get(k) for k in ('journal', 'env')} if isinstance(m, dict) else None,
            'last_failure': {'at': fail.get('at'), 'error': str(fail.get('error') or '')[:160]} if fail else None}


def crypto_session_health(record: dict | None, now: datetime) -> dict:
    """``record`` (crypto_session_record) at ``now``: ``missed`` once CRYPTO_MISSED_AFTER passes on a UTC day
    whose session has not executed, when sessions are expected."""
    record = record or {}
    utc = now.astimezone(timezone.utc)
    today = utc.date().isoformat()
    missed = bool(record.get('expected')) and utc.time() >= CRYPTO_MISSED_AFTER and record.get('last') != today
    return {'last': record.get('last'), 'today': today, 'executed_today': record.get('last') == today, 'missed': missed,
            'expected': bool(record.get('expected')), 'due_by': f'{CRYPTO_MISSED_AFTER:%H:%M} UTC',
            'retry_minutes': int(CRYPTO_RETRY.total_seconds() // 60), 'venue_mismatch': record.get('venue_mismatch'),
            'last_failure': record.get('last_failure')}


def cancel_stale(api: Alpaca, now: datetime) -> list[str]:
    """Cancel the trader's own continuous-session orders that have not filled within STALE_ORDER
    (Alpaca paper sometimes leaves crypto market orders unmatched). Auction orders (opg/cls) wait
    for their auction. The next session re-plans from actual positions."""
    out = []
    for o in api.get('/v2/orders?status=open&limit=200'):
        if not (o.get('client_order_id') or '').startswith('lab-') or o.get('time_in_force') in ('opg', 'cls'):
            continue
        if pd.Timestamp(now) - pd.Timestamp(o['submitted_at']) >= STALE_ORDER:  # Alpaca stamps carry nanoseconds
            try:
                api.cancel(o['id'])
                out.append(o['symbol'])
            except Exception:  # still open: a crypto retry reads it and sends no second copy (_session_open_orders)
                log.exception('stale order %s not cancelled', o.get('client_order_id'))
    return out


# ------------------------------------------------------------------ post-restore entry fence (#373)
# lab.core.backup.restore writes the marker; this module only reads it, and only the two logged steps below remove it.

RESTORE_FENCE = Path(FENCE).name          # <STATE_DIR>/restore-fence.json (lab.core.backup.FENCE in the volume layout)
RESTORE_FENCE_LOG = 'restore-fence.jsonl'  # every reconciliation attempt and owner clear, appended
RESTORE_FENCE_MAX = 1 << 16                # bytes: a larger marker is not read, and counts as unreadable (fenced)
FENCE_RULE = ('state was restored from a backup: no order that opens or adds to a position goes out until '
              '`python3 -m lab fence reconcile` passes or the owner clears the fence (docs/operations/ops.md); exits, stops, kills, '
              'flattening and cancels still run')
# Reconciliation tolerances: the restored journal's holdings (its fill book) against the broker's positions.
RESTORE_SHARE_TOLERANCE = 0.5              # shares: any lost equity order moves a position by at least one whole share
# Crypto: Alpaca takes its 25 bp buy fee in coins; the fill book nets it (#1919), but books from before that fix still hold
# the fee coins, and an unreported fee is netted at the schedule, not the exact amount. A coin matches
# within 1% of the account's holding, or within the smallest crypto order the trader sends (dust, probes).
RESTORE_CRYPTO_TOLERANCE = 0.01
RESTORE_CRYPTO_TOLERANCE_USD = MIN_CRYPTO_ORDER
RESTORE_OPEN_ORDERS = 500                  # one page of open orders; a full page is an incomplete read (fenced)
# The broker's order history since the backup (every status): one page, oldest first; a full page is an incomplete read
# (fenced). It starts RESTORE_ORDER_MARGIN before the backup's ``created_at``: a session that sent orders just before the
# backup may have saved its journal only after the backup read it, and the broker's clock is not ours.
RESTORE_ORDER_PAGE = 500
RESTORE_ORDER_MARGIN = timedelta(minutes=15)
RESTORE_VENUE_HISTORY = timedelta(days=6)  # a crypto venue lists at most 7 days of orders from a start (Bybit): older is unread
BOT_ORDER_PREFIX = 'lab-'                  # every order this module sends; probes send ``probe-``, a manual order neither
# state.json key, written only while fenced: each sleeve holding the fence kept below its target (``_fence_record``).
FENCE_HOLDS = 'restore_fence_holds'


# ------------------------------------------------------------------ daily-loss circuit breaker
# A session that starts with the account down more than DAILY_LOSS_LIMIT since the prior close (Alpaca's
# ``last_equity``) sends reductions only, through the fence's withheld path: no order that opens or adds to a position
# goes out; exits, stops, kills, flattening and cancels run as always, and nothing is latched: the next session with
# the loss inside the limit plans as usual. Alpaca's ``last_equity`` is the prior trading day's close, so the crypto
# session at 00:05 UTC reads the move since 16:00 ET. Read once per session, from the account read the planner makes.
DAILY_LOSS_LIMIT = 0.03                    # of last_equity; DAILY_LOSS_LIMIT_PCT (a service variable, in percent) overrides
DAILY_LOSS_RULE = ('the account is down more than the daily loss limit since the prior close: no order that opens or '
                   'adds to a position goes out this session; exits, stops, kills, flattening and cancels still run')


def daily_loss_limit() -> float:
    """The limit as a fraction of ``last_equity``: ``DAILY_LOSS_LIMIT_PCT`` when set to a positive number, else
    ``DAILY_LOSS_LIMIT``. Values only: no key or secret is read here."""
    v = _num(os.environ.get('DAILY_LOSS_LIMIT_PCT'))
    return v / 100 if v and v > 0 else DAILY_LOSS_LIMIT


def daily_loss(account: dict, limit: float | None = None) -> dict:
    """The breaker's reading of an account read: ``{limit, equity, last_equity, change, change_pct, tripped, reason}``.
    Tripped when ``equity - last_equity`` is at or below ``-limit * last_equity``, and (#2183 (c), fail closed) when
    the account could not be read (``error``) or carries no equity: adds are held, reductions go out. An account read
    without a usable ``last_equity`` (a new account, one day on a demo venue's book) does not trip: the reason says so."""
    limit = daily_loss_limit() if limit is None else limit
    equity, last = _num(account.get('equity')), _num(account.get('last_equity'))
    out: dict[str, Any] = {'limit': limit, 'equity': equity, 'last_equity': last, 'change': None, 'change_pct': None, 'tripped': False, 'reason': None}
    if account.get('error') or equity is None:
        out.update(tripped=True, reason=f"account not read ({account.get('error') or 'no equity'}): adds held, reductions go out")
        return out
    if not last or last <= 0:
        out['reason'] = 'no prior close to measure against: last_equity not read'
        return out
    change = equity - last
    pct = change / last
    out.update(change=round(change, 2), change_pct=round(pct, 6), tripped=pct <= -limit)
    out['reason'] = (f'daily loss limit: equity {equity:,.2f} is {-pct:.2%} below the prior close {last:,.2f} '
                     f'(limit {limit:.2%}): adds held, reductions go out' if out['tripped'] else
                     f'equity {equity:,.2f} is {pct:+.2%} on the prior close {last:,.2f} (limit -{limit:.2%})')
    return out


def _daily_loss_fence(loss: dict, day: str) -> dict | None:
    """The fence a tripped breaker stands for ``day`` (its hold record lasts the day: the open session, its reconcile
    passes and the close share it), in the restore fence's shape so the planners' withheld path applies unchanged."""
    if not loss.get('tripped'):
        return None
    return {'fenced': True, 'kind': 'daily_loss', 'path': None, 'status': 'daily_loss', 'error': None,
            'fenced_at': f'daily-loss-{day}', 'restored_at': None, 'backup': {}, 'reason': loss['reason'], 'rule': DAILY_LOSS_RULE}


def _breaker(fence: dict | None, account: dict, day: str) -> tuple[dict | None, dict]:
    """The fence a session plans under and its ``daily_loss`` block: the restore fence when it stands (it is stricter:
    it latches until reconciled), else the breaker's fence when the loss trips it, else none."""
    loss = daily_loss(account)
    return (fence or _daily_loss_fence(loss, day)), loss


# ------------------------------------------------------------------ the order receipt: which controls each order cleared
# Every order row the trader records (a session's ``orders``, the fence's ``withheld`` rows, a crypto session's
# ``held_buys``) carries ``checks``: the ladder of controls, in the order the desk applies them, with what each one
# said about this order. Observational: built after the decision from what the planner already had, never read to size,
# send or withhold an order, and written to the row after the request so the body posted to the broker never carries it.
CHECKS_LADDER = ('switch', 'sleeve_kill', 'restore_fence', 'daily_loss', 'ceiling', 'allocation_cap', 'stale_quote', 'price_mismatch')
CHECKS_STATUSES = ('passed', 'withheld', 'unchecked', 'n/a')  # n/a: not applied to this order (not counted in ``of``)


def _reduces_position(order: dict) -> bool:
    """Whether an order row only takes a position toward zero: a sell that is not a short sale, or a cover."""
    effect = order.get('position_effect')
    return effect == 'buy_to_cover' or (order.get('side') == 'sell' and effect != 'sell_short')


def order_checks(order: dict, kind: str, execute: bool, fence: dict | None = None, loss: dict | None = None,
                 sleeves=(), killed: dict | None = None, held: dict | None = None, withheld_by: str | None = None,
                 ceiling: dict | None = None, path: str = 'session') -> dict:
    """The receipt of one order row: ``{passed, of, ladder: [{name, status, detail}]}``, the ladder in
    ``CHECKS_LADDER`` order. ``withheld_by`` names the rung that held the order (the rungs after it are ``n/a``:
    not reached). ``sleeves``: the sleeves in the order's split or withheld adds; ``killed``: ``state.json['killed']``;
    ``held``: the ``crypto_buy_holds`` record of a held buy; ``ceiling``: the per-order ceiling's note (``_send``);
    ``path``: ``session``, ``reconcile``, ``preview`` (the switch is read when the session runs: ``unchecked``) or
    ``stop`` (a stop or AI exit runs under any fence or breaker, so those rungs are ``n/a`` for it). Never raises: a
    failure is one ``unchecked`` ladder, logged."""
    try:
        return _order_checks(order, kind, execute, fence, loss, tuple(sleeves or ()), killed or {}, held, withheld_by, ceiling, path)
    except Exception:
        log.exception('order checks: receipt not built for %s', order.get('client_order_id') or order.get('symbol'))
        return {'passed': 0, 'of': 1, 'ladder': [{'name': 'receipt', 'status': 'unchecked', 'detail': 'the receipt itself failed (logged)'}]}


def _order_checks(order, kind, execute, fence, loss, sleeves, killed, held, withheld_by, ceiling, path) -> dict:
    reduces = _reduces_position(order)
    ladder: list[dict] = []
    reached = True

    def rung(name, status, detail=None):
        nonlocal reached
        if not reached:
            status, detail = 'n/a', 'not reached'
        ladder.append({'name': name, 'status': status, 'detail': detail})
        if name == withheld_by:
            reached = False

    if path == 'preview':
        rung('switch', 'unchecked', 'a preview: LAB_LIVE_EXECUTE is read when the session runs')
    else:
        rung('switch', 'passed' if execute else 'withheld', 'LAB_LIVE_EXECUTE on' if execute else 'LAB_LIVE_EXECUTE off: planned, not sent')
        reached = reached and execute  # planned, not sent: nothing after the switch was applied
    dead = sorted(n for n in sleeves if n in killed)
    if dead and not reduces:
        rung('sleeve_kill', 'withheld', f"a killed sleeve adds in this order: {', '.join(dead)}")
    else:
        rung('sleeve_kill', 'passed', (f"exit of the killed sleeve {', '.join(dead)}" if dead else
                                       f"no killed sleeve in {', '.join(sleeves)}" if sleeves else 'no killed sleeve in this order'))
    if path == 'stop':
        rung('restore_fence', 'n/a', 'a stop runs under any fence')
        rung('daily_loss', 'n/a', 'a stop runs with the breaker tripped')
    else:
        kind_of = (fence or {}).get('kind') or 'restore'
        if withheld_by == 'restore_fence':
            rung('restore_fence', 'withheld', 'opens or adds while the restore fence stands')
        elif fence and kind_of != 'daily_loss':
            rung('restore_fence', 'passed', 'a reduction under the restore fence' if reduces else 'the fence exit in the plan\'s place')
        else:
            rung('restore_fence', 'passed', 'no restore fence')
        if withheld_by == 'daily_loss':
            rung('daily_loss', 'withheld', (loss or {}).get('reason') or 'opens or adds past the daily loss limit')
        elif loss is None or loss.get('change_pct') is None:
            rung('daily_loss', 'unchecked', (loss or {}).get('reason') or 'not read on this path')
        elif loss.get('tripped'):
            rung('daily_loss', 'passed', f"a reduction with the breaker tripped ({loss['change_pct']:+.2%} on the prior close)")
        else:
            rung('daily_loss', 'passed', f"{loss['change_pct']:+.2%} on the prior close (limit -{loss['limit']:.2%})")
    # the per-order ceiling (``_ceiling_check``, applied by ``_send``): its note on the row says withheld or unpriced; a
    # row that was sent with no note was under it, and a row never sent (planned, previewed, held) was never checked
    c = order.get('ceiling') if isinstance(order.get('ceiling'), dict) else ceiling
    if isinstance(c, dict) and c.get('withheld'):
        rung('ceiling', 'withheld', order.get('result') or f"over the ${c.get('limit', 0):,.0f} per-order ceiling")
    elif isinstance(c, dict) and c.get('checked') is False:
        limit_str = f"${c['limit']:,.0f} " if isinstance(c.get('limit'), (int, float)) else ''
        why = 'the check itself failed' if c.get('basis') == 'check failed' else 'unpriced order'
        rung('ceiling', 'unchecked', f"{why}: the {limit_str}ceiling could not be applied")
    elif 'result' not in order:
        rung('ceiling', 'n/a', 'applied when the order is sent')
    elif (limit := order_ceiling()) is None:
        rung('ceiling', 'n/a', f'{ORDER_CEILING_VAR}=off')
    else:
        rung('ceiling', 'passed', f'under the ${limit:,.0f} per-order ceiling ({ORDER_CEILING_VAR})')
    capped = sorted(n for n in sleeves if n in ALLOCATION_CAPS)
    if path == 'stop':
        rung('allocation_cap', 'n/a', 'a stop is not sized by the plan')
    else:  # a property of the plan that sized the order, not a check run here
        rung('allocation_cap', 'passed', 'a plan property: sized at planning within the 70% sleeve share'
             + (f" and the caps on {', '.join(capped)}" if capped else ''))
    if kind == 'crypto' and order.get('side') == 'buy' and path != 'stop':
        reason = (held or {}).get('reason')
        if withheld_by == 'stale_quote' or reason in ('stale_price', 'reference_unavailable'):
            rung('stale_quote', 'withheld', (held or {}).get('detail') or 'no fresh Alpaca trade')
            rung('price_mismatch', 'n/a', 'not reached')
        elif withheld_by == 'price_mismatch' or reason == 'price_mismatch':
            rung('stale_quote', 'passed', 'Alpaca trade fresh')
            rung('price_mismatch', 'withheld', (held or {}).get('detail') or 'Alpaca and Coinbase disagree')
        else:
            rung('stale_quote', 'passed', f'Alpaca trade within {int(STALE_QUOTE.total_seconds() // 60)} min')
            rung('price_mismatch', 'passed', f'within {PRICE_MISMATCH_BP:.0f} bp of the Coinbase mid')
    else:
        rung('stale_quote', 'n/a', 'crypto buys only')
        rung('price_mismatch', 'n/a', 'crypto buys only')
    counted = [r for r in ladder if r['status'] != 'n/a']
    return {'passed': sum(1 for r in counted if r['status'] == 'passed'), 'of': len(counted), 'ladder': ladder}


def _checks_ctx(execute: bool, fence: dict | None, loss: dict | None, journal: dict, path: str = 'session') -> dict:
    """What a planner hands ``_send`` and ``_withhold`` for the receipt: read once per session, never changed by them."""
    killed = journal.get('killed') if isinstance(journal.get('killed'), dict) else {}
    return {'execute': execute, 'fence': fence, 'loss': loss, 'killed': killed, 'path': path}


def _fence_exit(held: float, prior: dict[str, float], target: dict[str, float], tolerance: float = 0.0,
                live: set[str] | None = None) -> tuple[float, dict[str, float], float, dict[str, float]]:
    """The exit the restore fence sends in place of the plan's order (#373, #446), sized as develop sizes an exit: from
    the account's position (``held``, the broker's, as the planner reads it) and the journal's sleeve holdings, never
    from the fill book. ``prior``: each sleeve's holding before this run planned (its targets then, less any increase
    the fence withheld: ``_fence_prior``); ``target``: its targets now. Both in ``held``'s units. ``live``: the sleeves
    still in the journal after this run planned (None: all of them).

    The plan nets every sleeve into one order per symbol, so a sleeve's cut can hide inside another sleeve's buy. The
    fence withholds that buy; what goes out is the order develop would send if no sleeve opened or added:
    - each sleeve on the account's side (the sign of ``held``) cuts to its new target when that is closer to zero: all
      of it after a kill, a retirement, a stop or an AI exit, the long part of a flip, the difference for a smaller
      target. A sleeve that opens or adds keeps what it held. A sleeve on the other side keeps what it held, since its
      cut would add to the account's position; the hold record keeps the wait. One that leaves the journal this run
      (killed or retired: not in ``live``) has no record to keep it, so its cut nets into the exit as develop nets it
      (#446: before, the fence sold up to that holding more than develop's no-add order);
    - the part of the account's position that no sleeve's prior holding claims (``unowned``: a kill latched at an
      earlier session, a retired or unknown holding) goes, as develop flattens a position no sleeve owns. For crypto
      it counts only beyond ``tolerance`` (fees and fill slippage between the model's coins and the account's).
    - less any journal holding the account no longer has (``short``: the bot sold since the backup, or a pre-backup
      buy never filled), netted into the cuts as develop nets it (develop sends ``held`` -> the sum of the targets).

    Returns ``(size, cuts, unowned, keep)``: the sale toward zero (a cover for a short), at least 0 and at most
    ``abs(held)``; each same-side sleeve's cut; the unowned part; and each sleeve's holding once the exit is done
    (``_fence_keep``)."""
    side = (held > 0) - (held < 0)
    cuts, keep, gone = {}, {}, 0.0
    for name in sorted(set(prior) | set(target)):
        p, t = prior.get(name, 0.0), target.get(name, 0.0)
        if side and p * side < 0 and live is not None and name not in live:
            k = t  # on the other side and leaving the journal (t is 0): its cover nets into the exit, as develop nets it
            gone += abs(p) - abs(t)
        elif side and p * side < 0:
            k = p  # on the account's other side: its cut would add to the account's position, so it waits
        elif t == p or _reduces(p, t):
            k = t  # a cut, a sale to zero, or no change
        else:
            k = 0.0 if t * p < 0 else p  # a flip goes flat first; an open or an add waits
        if side and p * side > 0 and abs(p) - abs(k) > 1e-9:
            cuts[name] = abs(p) - abs(k)
        keep[name] = k
    raw = side * (held - sum(prior.values()))
    unowned = raw if raw > tolerance else 0.0
    short = -raw if raw < -tolerance else 0.0  # the account holds less than the journal claims: develop nets it
    return min(abs(held), max(0.0, sum(cuts.values()) + unowned - short - gone)), cuts, unowned, keep


def _fence_keep(journal: dict, fence: dict, kind: str, symbol: str, keep: dict[str, float] | None = None,
                target: dict[str, float] | None = None) -> None:
    """Update the hold record for ``symbol``. Without ``keep`` the order went out as planned or the account is in line:
    the sleeves hold their targets, as develop assumes, and the record is dropped. With it, the fence withheld an order:
    each live sleeve (in ``journal['sleeves']``) that keeps a holding other than its target is recorded."""
    rec = _fence_record(journal, fence, kind)
    live, target = journal.get('sleeves') or {}, target or {}
    kept = {n: k for n, k in (keep or {}).items()
            if n in live and abs(k - target.get(n, 0.0)) > 1e-9 * max(1.0, abs(k))}
    if kept:
        rec[symbol] = kept
    else:
        rec.pop(symbol, None)


def _fence_exit_inputs(journal: dict, start: dict, kind: str, symbol: str, held: float,
                       mark: float | None = None) -> tuple[dict, dict[str, float] | None]:
    """``_fence_exit`` for one symbol, from the account's position and the journal (``start``: ``_fence_prior``).
    Returns its inputs, with ``size`` (whole shares for equities; 0 for a crypto holding with no mark), ``cuts``,
    ``unowned``, ``adds`` (``_fence_adds``) and ``leaving`` (the other-side holdings of sleeves that leave the journal
    this run, netted into it), and each sleeve's holding once the exit is done (None with no mark). Records nothing."""
    prior = _fence_holdings(start['sleeves'], kind, symbol, mark)
    held_rec = start['holds'][kind].get(symbol)
    if prior is not None and isinstance(held_rec, dict):
        prior.update({n: v for n, q in held_rec.items() if (v := _num(q)) is not None})
    live = journal.get('sleeves') or {}
    target = _fence_holdings(live, kind, symbol, mark)
    inputs = {'method': 'fence_exit', 'kind': kind, 'symbol': symbol, 'held': held, 'price': mark, 'prior': prior,
              'target': target, 'size': 0.0, 'cuts': {}, 'unowned': 0.0, 'adds': {}, 'leaving': {},
              'reason': 'restore fence (#373): sized from the account and the journal; the fill book only splits it'}
    if prior is None or target is None:  # a crypto holding with no mark: nothing to size it with
        return inputs, None
    tolerance = RESTORE_CRYPTO_TOLERANCE * abs(held) if kind == 'crypto' else 0.0
    size, cuts, unowned, keep = _fence_exit(held, prior, target, tolerance, set(live))
    if kind == 'shares':
        size = float(math.floor(size + 1e-6))  # whole shares
    inputs.update(size=size, cuts=cuts, unowned=unowned, adds=_fence_adds(prior, target),
                  leaving={n: p for n, p in sorted(prior.items()) if p * held < 0 and n not in live})
    return inputs, keep


def _sent_records(journal: dict) -> int:
    """How many sent orders ``journal['fill_book']`` records (its split outbox and pending ids)."""
    fb = journal.get('fill_book') or {}
    return len(fb.get('split_outbox') or ()) + len(fb.get('pending') or {})


def _save_on_abort(execute: bool, journal: dict, fn):
    """Run ``fn()`` and, if it aborts after recording any sent order in ``journal['fill_book']``, save ``journal`` before
    re-raising so no sent order is lost from ``state.json`` or ``fill_splits.jsonl``."""
    before = _sent_records(journal)
    try:
        return fn()
    except BaseException:
        if execute and _sent_records(journal) > before:
            _save(journal)
        raise


def _crypto_failed(journal: dict, before: dict, utc: datetime, run_id: str, execute: bool, e: Exception) -> dict:
    """A crypto session that raised (a venue read, a missing baseline, a bug; #3032) fails closed for crypto only. The
    journal goes back to how it stood before the attempt, unless the attempt recorded a sent order or settled a pending
    one (``_save_on_abort`` saved that state, and it stands); then the attempt and its reason are recorded, so ``crypto_due`` retries after CRYPTO_RETRY, the
    missed-session alert stays armed (no executed run) and the equity sessions run this minute."""
    if _sent_records(journal) == _sent_records(before):
        journal.clear()
        journal.update(before)
    journal['crypto_attempt'] = utc.isoformat()
    error = failure_text(e)
    journal['crypto_failure'] = {'at': utc.isoformat(), 'error': error}  # served until a crypto session executes (#3039)
    log.exception('crypto session %s failed (%s): retried after %s; the equity sessions go on', run_id, error, CRYPTO_RETRY)
    if execute:
        _save(journal)
    return {'status': 'crypto_failed', 'id': run_id, 'error': error}


def run(execute: bool | None = None, session: str | None = None, now: datetime | None = None) -> dict:
    if safety.staging():  # STAGING=1: no session, stop, cancel or AI-ideas order, whatever LAB_LIVE_EXECUTE says
        return safety.skipped('live.run')
    with _defer_sigterm():
        execute = os.environ.get('LAB_LIVE_EXECUTE') == '1' if execute is None else execute
        api = Alpaca()
        now = now or datetime.now(timezone.utc)
        journal = _journal()
        fence = restore_fence()  # read on every run: entries wait while it stands; exits, stops and cancels do not
        if not api.configured:
            return {'status': 'not_configured', 'detail': 'set ALPACA_STRATEGY_KEY / ALPACA_STRATEGY_SECRET'}
        capi = crypto_api(api)  # the crypto venue (ADR 0010): Alpaca itself unless CRYPTO_VENUE says otherwise
        cancelled = cancel_stale(api, now) if execute else []
        cancel_error = None
        if capi is not api and execute and capi.configured:
            try:
                cancelled += cancel_stale(capi, now)
            except Exception as e:  # the crypto venue's failure stays its own (#3032): the Alpaca sessions go on
                cancel_error = failure_text(e)
                log.warning('crypto venue stale-order cancel failed (%s); the next minute retries', cancel_error)
        try:
            stops = check_intraday_stops(capi if capi.configured else api, journal, now, execute)
        except Exception as e:  # a data hiccup must not block the sessions; the next minute retries
            stops = [{'error': f'{type(e).__name__}: {e}'[:200]}]
        report = _run(api, journal, now, execute, session, fence)
        extra: dict[str, Any] = {k: v for k, v in (('cancelled', cancelled), ('stops', stops), ('crypto_cancel_error', cancel_error)) if v}
        if fence and 'restore_fence' not in report:  # every run says it is fenced, not only the sessions that withheld
            extra['restore_fence'] = _fence_block(fence)
        return {**report, **extra} if extra else report


def _run(api: Alpaca, journal: dict, now: datetime, execute: bool, session: str | None, fence: dict | None = None) -> dict:
    utc = now.astimezone(timezone.utc)
    crypto_error = None
    if session == 'crypto' or (session is None and crypto_due(journal, utc)):
        run_id = f'{utc.date().isoformat()}-crypto'
        if any(r['id'] == run_id and r.get('executed') for r in journal['runs']):
            return {'status': 'already_ran', 'id': run_id}
        before = copy.deepcopy(journal)
        try:
            report = _crypto_session(api, journal, utc, run_id, execute, fence)
        except Exception as e:  # fails closed for crypto only (#3032): the equity sessions below still run
            report = _crypto_failed(journal, before, utc, run_id, execute, e)
            if session == 'crypto':
                return report
            crypto_error = report['error']
        else:
            if report.get('status') not in ('idle', 'not_configured', 'alpaca_crypto_held', 'venue_crypto_held'):
                if any(v.get('skipped') == 'stale_data' for v in report['sleeves'].values()):
                    report['executed'] = False  # retry after CRYPTO_RETRY rather than lose the day
                journal['crypto_attempt'] = utc.isoformat()
                journal['runs'] = (journal['runs'] + [report])[-200:]
                journal['last'] = report
                if execute:
                    _save(journal)
                return report
            if session == 'crypto':
                return report
    report = _run_equities(api, journal, now, execute, session, fence)
    return {**report, 'crypto_error': crypto_error} if crypto_error else report


def _crypto_session(api: Alpaca, journal: dict, utc: datetime, run_id: str, execute: bool, fence: dict | None) -> dict:
    """The crypto session's report: refused while another venue still holds crypto, ``not_configured`` without the
    venue's keys, else ``_plan_crypto``'s plan."""
    capi = crypto_api(api)
    venue_check = venue_crypto_check(journal, utc) if capi is api else None  # the rollback guard's reads, reported
    held_elsewhere = alpaca_crypto_held(api) if capi is not api else venue_crypto_held(journal, utc, venue_check)
    if held_elsewhere:  # the switch runbook flattens the old venue first: never a sleeve on both (risk reviews of #1404, #1405)
        journal['crypto_attempt'] = utc.isoformat()
        other = 'Alpaca' if capi is not api else 'the demo venue'
        unreadable = math.isinf(held_elsewhere)
        log.error('crypto session not run: CRYPTO_VENUE=%s but %s %s; flatten it first (python -m lab.trading.switch_crypto_venue '
                  'flatten, or by hand on the venue)', CRYPTO_VENUE, other,
                  'is unreadable (its crypto counts as held)' if unreadable else f'still holds ${held_elsewhere:.0f} of crypto')
        if execute:
            _save(journal)
        report: dict[str, Any] = {'status': 'alpaca_crypto_held' if capi is not api else 'venue_crypto_held', 'id': run_id,
                  'held_usd': None if unreadable else round(held_elsewhere, 2), 'unreadable': unreadable,
                  'detail': f'flatten the crypto positions on {other} before the crypto session runs on {CRYPTO_VENUE}'}
        if venue_check:
            report['venue_check'] = venue_check
    elif not capi.configured:  # the crypto venue's keys are missing (CRYPTO_VENUE): an attempt, retried after
        journal['crypto_attempt'] = utc.isoformat()  # CRYPTO_RETRY and alerted as a missed session; equities go on
        log.warning('crypto session not run: %s venue not configured (%s)', CRYPTO_VENUE, crypto_api_detail())
        if execute:
            _save(journal)
        report = {'status': 'not_configured', 'id': run_id, 'detail': crypto_api_detail()}
    else:
        baseline = _venue_baseline(capi, journal, utc) if execute else None  # #3022: before anything reads the account
        report = _save_on_abort(execute, journal, lambda: _plan_crypto(capi, journal, utc, run_id, execute, fence=fence))
        if baseline:
            report['venue_baseline'] = baseline
        if venue_check and any(c['status'] != 'skipped' for c in venue_check.values()):
            report['venue_check'] = venue_check  # what the rollback guard read (status page, digest), when it read
    return report


def _run_equities(api: Alpaca, journal: dict, now: datetime, execute: bool, session: str | None, fence: dict | None) -> dict:
    """The Alpaca equity sessions (open, close, a late open, the reconciler) due at ``now``, or ``idle``."""
    local_day = now.astimezone(NY).date()
    day = local_day.isoformat()
    calendar = api.get(f'/v2/calendar?start={(local_day - timedelta(days=10)).isoformat()}&end={day}')
    today = calendar[-1] if calendar and calendar[-1]['date'] == day else None
    if today is None:
        return {'status': 'market_closed'}
    previous_session = pd.Timestamp(calendar[-2]['date']) if len(calendar) > 1 else None
    session = session or due_session(now, today)
    opened = any(r['id'] == f'{day}-open' and r.get('executed') for r in journal['runs'])
    late = session is None and execute and not opened and in_reconcile_window(now, today)
    if late:
        # The open session was missed (deploy, outage, or an error in every minute of its window). Its
        # signals come from completed bars, so it runs late rather than losing the day and the reconciler.
        session = 'open'
    if session is None:
        if in_reconcile_window(now, today) and opened:
            last = journal.get('reconcile_at')
            if not last or now - datetime.fromisoformat(last) >= RECONCILE_EVERY:
                report = _save_on_abort(execute, journal, lambda: reconcile(api, journal, now, day, execute, fence=fence))
                if execute:
                    kept = reconcile_history(journal.get('reconcile_runs'), report)  # display only: never runs or last
                    if kept is not None:
                        journal['reconcile_runs'] = kept
                    if (flagged := reconcile_flagged(report)) is not None:  # #2682: a withhold or a missing stop alone
                        journal['reconcile_flagged'] = flagged
                    _save(journal)
                return report
        if execute and not opened and in_bell_stop_window(now, today):  # #2399: no 30-minute blind spot after the bell
            last = journal.get('bell_stops_at')
            if not last or now - datetime.fromisoformat(last) >= RECONCILE_EVERY:
                report = _save_on_abort(execute, journal, lambda: reconcile(api, journal, now, day, execute, fence=fence,
                                                                            exits_only=True))
                _save(journal)
                return report
        return {'status': 'idle'}
    run_id = f'{day}-{session}'
    if any(r['id'] == run_id and r.get('executed') for r in journal['runs']):
        return {'status': 'already_ran', 'id': run_id}

    report = _save_on_abort(execute, journal, lambda: _plan(api, journal, session, day, previous_session, now, run_id, execute, fence=fence))
    if late:
        report['late'] = True
    journal['runs'] = (journal['runs'] + [report])[-200:]
    journal['last'] = report
    if execute:
        _save(journal)
    return report


def _plan(api: Alpaca, journal: dict, session: str, day: str, previous_session, now: datetime,
          run_id: str, execute: bool, fence: dict | None = None) -> dict:
    """Targets, per-symbol reasoning and orders for one session; submits only if execute. With the restore
    ``fence`` (#373) the targets are planned the same way, but an order that opens or adds to a position is withheld
    (``report['restore_fence']['withheld']``), never sent; the exit netted into it goes out on its own, sized from the
    account's position and the journal (``_fence_exit``). When a sleeve opens or adds inside an order that is in line
    or reduces, the larger reduction goes out (``_fence_replace``, #446)."""
    *_, execution, tif = SESSIONS[session]
    sleeves = passing()
    account = api.get('/v2/account')
    equity = float(account['equity'])
    fence, loss = _breaker(fence, account, day)  # the daily-loss breaker: reductions only past the limit
    ctx = _checks_ctx(execute, fence, loss, journal,  # the order receipts (order_checks): read here, never read to send
                      path='preview' if run_id.startswith('preview') else 'session')
    # Only US equities/ETFs are managed here (OPG/CLS orders); crypto positions are left alone.
    rows, snapshot = _read_positions(api)
    positions = {p['symbol']: _signed_qty(p) for p in rows
                 if p.get('asset_class', 'us_equity') == 'us_equity'}

    report: dict[str, Any] = {'id': run_id, 'at': now.isoformat(), 'session': session, 'equity': equity, 'daily_loss': loss,
              'executed': bool(execute), 'sleeves': {}, 'orders': [], 'allocation': allocation_view(sleeves)}
    if fence:
        report['restore_fence'] = _fence_block(fence)
    recon = _fill_sync(api, journal, 'shares', positions, None, now.isoformat()) if execute else None
    start = _fence_prior(journal, fence, copy.deepcopy(journal['sleeves'])) if fence else None  # before any sleeve changes
    live_names = {e.name for e in sleeves} | {AI_SLEEVE, TREASURY, TOKENIZED_GAP_SLEEVE, RATINGS_SLEEVE}  # the treasury leaves on its own (refresh_treasury)
    journal['sleeves'] = {k: v for k, v in journal['sleeves'].items() if k in live_names}  # retired sleeves exit
    prior: dict[str, Any] = _trace_prior(journal, 'shares') if execute else {}  # decision trace only: read, never used to size
    holds: dict[str, dict[str, int]] = {}
    for exp in sleeves:
        if EXECUTION[exp.strategy] != execution or is_crypto(exp):
            continue
        if _paused(journal, exp, report):
            continue
        capital = equity * exp.allocation
        prices = data.panel(list(dict.fromkeys(exp.universe + exp.signal_symbols)), refresh=True)
        loaded = prices['close']  # the frame data.panel returned: names the loads behind the marks (#778, display only)
        snaps = None  # the close session's overlay, also kept for the marks' receipt (#778, display only)
        if session == 'close':
            snaps = api.snapshots(exp.universe)
            prices = _with_today(prices, snaps, pd.Timestamp(day))
        else:  # decide on completed bars only
            prices = {k: v.loc[:pd.Timestamp(day) - pd.Timedelta(days=1)] for k, v in prices.items()}
        stale = stale_symbols(prices['close'][exp.universe], previous_session if session == 'open' else pd.Timestamp(day))
        if stale:  # never trade on a signal built from missing bars; the next session retries
            report['sleeves'][exp.name] = {'skipped': 'stale_data', 'symbols': stale}
            if execute:
                _fill_skip(journal, exp, run_id, now.isoformat(), capital, stale, session)
            continue
        last = prices['close'].ffill().iloc[-1]
        basis = _marks_basis(journal, exp, session, prices['close'], last, snaps, loaded) if execute else None  # #778
        nav, peak = track_sleeve(journal['sleeves'].get(exp.name), last)
        if execute:  # OD6: recorded beside the model NAV; read by nothing here (lab.accounting.short_costs)
            _short_costs(journal, exp.name, journal['sleeves'].get(exp.name), nav, prices['close'].index[-1], now.isoformat())
        killed = _killed(journal, exp, nav, peak, now.isoformat())
        fill = _fill_value(journal, exp, 'shares', last, capital, run_id, now.isoformat(), nav, peak, recon, positions,
                           str(prices['close'].index[-1].date()), killed, session, basis) if execute else None
        if killed:
            report['sleeves'][exp.name] = {'skipped': 'killed', 'tier': exp.tier, **journal['killed'][exp.name], **(fill or {})}
            continue
        weights = sleeve_targets(exp, prices)
        shares = {s: whole_shares(capital * w / float(last[s])) for s, w in weights.items() if last.get(s, 0) > 0}
        previous = journal['sleeves'].get(exp.name, {}).get('shares', {})
        # Skip tiny rebalances unless a position is being closed.
        for s in set(previous) | set(shares):
            new, old = shares.get(s, 0), previous.get(s, 0)
            if new and old and abs(new - old) * float(last[s]) < MIN_TRADE_FRACTION * capital:
                holds.setdefault(exp.name, {})[s] = new
                shares[s] = old
        journal['sleeves'][exp.name] = {'shares': {s: q for s, q in shares.items() if q}, 'weights': weights,
                                        'capital': capital, 'updated': now.isoformat(), 'nav': nav, 'peak': peak,
                                        'marks': {s: float(last[s]) for s in shares if pd.notna(last.get(s))}}
        report['sleeves'][exp.name] = {'weights': weights, 'shares': shares, 'capital': capital, 'tier': exp.tier,
                                       'allocation': exp.allocation, 'nav': nav, 'drawdown': nav / peak - 1,
                                       **_explain_fields(exp, prices), 'data_through': str(prices['close'].index[-1].date()),
                                       **(fill or {'nav_basis': 'model'})}

    if session == 'open':
        try:  # an AI-sleeve failure must never cost the validated sleeves their open
            report['ai_ideas'] = refresh_ai_sleeve(api, journal, equity, now, fence=fence)
        except Exception as e:
            report['ai_ideas'] = {'error': f'{type(e).__name__}: {e}'[:160]}
        if execute:  # before the sleeve plans, so a kill this valuation latches holds it flat this session (#2405)
            report['tokenized_gap_book'] = _guarded_tokenized_gap_book(api, journal, equity, now, run_id, recon, positions)
        try:
            report['tokenized_gap'] = refresh_tokenized_gap_sleeve(api, journal, equity, now, fence=fence,
                                                                    positions=positions)
        except Exception as e:
            report['tokenized_gap'] = {'error': f'{type(e).__name__}: {e}'[:160]}
        if execute:  # as the tokenized-gap book: a kill this valuation latches holds the sleeve flat this session
            report['ai_ratings_book'] = _guarded_book(api, journal, RATINGS_BOOK, equity, now, run_id, recon, positions)
        try:  # a ratings failure keeps the sleeve's last targets and never costs the other sleeves their open
            report['ai_ratings'] = refresh_ratings_sleeve(api, journal, equity, now, day, previous_session, fence=fence,
                                                          cash=_free_cash(account, rows),
                                                          committed=ratings_committed(journal, rows, equity, sleeves))
        except Exception as e:
            log.exception('ai-ratings: refresh failed; the last targets are kept')
            report['ai_ratings'] = {'error': f'{type(e).__name__}: {e}'[:160]}
        if treasury_on() or TREASURY in journal['sleeves']:
            try:  # like the AI sleeve: a failed sweep keeps its last target and never costs the sleeves their open
                report['treasury'] = refresh_treasury(journal, sleeves, equity, day, now, held=positions.get(TREASURY_SYMBOL, 0),
                                                      cash=_free_cash(account, rows))
            except Exception as e:
                report['treasury'] = {'error': f'{type(e).__name__}: {e}'[:160]}
    desired = net_shares(journal)
    refused = check_shorts(api, desired, positions)
    for s, reason in refused.items():  # no short is opened or enlarged on a name we cannot borrow cleanly
        _keep_held_short(journal, report, s, positions, reason)
    if refused:
        report['shorts_skipped'] = refused
        desired = net_shares(journal)
    limited = short_limit_withholds(journal, desired, positions, rows, equity, day)  # ADR 0019, before the ceiling
    for s, why in limited.items():  # withheld whole, never trimmed: the sleeves keep the short the account holds
        _keep_held_short(journal, report, s, positions, f"short_limit: {why['reason']}")
    if limited:
        report['short_limit'] = limited
        desired = net_shares(journal)
    bell = _bell_working(api, journal, day)  # #2399: a bell-pass exit still working gets no second order
    for s in sorted(set(desired) | set(positions)):
        if s in bell:
            report.setdefault('skipped', {})[s] = bell[s]
            continue
        held, want = positions.get(s, 0), desired.get(s, 0)
        note = None
        if held * want < 0:  # Alpaca rejects an order that flips a position's side: go flat first
            want, note = 0, ('closes the long first; the short opens at the next session' if held > 0 else
                             'covers the short first; the long opens at the next session')
        delta = want - held
        exit_inputs = None  # set only for a fenced order's exit leg
        if fence and start is not None:  # the restore fence: opens and adds wait, reductions go out, adds never take an exit's shares
            exit_inputs = _fence_replace(journal, fence, start, 'shares', s, held, _fence_planned(held, want), minimum=1)
            if exit_inputs is None:  # the plan's order (none when in line) goes out: the sleeves hold their targets
                _fence_keep(journal, fence, 'shares', s)
        if abs(delta) < 1 and exit_inputs is None:
            continue
        order = {'symbol': s, 'qty': str(int(abs(delta))), 'side': 'buy' if delta > 0 else 'sell',
                 'type': 'market', 'time_in_force': tif, 'client_order_id': f'lab-{run_id}-{s}'}
        if want < 0 or held < 0:
            order['position_effect'] = ('sell_short' if delta < 0 else 'buy_to_cover')  # report only, not sent
        if note:
            order['note'] = note
        if exit_inputs is not None:  # the plan's order is withheld and the exit goes out in its place (_fence_replace)
            netted, netted_want = order if abs(delta) >= 1 else _fence_in_line(s), want
            if exit_inputs['size'] >= 1:  # the exit goes out, as develop would send it: toward zero, never across
                want = held - math.copysign(exit_inputs['size'], held)
                delta = want - held
                order = {'symbol': s, 'qty': str(int(abs(delta))), 'side': 'buy' if delta > 0 else 'sell',
                         'type': 'market', 'time_in_force': tif, 'client_order_id': f'lab-{run_id}-{s}'}
                if held < 0:
                    order['position_effect'] = 'buy_to_cover'  # report only, not sent
            else:
                order = netted
            _withhold(report, netted, held, netted_want,
                      {'side': order['side'], 'qty': order['qty'], 'sleeves': exit_inputs['cuts'],
                       'unowned': exit_inputs['unowned']} if order is not netted else None, exit_inputs['adds'], ctx=ctx)
            if order is netted:
                continue
        if execute:  # a failed symbol must not block the rest
            capture = {'path': 'equity_session',  # the split record only (fill_splits.jsonl); never read to size or send
                       'planner': _planner_capture(snapshot, rows=rows, match=lambda p, s=s: (
                           p.get('asset_class', 'us_equity') == 'us_equity' and p['symbol'] == s),
                           Q=held, desired=desired.get(s, 0), want=want, delta=delta, size=abs(delta))}
            if exit_inputs is not None:  # the exit leg's split: attribution only, the order above is final
                capture['inputs'] = exit_inputs
            frac = (_fence_split(journal, 'shares', s, held, abs(delta), exit_inputs) if exit_inputs is not None else
                    _fill_split(journal, s, 'shares', order['side'], abs(delta), capture=capture))
            _annotate(capture, journal, 'shares', s, frac, side=order['side'], held=held, fence=fence)  # the record's decision price and exit evidence (#529)
            _send(api, journal, order, 'shares', now.isoformat(), frac,
                  clean={k: v for k, v in order.items() if k not in ('note', 'position_effect')}, capture=capture, ctx=ctx)
        else:  # planned under LAB_LIVE_EXECUTE=0: the receipt records the switch as the rung that held it
            order['checks'] = order_checks(order, 'shares', withheld_by=None if ctx['path'] == 'preview' else 'switch', **ctx)
        report['orders'].append(order)
    if fence:
        _fence_prune(journal, fence, 'shares', set(desired) | set(positions))
    if fence and report['restore_fence']['withheld'] and execute:
        log.warning('%s: %s session withheld %s', _fence_name(report), session, _order_text(report['restore_fence']['withheld']))

    if execute:  # after every order is sent; a trace failure is logged and changes nothing above
        _trace(journal, lambda: decision_trace.session_records(
            kind='shares', session=session, run_id=run_id, at=now.isoformat(), equity=equity, report=report, journal=journal,
            prior=prior, sleeves=_trace_sleeves(sleeves), positions=positions, desired=net_shares(journal),
            planned=[e.name for e in sleeves if EXECUTION[e.strategy] == execution and not is_crypto(e)],
            holds=holds, execution=execution, tif=tif, min_trade=MIN_TRADE_FRACTION), report['orders'], now.isoformat())
    return report


def whole_shares(x: float) -> int:
    """Shares for a dollar target, rounded toward zero (a short never exceeds its target)."""
    return int(math.copysign(math.floor(abs(x)), x))


AI_SLEEVE = 'ai-ideas'
AI_ALLOCATION = 0.05      # of account equity; user decision 2026-09-25 (unproven, labelled, paper)
AI_MAX_IDEA_SHARE = 0.40  # of the sleeve per idea
AI_KILL_DRAWDOWN = -0.15
# Owner 2026-10-25 ("make sure we are not vetoing everything to the point we are not trading"; ADR 0029): an idea the
# analyst's own risk check vetoes still trades, at this share of its size and of the per-idea cap, inside the same
# budget, stops and kill, so the veto is measured on fills instead of only on snapshots.
AI_VETO_SIZE = 0.25
# A repost extends an idea, within bounds (#1974): its stop never widens beyond the first post's stop_pct, and its
# horizon never runs past AI_MAX_LIFE x the first post's horizon_days from entry (two five-day horizons: a still-valid
# idea runs one more horizon, but the model cannot keep an idea, or a widened stop, alive by reposting it daily).
AI_MAX_LIFE = 2
LEGACY_IDEA_KEY = re.compile(r'^\d{4}-\d{2}-\d{2}:')  # open ideas were keyed "<post date>:<id>" before ids alone
# The backtests' stressed equity costs, per side on traded notional: the ETF experiments use
# stress_cost_bps = 8 and the single-stock experiments 10 (lab/experiments/*.toml). Shorts also pay
# the stressed borrow rate (registry.BORROW) for the days held, as the backtests charge it.
AI_COST_BPS = {'etf': 8.0, 'stock': 10.0}
DONE_ORDER = {'filled', 'canceled', 'expired', 'rejected', 'replaced', 'done_for_day', 'stopped', 'suspended'}


def _ts(value) -> datetime:
    """Alpaca stamps carry nanoseconds and a Z; journal stamps are isoformat. UTC, whole seconds."""
    t = pd.Timestamp(value)
    t = t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')
    return t.floor('s').to_pydatetime()


AI_BENCHMARK = 'SPY'


def _bell_working(api, journal: dict, day: str) -> dict[str, str]:
    """``{symbol: why}`` for today's bell-pass stop exits (``journal['bell_orders']``) whose order is still working at
    the broker (a halt or a limit-up/limit-down pause), so the session sends no second order in that name: both
    filling would flip +10 to -10, a short past ``check_shorts`` and the ADR 0019 limits. An order list that cannot
    be read holds every one of them (fails closed). Today's none: {} and no read."""
    sent = journal.get('bell_orders')
    symbols = sent.get('symbols') if isinstance(sent, dict) and sent.get('day') == day else None
    if not symbols:
        return {}
    try:
        rows = api.get('/v2/orders?status=open&limit=200') or []
        working = {o.get('symbol') for o in rows if str(o.get('client_order_id') or '').startswith(f'lab-rec-{day}-')}
    except Exception as e:  # noqa: BLE001 - unknown is working: never a second order on a name an exit may still hold
        return {s: f'bell-pass exit order state unreadable ({type(e).__name__}): held this session' for s in symbols}
    return {s: 'a bell-pass stop exit is still working: no second order this session' for s in symbols if s in working}


def in_bell_stop_window(now: datetime, calendar_day: dict) -> bool:
    """From the bell until the open session's window opens (09:30 to 10:00 ET on a full day): the stops are checked
    there exit-only (``reconcile(..., exits_only=True)``, #2399); entries keep the open session's timing."""
    local = now.astimezone(NY)
    hh, mm = map(int, calendar_day['open'].split(':'))
    bell = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return bell <= local < bell - timedelta(minutes=SESSIONS['open'][1])


def in_reconcile_window(now: datetime, calendar_day: dict) -> bool:
    """Regular hours after the open session and until 15 minutes before the close."""
    local = now.astimezone(NY)
    at = lambda hhmm, delta: local.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:5]), second=0, microsecond=0) + delta
    return at(calendar_day['open'], timedelta(minutes=1 - SESSIONS['open'][2])) <= local <= at(calendar_day['close'], -timedelta(minutes=15))


def reconcile(api, journal: dict, now: datetime, day: str, execute: bool, fence: dict | None = None,
              exits_only: bool = False) -> dict:
    """Bring equity positions to the sleeves' targets when a session order expired, was rejected or
    only partly filled: market day orders, at most RECONCILE_ATTEMPTS per symbol per day, never
    while an order for the symbol is working, and a position is never flipped through zero here. While the restore
    ``fence`` stands (#373) an order that opens or adds to a position is withheld without spending an attempt; the
    exit netted into it goes out on its own (``_fence_exit``), with attempts counted at that target. So does an exit
    that a sleeve's open or add nets into an order that is in line or reduces less (``_fence_replace``, #446).

    ``exits_only`` (#2399, from the bell until the open session, ``in_bell_stop_window``): the per-position stops
    only. The AI ideas' stops (``ai_stop_exits``: no idea is booked, extended or re-sized), the tokenized-gap and
    ratings stops are checked, and an order goes out only for a symbol a stop fired on this pass, only toward zero
    and never across it. Nothing else is reconciled before the open session."""
    journal['bell_stops_at' if exits_only else 'reconcile_at'] = now.isoformat()
    tries = journal.setdefault('reconcile_tries', {})
    if tries.get('day') != day:
        tries.clear()
        tries['day'] = day
    try:
        account = api.get('/v2/account')
    except Exception as e:  # noqa: BLE001 - as before this read: a failed account read costs the AI refresh (and now the breaker's reading), never the pass
        account = {'error': f'{type(e).__name__}: {e}'[:160]}
    fence, loss = _breaker(fence, account, day)  # the daily-loss breaker: a reconcile pass retries no add past the limit
    ctx = _checks_ctx(execute, fence, loss, journal, path='reconcile')  # the order receipts, never read to send
    rows, snapshot = _read_positions(api)
    positions = {p['symbol']: _signed_qty(p) for p in rows if p.get('asset_class', 'us_equity') == 'us_equity'}
    working = {o['symbol'] for o in api.get('/v2/orders?status=open&limit=200')}
    if execute:
        _fill_sync(api, journal, 'shares', positions, None, now.isoformat())
    start = _fence_prior(journal, fence, copy.deepcopy(journal['sleeves'])) if fence else None  # before the AI exits
    try:
        ai = (ai_stop_exits(api, journal, now) if exits_only
              else refresh_ai_sleeve(api, journal, float(account['equity']), now, fence=fence))
    except Exception as e:
        ai = {'error': f'{type(e).__name__}: {e}'[:160]}
    exits = set(ai.get('exits_now') or [])  # an AI exit signalled this run is a new target with fresh tries
    try:  # before the targets are netted, so a stop through drops the name from them this pass (#2405)
        tg_stops = check_tokenized_gap_stops(api, journal, now)
    except Exception as e:
        log.exception('tokenized-gap stops: check failed')
        tg_stops = {'as_of': now.isoformat(), 'fired': [], 'error': f'{type(e).__name__}: {e}'[:160]}
    exits |= {f['symbol'] for f in tg_stops.get('fired') or []}  # a stop exit gets fresh tries, as an AI exit does
    try:  # the ratings sleeve's -20% per-name stops, the same way (ADR 0038)
        rt_stops = check_ratings_stops(api, journal, now)
    except Exception as e:
        log.exception('ai-ratings stops: check failed')
        rt_stops = {'as_of': now.isoformat(), 'fired': [], 'error': f'{type(e).__name__}: {e}'[:160]}
    exits |= {f['symbol'] for f in rt_stops.get('fired') or []}
    if not exits_only and not treasury_on() and TREASURY in journal['sleeves'] and TREASURY_SYMBOL not in working:
        updated = (journal['sleeves'].get(TREASURY) or {}).get('updated')
        updated_day = _ts(updated).astimezone(NY).strftime('%Y-%m-%d') if updated else ''
        if updated_day != day and abs(positions.get(TREASURY_SYMBOL, 0) - net_shares(journal).get(TREASURY_SYMBOL, 0)) < 1:
            try:
                refresh_treasury(journal, passing(), float(account.get('equity') or 0), day, now,
                                 held=positions.get(TREASURY_SYMBOL, 0), cash=_free_cash(account, rows))
            except Exception as e:
                log.warning('treasury reconcile wind-down skipped: %s', e)
    desired = net_shares(journal)
    refused = check_shorts(api, desired, positions)
    limited = short_limit_withholds(journal, {s: q for s, q in desired.items() if s not in refused}, positions, rows,
                                    account.get('equity'), day)  # ADR 0019, before the ceiling; a refused name sends nothing
    kind = 'bell-stops' if exits_only else 'reconcile'
    report: dict[str, Any] = {'id': f'{day}-{kind}-{now.astimezone(NY):%H%M}', 'at': now.isoformat(), 'session': 'reconcile',
              'executed': bool(execute), 'orders': [], 'skipped': {}, 'ai_ideas': ai, 'daily_loss': loss,
              'tokenized_gap_stops': tg_stops, 'ai_ratings_stops': rt_stops}
    if limited:
        report['short_limit'] = limited
    if fence:
        report['restore_fence'] = _fence_block(fence)
    for sym in sorted(set(desired) | set(positions)):
        held, want = positions.get(sym, 0), desired.get(sym, 0)
        if held * want < 0:
            want = 0  # flat first; the next session opens the other side
        if exits_only and (sym not in exits or abs(want) >= abs(held)):
            continue  # before the open session only a stop's exit goes out, and only toward zero
        delta = want - held
        in_line = abs(delta) < 1
        exit_inputs = None  # set only for a fenced order's exit leg
        if fence and start is not None and (in_line or sym not in working):  # the restore fence: opens and adds wait (_fence_replace)
            exit_inputs = _fence_replace(journal, fence, start, 'shares', sym, held, _fence_planned(held, want), minimum=1)
        if (in_line and exit_inputs is None) or sym in working:  # a working order: the hold record waits with it
            if fence and in_line and exit_inputs is None:  # in line: the sleeves hold their targets, as develop assumes
                _fence_keep(journal, fence, 'shares', sym)
            continue
        if exit_inputs is not None:  # the plan's order is withheld and the exit goes out in its place
            size = exit_inputs['size']
            leg = -math.copysign(size, held)  # the exit's delta: toward zero, never across
            _withhold(report, _fence_in_line(sym) if in_line else
                      {'symbol': sym, 'qty': str(int(abs(delta))), 'side': 'buy' if delta > 0 else 'sell',
                       'type': 'market', 'time_in_force': 'day'}, held, want,
                      {'side': 'buy' if leg > 0 else 'sell', 'qty': str(int(abs(leg))), 'sleeves': exit_inputs['cuts'],
                       'unowned': exit_inputs['unowned']} if size >= 1 else None, exit_inputs['adds'], ctx=ctx)
            if size < 1:
                continue
            want = held + leg  # the exit goes out; its tries are counted at this target
            delta = want - held
        if sym in refused and want < min(held, 0):
            report['skipped'][sym] = refused[sym]
            continue
        if sym in limited and want < min(held, 0):  # withheld whole, never trimmed; no attempt is spent
            report['skipped'][sym] = f"short_limit: {limited[sym]['reason']}"
            continue
        # Attempts count per target: a new target (an AI stop/target exit, a sleeve change) gets its own tries
        # and keeps them until the position gets there, instead of inheriting the ones spent on the old target
        # (a one-run bypass lost the exit whenever that run's order was working, rejected or expired).
        # ``seq`` advances with them, so the decision trace id changes too (#177): a retry at the same target
        # still joins its trace, but a target that changes during the day gets its own.
        t = tries.get(sym)
        t = t if isinstance(t, dict) else {'want': want, 'n': int(t or 0), 'seq': 0}  # older journals stored a bare count
        if t.get('want') != want or sym in exits:
            t = {'want': want, 'n': 0, 'seq': int(t.get('seq') or 0) + 1}
        tries[sym] = t
        if t['n'] >= RECONCILE_ATTEMPTS:
            report['skipped'][sym] = f'gave up after {RECONCILE_ATTEMPTS} attempts today'
            continue
        t['n'] += 1
        order = {'symbol': sym, 'qty': str(int(abs(delta))), 'side': 'buy' if delta > 0 else 'sell', 'type': 'market',
                 'time_in_force': 'day', 'client_order_id': f'lab-rec-{day}-{now.astimezone(NY):%H%M}-{sym}'}
        if delta < 0 and want < 0:  # opens or grows a short: not a reduction at the ceiling, as in the session
            order['position_effect'] = 'sell_short'  # report only, not sent
        elif delta > 0 and held < 0:  # covers a short toward zero (want is 0 at worst, never across): a reduction, as in the session
            order['position_effect'] = 'buy_to_cover'  # report only, not sent
        if execute:
            capture = {'path': 'reconcile',  # the split record only (fill_splits.jsonl); never read to size or send
                       'planner': _planner_capture(snapshot, rows=rows, match=lambda p, s=sym: (
                           p.get('asset_class', 'us_equity') == 'us_equity' and p['symbol'] == s),
                           Q=held, desired=desired.get(sym, 0), want=want, delta=delta, size=abs(delta))}
            if exit_inputs is not None:  # the exit leg's split: attribution only, the order above is final
                capture['inputs'] = exit_inputs
            frac = (_fence_split(journal, 'shares', sym, held, abs(delta), exit_inputs) if exit_inputs is not None else
                    _fill_split(journal, sym, 'shares', order['side'], abs(delta), capture=capture))
            _annotate(capture, journal, 'shares', sym, frac, side=order['side'], held=held, fence=fence)  # the record's decision price and exit evidence (#529)
            _send(api, journal, order, 'shares', now.isoformat(), frac,
                  clean={k: v for k, v in order.items() if k != 'position_effect'} if 'position_effect' in order else None,
                  capture=capture, ctx=ctx)
        else:  # planned under LAB_LIVE_EXECUTE=0: the receipt records the switch as the rung that held it
            order['checks'] = order_checks(order, 'shares', withheld_by=None if ctx['path'] == 'preview' else 'switch', **ctx)
        if fence and exit_inputs is None:  # it went out as planned: the sleeves hold their targets, as develop assumes
            _fence_keep(journal, fence, 'shares', sym)
        if exits_only and execute:  # the open session looks for these before it sends in the name (_bell_working)
            bell = journal.get('bell_orders') if (journal.get('bell_orders') or {}).get('day') == day else None
            journal['bell_orders'] = {'day': day, 'symbols': sorted({*((bell or {}).get('symbols') or []), sym})}
        report['orders'].append(order)
    if fence:
        _fence_prune(journal, fence, 'shares', set(desired) | set(positions))
    if fence and report['restore_fence']['withheld'] and execute:
        log.warning('%s: reconcile withheld %s', _fence_name(report), _order_text(report['restore_fence']['withheld']))
    if not report['orders']:
        report['status'] = 'fenced' if fence and report['restore_fence']['withheld'] else 'in_line'
    elif execute:
        _trace(journal, lambda: decision_trace.reconcile_records(report=report, at=now.isoformat(), positions=positions,
                                                                  desired=desired, tries=tries, attempts=RECONCILE_ATTEMPTS),
               report['orders'], now.isoformat())
    return report


def net_shares(journal: dict) -> dict[str, float]:
    """Account-level share target per symbol: the signed sum over sleeves."""
    desired: dict[str, float] = {}
    for sleeve in journal['sleeves'].values():
        for s, q in sleeve.get('shares', {}).items():
            desired[s] = desired.get(s, 0) + q
    return desired


def check_shorts(api, desired: dict[str, float], positions: dict[str, float]) -> dict[str, str]:
    """Symbols whose target opens or enlarges a short but that Alpaca does not report as
    shortable and easy to borrow (``/v2/assets/{symbol}``, one call per symbol per session).
    Returns {symbol: reason}. Covering an existing short never needs a check."""
    refused, cache = {}, {}
    for s, want in desired.items():
        if want >= 0 or want >= min(positions.get(s, 0), 0):
            continue
        if s not in cache:
            try:
                cache[s] = api.get(f'/v2/assets/{s}')
            except Exception as e:
                cache[s] = {'error': f'{type(e).__name__}: {e}'[:120]}
        asset = cache[s]
        if asset.get('error'):
            refused[s] = f"asset lookup failed ({asset['error']})"
        elif not asset.get('shortable'):
            refused[s] = 'not shortable at Alpaca'
        elif not asset.get('easy_to_borrow'):
            refused[s] = 'hard to borrow at Alpaca'
    return refused


def _keep_held_short(journal: dict, report: dict, s: str, positions: dict[str, float], reason: str) -> None:
    """A withheld short opener: the existing short is kept, not covered. Each sleeve's short in ``s`` shrinks pro rata
    so the sleeves' shorts and their longs in ``s`` together net to what the account holds (#2677: netting only the
    shorts to it sent a cover of the longs' size), in whole shares (the rounding remainder on the largest short), and
    the sleeve's report says why (``shorts_skipped``)."""
    keep = min(positions.get(s, 0), 0)
    shorts = {name: sl['shares'][s] for name, sl in journal['sleeves'].items() if sl.get('shares', {}).get(s, 0) < 0}
    longs = sum(q for sl in journal['sleeves'].values() if (q := sl.get('shares', {}).get(s, 0)) > 0)
    total = sum(shorts.values())
    # never a larger short than the sleeves asked for; with no short held there is nothing to keep (a long the other
    # sleeves hold is never sold to make room for a refused opener)
    goal = round(max(total, keep - longs)) if keep < 0 else 0
    scaled_all = {name: int(q * goal / total) if total else 0 for name, q in shorts.items()}
    if shorts and (rest := goal - sum(scaled_all.values())):
        scaled_all[min(shorts, key=lambda n: (shorts[n], n))] += rest
    for name, q in shorts.items():
        scaled = scaled_all[name]
        sleeve = journal['sleeves'][name]['shares']
        if scaled:
            sleeve[s] = scaled
        else:
            sleeve.pop(s)
        report['sleeves'].setdefault(name, {}).setdefault('shorts_skipped', {})[s] = reason + (
            f'; holding the existing {abs(keep):g}-share short; this sleeve keeps {abs(scaled)}' if keep else '')


def _adv20(symbols: list[str], day: str, cache: dict | None = None) -> dict[str, float | None]:
    """Each name's average daily volume in shares over its last ``pretrade.ADV_SESSIONS`` completed sessions before
    ``day``, from the daily bars' ``volume`` (``data.panel``, as the sessions load them); None without that many bars.
    With ``cache`` (the journal's ``adv20``, ``{day, adv: {symbol: ADV}}``) each name is loaded at most once per day
    (#2677: completed bars do not change within the day), so every reconcile pass with a withheld short does not
    reload volume; another day's figures are dropped. A failed load is logged, cached for nothing, and gives no ADV
    for the names it was to load, so ``pretrade.short_limits`` withholds (``adv_unknown``)."""
    cache = cache if isinstance(cache, dict) else {}
    if cache.get('day') != day or not isinstance(cache.get('adv'), dict):
        cache.clear()
        cache.update(day=day, adv={})
    known = cache['adv']
    missing = [s for s in symbols if s not in known]
    if missing:
        try:
            volume = data.panel(list(missing), refresh=True)['volume']
        except Exception as e:  # noqa: BLE001 - fail closed: no ADV, every short opener is withheld with its reason
            log.warning('short limits: daily volume load failed (%s: %s)', type(e).__name__, e)
            return {s: known[s] for s in symbols if s in known}
        volume = volume.loc[:pd.Timestamp(day) - pd.Timedelta(days=1)]
        for s in missing:
            v = volume[s].dropna().iloc[-pretrade.ADV_SESSIONS:] if s in volume else pd.Series(dtype=float)
            known[s] = float(v.mean()) if len(v) == pretrade.ADV_SESSIONS else None
    return {s: known[s] for s in symbols}


SHORT_MARK_MAX_DAYS = 4  # a sleeve's mark older than this (its ``updated`` day) is no price for the short limits (#2677)


def _short_limit_mark(journal: dict, s: str, day: str) -> float | None:
    """A sleeve's mark for ``s`` as the short limits' fallback price: only from a sleeve updated within
    ``SHORT_MARK_MAX_DAYS`` calendar days of ``day`` (a long weekend's open session included), else None, so the order
    is withheld as ``price_unknown`` rather than judged on a stale price."""
    for sl in (journal.get('sleeves') or {}).values():
        px = (sl.get('marks') or {}).get(s)
        if not px:
            continue
        try:
            age = (datetime.fromisoformat(day).date() - _ts(sl['updated']).astimezone(NY).date()).days
        except (KeyError, TypeError, ValueError):
            continue
        if age <= SHORT_MARK_MAX_DAYS:
            return float(px)
    return None


def short_limit_withholds(journal: dict, desired: dict[str, float], positions: dict[str, float], rows: list,
                          equity, day: str) -> dict[str, dict]:
    """ADR 0019 OD3 on the strategy account (account limits, every sleeve): the netted orders of this pass (a flip goes
    flat first, as the order loops send it) judged by ``pretrade.short_limits``; ``{symbol: why}`` for each order that
    opens or enlarges a short and is withheld. Marks: the position row's market value per share, else a sleeve's mark
    no older than ``SHORT_MARK_MAX_DAYS`` (``_short_limit_mark``); ADV: ``_adv20`` for the openers only. No opener: no read, nothing withheld."""
    orders: list[dict[str, Any]] = []
    openers: list[str] = []
    for s in sorted(set(desired) | set(positions)):
        held, want = positions.get(s, 0), desired.get(s, 0)
        if held * want < 0:
            want = 0
        if abs(want - held) >= 1:
            orders.append({'symbol': s, 'side': 'buy' if want > held else 'sell', 'qty': int(abs(want - held))})
            if want < min(held, 0):
                openers.append(s)
    if not openers:
        return {}
    prices: dict[str, float | None] = {}
    for p in rows:
        if p.get('asset_class', 'us_equity') != 'us_equity':
            continue
        try:
            q, mv = abs(float(p['qty'])), abs(float(p['market_value']))
        except (KeyError, TypeError, ValueError):
            continue
        if q:
            prices[p['symbol']] = mv / q
    for s in (o['symbol'] for o in orders):
        prices.setdefault(s, _short_limit_mark(journal, s, day))
    return pretrade.short_limits(orders, positions, equity, _adv20(openers, day, journal.setdefault('adv20', {})), prices)


def _signed_qty(p: dict) -> float:
    """Position size with shorts negative (Alpaca reports side 'short' and a negative qty)."""
    q = float(p['qty'])
    return -abs(q) if p.get('side') == 'short' else q


OTHER_CRYPTO_VENUES = ('bybit',)  # the venues the crypto session can run on besides Alpaca (CRYPTO_VENUE)
PAUSE_VENUES = ('alpaca', *OTHER_CRYPTO_VENUES)  # the values a SLEEVE_PAUSES ``venue`` may take (#2750)


# Venues whose demo account the exchange credits with coins nobody bought (BTC, ETH, ...): a held coin no sleeve targets
# and the journal never held there is that seed, not a position (the seed is never sold; buys and sizing are unchanged).
SEEDED_CRYPTO_VENUES = ('bybit',)


# ------------------------------------------------------------------ decision trace (lab.trading.decision_trace, #122 C19)
# Observational only, like the fill NAV below: every hook runs after the orders were sent, is guarded, and only reads
# what the session decided. A failure is logged; it never changes or blocks an order, a target or state.json.


def _trace(journal: dict, build, orders: list[dict], at: str) -> None:
    """Queue the records ``build()`` returns; if it fails, leave a marker naming ``orders`` (their evidence then says the
    trace is missing and when it failed, instead of "not recorded")."""
    try:
        decision_trace.queue(journal, build())
    except Exception:
        log.exception('decision_trace: records not built')
        try:
            decision_trace.mark_failed(journal, 'build', at, [o.get('client_order_id') for o in orders if isinstance(o, dict)])
        except Exception:
            log.exception('decision_trace: failure marker not kept')


def _trace_prior(journal: dict, key: str) -> dict:
    """Each sleeve's targets before the session plans (``shares`` or ``notional``), copied."""
    try:
        return {n: dict(sl.get(key) or {}) for n, sl in (journal.get('sleeves') or {}).items() if isinstance(sl, dict)}
    except Exception:
        log.exception('decision_trace: prior targets not read')
        return {}


def _trace_sleeves(sleeves: list[registry.Experiment]) -> dict:
    """What the trace records of each live sleeve's sizing: tier, allocation and its rule (caps included), selected
    configuration and its version, kill rule, and the 70% limit on one promoted sleeve's share when it can bind."""
    promoted = [e for e in sleeves if e.tier == 'promoted']
    budget = 1 - sum(e.tier == 'incubation' for e in sleeves) * registry.INCUBATION['allocation']
    limit = budget * MAX_SLEEVE_SHARE if len(promoted) > 1 else None
    return {e.name: {'tier': e.tier, 'allocation': e.allocation, 'rule': dict(getattr(e, 'allocation_rule', None) or {}),
                     'config': dict(e.fixed), 'config_version': fill_nav.config_version(e), 'kill': kill_rule(e),
                     'share_limit': limit if e.tier == 'promoted' else None} for e in sleeves}


# ------------------------------------------------------------------ fill-attributed NAV (lab.accounting.fill_nav, issue #124)
# Observational only: every call is guarded, so a failure here marks the fill NAV unavailable and never blocks or
# changes an order. Order sizes, targets and the kill rules are unchanged.


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def order_ceiling() -> float | None:
    """The per-order notional ceiling in USD (``MAX_ORDER_NOTIONAL_USD``), ``ORDER_CEILING_DEFAULT`` when unset or not a
    number, None when set to ``0`` or ``off`` (no ceiling). Never raises."""
    raw = (os.environ.get(ORDER_CEILING_VAR) or '').strip().lower()
    if not raw:
        return ORDER_CEILING_DEFAULT
    if raw in ('off', 'none'):
        return None
    try:
        v = float(raw)
    except ValueError:
        log.warning('%s=%r is not a number: the default $%s ceiling applies', ORDER_CEILING_VAR, raw, f'{ORDER_CEILING_DEFAULT:,.0f}')
        return ORDER_CEILING_DEFAULT
    return None if v <= 0 or math.isnan(v) or math.isinf(v) else v


def order_notional(order: dict, price: float | None = None, capture: dict | None = None) -> tuple[float | None, str]:
    """``(estimated USD, basis)`` of one order about to be sent: its ``notional`` (``'notional'``), else ``qty`` x
    ``price`` (``'qty x price'``), else ``qty`` x the planner's decision price in ``capture['decision']['price']``
    (``'qty x decision price'``); ``(None, 'unpriced')`` when none of these is a positive number. Never raises."""
    try:
        n = _num(order.get('notional'))
        if n is not None and n > 0:
            return abs(n), 'notional'
        qty = _num(order.get('qty'))
        if qty is None or qty <= 0:
            return None, 'unpriced'
        px = _num(price)
        if px is not None and px > 0:
            return qty * px, 'qty x price'
        decision = (capture or {}).get('decision') if isinstance(capture, dict) else None
        px = _num(decision.get('price')) if isinstance(decision, dict) else None
        if px is not None and px > 0:
            return qty * px, 'qty x decision price'
    except Exception:
        log.exception('order ceiling: notional of %s not estimated', order.get('client_order_id'))
    return None, 'unpriced'


_CEILING_REPEATS: dict = {}  # identical withheld orders seen since the process started, by (side, symbol, size, ceiling)


def _ceiling_check(order: dict, price: float | None, capture: dict | None) -> tuple[bool, dict | None]:
    """Apply the per-order ceiling to ``order`` before it is sent. ``(True, note)``: send it, and ``_send`` puts ``note``
    (None, or ``ceiling: {checked: False}`` for a reduction the check could not price or a check that failed) on the row
    *after* the request, so the body posted to the broker never carries the key (most call sites post ``order`` itself).
    ``(False, None)``: it is withheld, ``order['result']`` says why (``withheld: …``, so ``_submitted`` is False and
    nothing counts it as sent) and an ``error`` activity row is written. Withheld: an order over the ceiling, and
    (#2183 (c), fail closed) an add the check could not price or a check that failed on an add; a reduction (a sell
    that is not a short sale, a cover) still goes out unchecked, so an exit never waits on the check. A normal order
    under the ceiling leaves no trace on its row; with the ceiling off (``MAX_ORDER_NOTIONAL_USD=off``, shown on
    Settings) rows are as before. Never raises."""
    try:
        limit = order_ceiling()
        est, basis = order_notional(order, price, capture)
        if limit is None:  # off by the variable (shown on Settings): no check and no trace on the row
            return True, None
        if est is None:
            if _reduces_position(order):
                return True, {'checked': False, 'basis': basis, 'limit': limit}
            return _ceiling_withhold(order, {'checked': False, 'basis': basis, 'limit': limit, 'withheld': True},
                                     f"withheld: an unpriced add cannot be checked against the ${limit:,.0f} per-order "
                                     f"ceiling ({ORDER_CEILING_VAR}); not sent", None, limit, basis)
        if est <= limit:
            return True, None
        return _ceiling_withhold(order, {'checked': True, 'basis': basis, 'limit': limit, 'estimated_usd': round(est, 2), 'withheld': True},
                                 f"withheld: ${est:,.0f} ({basis}) is over the ${limit:,.0f} per-order ceiling "
                                 f"({ORDER_CEILING_VAR}); not sent", est, limit, basis)
    except Exception:
        log.exception('order ceiling: check failed for %s', order.get('client_order_id'))
        try:
            limit = order_ceiling()
        except Exception:
            limit = None
        note = {'checked': False, 'basis': 'check failed', 'limit': limit}
        if _reduces_position(order):
            return True, note
        order['ceiling'] = {**note, 'withheld': True}
        order['result'] = f'withheld: the per-order ceiling check failed ({ORDER_CEILING_VAR}); an add is not sent unchecked'
        return False, None


def _ceiling_withhold(order: dict, note: dict, result: str, est: float | None, limit: float, basis: str) -> tuple[bool, None]:
    """Withhold ``order`` at the ceiling: its ``ceiling`` note and ``result``, one log line and the activity row (an
    identical repeat is one line with its count)."""
    order['ceiling'], order['result'] = note, result
    size = f'${est:,.0f}' if est is not None else 'unpriced'
    log.error('order ceiling: %s %s %s withheld, requested %s against ceiling $%s (%s)', order.get('client_order_id'),
              order.get('side'), order.get('symbol'), size, f'{limit:,.0f}', basis)
    try:
        from lab.core import activity
        key = (order.get('side'), order.get('symbol'), round(est) if est is not None else None, round(limit))
        _CEILING_REPEATS[key] = n = _CEILING_REPEATS.get(key, 0) + 1
        if n == 1 or n & (n - 1) == 0:  # the first, then the 2nd, 4th, 8th ...
            what = f'≈ ${est:,.0f} ({basis}) over' if est is not None else 'unpriced, so not checkable against'
            activity.log('error', f"Order withheld by the per-order ceiling: {order.get('side')} {order.get('symbol')} "
                                  f"{what} ${limit:,.0f} ({ORDER_CEILING_VAR}); the rest of the session went on"
                                  + (f' (x{n} so far)' if n > 1 else ''),
                         symbol=order.get('symbol'), client_order_id=order.get('client_order_id'),
                         estimated_usd=round(est, 2) if est is not None else None, limit_usd=limit, basis=basis,
                         requested_usd=round(est, 2) if est is not None else None, ceiling_usd=limit, count=n)
    except Exception:
        log.exception('order ceiling: activity row not written for %s', order.get('client_order_id'))
    return False, None


def _order_venue(api) -> str:
    """The broker ``api`` sends to, for the split record (#2839): a ``VenueBroker``'s venue id (``bybit``), else ``alpaca``."""
    vid = getattr(getattr(api, 'venue', None), 'id', None)
    return vid if isinstance(vid, str) and vid else 'alpaca'


def _send(api, journal: dict, order: dict, kind: str, at: str, frac: dict | None, clean: dict | None = None,
          price: float | None = None, capture: dict | None = None, ctx: dict | None = None) -> None:
    """Submit one order (``clean``: the body to send, default ``order``), store its status in ``order['result']`` as
    before, and record it with its sleeve split for the fill NAV. First the per-order ceiling (``_ceiling_check``,
    ``MAX_ORDER_NOTIONAL_USD``): an order over it is withheld here and never reaches the broker or the fill book. A submission that raised also keeps the broker's own
    message in ``order['error']`` (``broker_error``, #795), after the request; ``result`` keeps the exception's text.

    With ``capture`` (``path``, ``planner`` and ``inputs`` from the call site and ``_fill_split``), the order also
    leaves its split record (``fill_nav.record_split``, ``fill_splits.jsonl``). That runs after ``record_order`` in
    its own guard and log line, so a capture failure never blocks, changes or re-logs the order or its pending split.
    The two clock reads around the request (``_capture_now``) never raise. With ``ctx`` (``_checks_ctx``) the row gets
    its receipt (``checks``, ``order_checks``) after the request returned, like ``result``: the body is serialised
    before that, so the broker never sees either key."""
    result, error = None, None
    send, ceiling_note = _ceiling_check(order, price, capture)
    if not send:  # over MAX_ORDER_NOTIONAL_USD: withheld, nothing sent or recorded as sent
        if ctx is not None:  # the receipt names the ceiling as the rung that held it
            order['checks'] = order_checks(order, kind, sleeves=sorted(frac or {}), withheld_by='ceiling', **ctx)
        return
    body = clean if clean is not None else order
    sent_at = _capture_now() if capture is not None else None
    try:
        result = api.order(body)
        order['result'] = result.get('status')
    except Exception as e:
        error = e
        order['result'] = f'error: {e}'
        order['error'] = broker_error(e)  # never raises
    if ceiling_note is not None:  # after the request: the posted body never carries the key
        order['ceiling'] = ceiling_note
    returned_at = _capture_now() if capture is not None else None
    if ctx is not None:
        order['checks'] = order_checks(order, kind, sleeves=sorted(frac or {}), **ctx)
    recorded = False
    try:
        fill_nav.record_order(journal, order, kind, at, frac or {}, result, error, price)
        recorded = True
    except Exception:
        log.exception('fill_nav: could not record %s', order.get('client_order_id'))
    if capture is None:
        return
    try:  # the split record (#321/#372): observational, after the order and its pending split are done
        fill_nav.record_split(journal, order, kind, at, frac or {}, result, error, price, capture=capture,
                              body=body, sent_at=sent_at, returned_at=returned_at,
                              record_order_ok=recorded, venue=_order_venue(api))
    except Exception:
        log.exception('fill_nav: split record not queued for %s; the order and its pending split are unaffected',
                      order.get('client_order_id'))


# ------------------------------------------------------------------ refused submissions (#795)
# Display only: read after a submission returned or raised. Nothing here sizes, builds, sends, retries or withholds an
# order; the session report, the activity row, the plan's ``why`` and the account's run summaries show what it returns.
# The helpers are in lab/trading/live_errors.py (split plan, #2491), bound back in the import block above.

ERROR_MAX = 200  # characters of a broker's message kept with an order whose submission raised


