"""#338: the scheduler lives in terminal/scheduler.py, and terminal/service.py must not regain it.

terminal/scheduler.py holds the jobs, their cadences, the runner and loop, the scheduler's start-up and every execution
switch they read, the volume path and the LAB_LIVE_DIR/LAB_CACHE defaults (the journal there holds the latched kills).
terminal/service.py holds the HTTP handler and the read-only projections it serves. The static checks below read
service.py's source, so they fail when a job, a cadence table, the runner, a switch read, an environment write or a
reach into an order path comes back, whatever the runtime does. They resolve names as Python does, scope by scope:
``from lab.trading.live import run``, ``import lab.trading.live``, ``import x as y``, ``from os import environ as E`` and plain aliases
(``go = live.run``) all count, as does a name reached through another module's attribute (``replay.os.environ``,
``regime.intel_mod``), and the dynamic ways around that (``sys.modules``, ``importlib``, ``__import__``, ``getattr``
with a computed name, ``eval``) are refused. Since #405 they also flag every write to the scheduler's objects and the
order paths' (``scheduler.DEV = True``, ``CADENCE.update(...)``), followed through the names, loops and functions of
this file that hold them, a second ``main()``, and the side entrances: service.py importing itself (its
``__getattr__`` forwards the jobs), a second copy of a terminal module, a new process and an import in a class body.
``Mutations`` injects each kind of line into a copy of service.py and shows the checks catch it, including every
snippet the #391 risk review found unflagged and every gap #405 lists. The runtime tests pin what the split must not
change: the jobs, their order and cadences, the ``JOBS`` shape, the loop and the start-up, which starts one loop per
process however often it is called (#405).

service.py still reads the switches in ``SERVICE_SWITCHES`` (POST /api/inbox's token, and main()'s start-up checks that
run before ``scheduler.start``, the staging boot check among them). The checks cover service.py's own code; display
modules it calls (lab/desk/book.py reads KALSHI_HEDGE for its labels) are outside them, as they are on neither of the gate's
lists. Since the user's 2026-10-07 decision a RISK verdict is required only for the order core (ops/review_gates.py
MONEY_PATHS): service.py, scheduler.py and this file are NOTIFY_PATHS (a risk notice, no verdict). The guard stays as
hygiene, and it still covers every lab module the gate lists (MONEY_PATHS or NOTIFY_PATHS).
"""
import ast
from collections import defaultdict
import functools
import importlib.util
import inspect
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT / 'terminal'
sys.path.insert(0, str(TERMINAL))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py, the image's CMD

# The split plan (#2491) may move service.py code into terminal/view_*.py parts: the checks read the whole family, so
# a job, a switch read or a write that moves into a part is still found. A part's `from __future__` line is dropped
# (it is legal only at the top of a file).
SERVICE = '\n\n'.join([(TERMINAL / 'service.py').read_text(encoding='utf-8'),
                        *(re.sub(r'^from __future__ import .*$', '', p.read_text(encoding='utf-8'), flags=re.M)
                          for p in sorted(TERMINAL.glob('view_*.py')))])
SCHEDULER = (TERMINAL / 'scheduler.py').read_text(encoding='utf-8')


def _load_review_gates():
    spec = importlib.util.spec_from_file_location('review_gates_338', ROOT / 'ops' / 'review_gates.py')
    module = importlib.util.module_from_spec(spec)  # stdlib only; loaded without putting ops/ on sys.path
    spec.loader.exec_module(module)
    return module


REVIEW_GATES = _load_review_gates()

# The only scheduler names service.py may use: the jobs' state it displays, DEV (DESK_ENV=dev, for the login and the
# bind address), main()'s start-up call, the switch values /api/desk's Settings, /healthz and the perps rows show, and
# the binding of its projections. Never a job, the runner or the loop.
SCHEDULER_API = frozenset({'JOBS', 'CADENCE', 'HISTORY', 'MARKETDATA_WAIT', 'now_iso', 'DEV', 'bind', 'start', 'paused',
                           'switch_settings', 'perps_venue',
                           # #3667: whether a display job's read is coming, and in a serving dev process (no loop)
                           # its run started on a daemon thread, never in the request; main()'s turning that on.
                           'on_demand', 'serve_on_demand',
                           # The jobs' resident-set readings (``MEMORY``) and the process's own (``rss_mb``) that
                           # /api/system ``resources`` serves (the memory holder search). Both reads.
                           'MEMORY', 'rss_mb',
                           # #454: /healthz's timestamp of the alerts job's last good run, and why that job is off in
                           # this process (its /api/system row, from the start: QA #514 M3). Both reads.
                           'alerts_last_run', 'alerts_disabled',
                           # #3670: each job's class, served as /api/system sources[].critical. A read.
                           'JOB_CLASS', 'CRITICAL',
                           # #3673: each job's sources[] row label, one row per declared job. A read.
                           'JOB_LABEL',
                           # critic round 2 rank 5 (warm restart): a job's value unless it is the restored one, the
                           # market read's inputs (build_market_read). A read.
                           'current'})
# service.__getattr__ forwards exactly these moved names, the ones ci.yml's import check (JOB_FNS) and
# tests/terminal/test_service.py still read as service.<name>. Any other scheduler name raises AttributeError on service.
FORWARD = frozenset({'JOB_FNS', 'run_job', 'NotConfigured', '_JOB_ERRORS', '_HEDGE_LOGGED', '_CRYPTO_ALERTED', '_MARKET_READ',
                     '_VETO_JOB', 'crypto_session_alert', 'account', 'trader', 'market_read_job', 'hedge_job',
                     'brief_job', 'kalshi_job', 'marketdata_job', 'backup_job', 'veto_job'})
# The environment variables service.py reads for the terminal alone: the source label, the HTTP port, dev fixtures and
# LAB_LIVE_DIR, read (never set: see env_reads) to list the state files' sizes.
# None of them decides whether the scheduler or a job runs, turns an order path on or off, picks a venue, sizes an
# order, or decides where the trader's state lives (scheduler.py sets LAB_LIVE_DIR's default).
SERVICE_ENV = frozenset({'DESK_COMMIT_SHA', 'PORT', 'DESK_FIXTURES', 'LAB_LIVE_DIR'})
# The switches service.py still reads, with the functions that read each one directly (pinned). Each was a reason it
# stayed on MONEY_PATHS until the user's 2026-10-07 decision moved it to NOTIFY_PATHS (ops/review_gates.py).
SERVICE_SWITCHES = {
    # POST /api/inbox: the token the desk analyst posts the AI sleeve's ideas and exit reviews with (lab/trading/live.py trades them).
    'DESK_ANALYST_TOKEN': {'analyst_authorized'},
    # POST /api/ingest/ratings (#2478): the owner PC's rating push; it writes the ratings table only, never an order.
    'DESK_INGEST_TOKEN': {'ingest_authorized'},
    # GET /api/system, /api/desk, /api/list for the alerts watchdog (#106): a read token, it writes nothing.
    'DESK_ALERTS_TOKEN': {'alerts_authorized'},
    'STAGING_PUBLIC': {'main', 'staging_public'},  # waives the login configuration check below on staging
    # Read through other modules, never here: lab/trading/safety.py (``staging_boot_check`` exits 2 before scheduler.start;
    # ``staging`` starts the lifecycle) and terminal/replay.py's ``Lifecycle`` (its idle watch stops the scheduler on
    # staging).
    'STAGING': set(), 'STAGING_IDLE_HOURS': set(),
    # #510: main() raises before scheduler.start unless terminal/auth.py's ``validate_config`` passes (a 24+ character
    # owner password distinct from every other credential, an HTTPS origin, well-formed viewer hashes): no valid login,
    # no scheduler. The Handler's login reads them there too (``AUTH.authorize``); service.py names none of them.
    'DESK_DASHBOARD_PASSWORD': set(), 'DESK_AUTH_ORIGIN': set(), 'DESK_TRUST_REAL_IP': set(),
    'DESK_CODEX_PASSWORD_HASH': set(), 'DESK_CLAUDE_PASSWORD_HASH': set(), 'DESK_OWNER_TOKEN': set(),
}
# Execution switches: the variables that start or stop the scheduler, turn a job, an order path, the hedge or a probe
# on or off, pick a venue or size orders (docs/operations/ops.md; terminal/scheduler.py; lab/trading/live.py, perps.py, kalshi_perps.py,
# scanners/engine.py, probe.py, backup.py, paper_book.py, safety.py). service.py never names one.
EXECUTION_SWITCHES = frozenset({
    'LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'KALSHI_HEDGE', 'OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE', 'BYBIT_SPOT_TRADE',
    'CRYPTO_VENUE', 'KALSHI_PERPS_TRADE', 'KALSHI_PERPS_UNWIND', 'KALSHI_PERPS_MIRROR', 'PERPS_VENUE', 'PERPS_MIRROR', 'PERPS_BUDGET_USD', 'PERPS_LEVERAGE',
    'DAILY_LOSS_LIMIT_PCT', 'PERPS_WHOLE_CONTRACTS', 'KALSHI_SIM_BANKROLL', 'LAB_PROBES', 'LAB_BACKUP', 'DESK_PAUSE', 'DESK_ENV', 'STAGING',
    'MAX_ORDER_NOTIONAL_USD', 'AI_IDEAS_TRADE', 'AI_RATINGS_TRADE'})
# The lab helpers that return a switch's value; the jobs read switches through them.
SWITCH_HELPERS = frozenset({'trading_enabled', 'unwind_enabled', 'mirror_enabled', 'budget_setting', 'leverage_setting',
                            'venue_id'})
# What service.py may reach in the lab modules the gate lists (ops/review_gates.py MONEY_PATHS, the order core, and
# NOTIFY_PATHS: the signals, data and sessions it trades on). Reads for the views, plus POST /api/inbox
# (analyst.validate, require_receipt, pass_warnings, tally_rejected, save; forecast_feed.post) and main()'s staging boot check.
SERVICE_MONEY_REFS = frozenset({
    'analyst.documents.RECEIPT_KINDS', 'analyst.documents.RECEIPT_REQUIRED_FROM', 'analyst.documents.describe',
    'analyst.documents.evidence_exists', 'analyst.documents.learning', 'analyst.documents.load',
    'analyst.documents.pass_warnings', 'analyst.documents.require_receipt', 'analyst.documents.save',
    'analyst.documents.tally_rejected', 'analyst.documents.validate', 'analyst.documents.STATE',
    'analyst.documents.MAX_VETOED_IDEAS',  # #2387: the inbox's veto limit, a constant read
    # #2393: tokenized.py is a money path; /api/desk's tokenized block only reads its signals, never trades
    'scanners.tokenized.gap_signals', 'scanners.tokenized.DEFAULT_SYMBOLS',
    'explore.trader.box_status',  # #2322: /api/desk explore reads the roster, the entry gate and the state file; never trades or writes
    'predmarkets.forecast_feed.provenance', 'predmarkets.forecast_feed.serving',
    # ADR 0028 step 3: GET /api/forecasts reads the serving copy; POST /api/inbox?kind=forecasts stores a post in the desk
    # database, which the scanners' own refresh applies at a cycle boundary (the service never applies one)
    'predmarkets.forecast_feed.current_copy', 'predmarkets.forecast_feed.post',
    # #2478: POST /api/ingest/ratings validates and appends ratings to the desk database; GET /api/ratings reads them.
    # The ratings sleeve (ADR 0038) reads that table in the trader; the service never trades on it
    'ratings.store.ingest', 'ratings.store.view',
    'ratings.scorecard.read',  # GET /api/ratings record: reads the file the veto job writes; no price fetch, no order
    'desk.intel.asset_name', 'desk.intel.asset_names',  # held positions' names from the cached asset list and the coin map: reads, no call out
    'predmarkets.kalshi_trader.orders_view',
    'core.build_info.commit',  # #2662: /healthz's source commit, the env read fill_nav books; a read, no order
    'trading.live.STATE_DIR', 'trading.live._journal', 'trading.live.crypto_session_health', 'trading.live.last_good_at',
    'trading.live.restore_fence',  # #524: /healthz restore_fence.fenced; the marker's reader only, it never writes or clears it
    'data.loaders.snapshot_fallbacks',  # #1648 A1: which live-only series are served from their committed snapshot; a read
    'data.loaders.fred_live_reads',  # #2054: each live FRED read's source, last observation and fetch time; a copy, a read
    'data.loaders.fred_max_age_bdays', 'data.loaders.MAX_AGE_HOURS', 'data.loaders.FRED_LIVE_BACKOFF_HOURS',  # #2202: a FRED row's bound and cache label; reads
    # #2680: /api/desk tokenized_gap names the sleeve, its kill rule and why it is held flat; reads of a constant, a
    # dict and the journal it is given, no order and no write
    'trading.live.TOKENIZED_GAP_SLEEVE', 'trading.live.SLEEVE_KILLS', 'trading.live._tokenized_gap_held',
    'trading.live.STALE_QUOTE',  # #3350: the age past which /api/desk calls an event quote delayed; a read of a constant
    'trading.live.run_summary',  # #795: accounts.last_run/recent_runs; reads a session report dict it is given, nothing else
    'predmarkets.paper_book.EARN_FIRST',
    'trading.perps.VENUES', 'trading.perps.label', 'trading.perps.limits',
    'trading.switches.history',  # C13: the Settings page's switch record, a read; lab/trading/* made switches.py a money path
    'trading.safety.dedicated_data_account', 'trading.safety.env', 'trading.safety.staging', 'trading.safety.staging_boot_check',
    'scanners.engine._db', 'scanners.engine.ai_author', 'scanners.engine.forecast_view', 'scanners.engine.headlines',
    'scanners.engine.latched_stops', 'scanners.engine.recent_signals', 'scanners.engine.scorecards',
    'scanners.engine.DB',  # #2260: the signals export opens the scanner database's path read-only (costs._ro); it never writes
    'core.sessions.status',
    # #2393 put fill_nav (MONEY) and ledger, reconcile (NOTIFY) on the gate's lists; the service only reads them:
    'accounting.fill_nav.read', 'accounting.fill_nav.history',  # /api/system fill NAV: the records file and its series
    'accounting.fill_nav.read_attestations',  # #2826: the seed attestations file, read-only, beside the records
    'accounting.reconcile.view', 'accounting.reconcile.view_closed_day', 'accounting.reconcile.record_history',  # read-only verdicts
    # #3262: the public record's expected band reads which sleeves are live and their holdout stats; reads, no order or write
    'trading.live.passing', 'research.registry.load_state',
    'accounting.reconcile.last_clean_day',  # #3263: the public record's newest clean settled day, a read of the kept verdicts
    'accounting.ledger.summary', 'accounting.ledger.match', 'accounting.ledger.round_trips', 'accounting.ledger.fee_fields',
    'accounting.ledger.fee_coverage', 'accounting.ledger.settlements_health', 'accounting.ledger._where',  # ledger reads
    'accounting.ledger.sleeve_fields',  # a fill's sleeve by the one rule (#3007), read-only
    'accounting.ledger.STRATEGY', 'accounting.ledger.DB',  # the account label and the file path, constants
    'accounting.ledger._db',  # the ledger connection the views select through (its schema check is the jobs' own)
    'accounting.ledger._ro',  # #3009: the sleeve dollar line opens the ledger read-only (never creates it)
    'venues.stats.view',  # #2412: /api/system venues, the read counts' last snapshot; a copy, a read (lab/venues/* made it a money path)
})
# lab calls that both the jobs and the terminal make, all reads or activity-log appends. Any other lab call the jobs
# make (trading.live.run, trading.perps.cycle, predmarkets.kalshi_perps.hedge_cycle, trading.probe.run_due, scanners.engine.run_all, accounting.ledger.sync, ...) is
# the scheduler's alone.
SHARED_READS = frozenset({'core.activity.log', 'core.activity.recent', 'analyst.documents.load', 'trading.live._journal', 'trading.live.crypto_session_health',
                          'marketdata.cross.snapshot_many', 'scanners.engine._db', 'scanners.engine.forecast_view',
                          # a handle on desk.sqlite: the jobs import logs and record option chains through it, the terminal
                          # reads and stores ratings through it (#2478); opening it places, syncs and scans nothing
                          'core.desk_db.connect',
                          # the STAGING switch, read: the terminal labels staging; the alerts job is off there (#454)
                          'trading.safety.staging',
                          # the running commit (lab/core/build_info.py, #1605): /healthz and the activity log both name it
                          'core.build_info.commit'})

# The jobs as develop ran them before the split (25625da), in the order the loop runs them, with their cadences; since
# #454 the hourly production alerts job, then #490 the in-app notifications job, which reads every job's state, run last;
# since #631 an hourly options analytics job sat after the vetoes (removed 2026-11-09, #1950); since the warm
# restart (critic round 2 rank 5) the preview just before the market read, which is built on its plan, both after the
# order jobs (hedge, ledger, kalshi), which wait on neither, nor on the brief; those still run after the scanners and intel.
# Since critic round 3 (rank 8) the hourly book risk, a display job, after the brief. Since #982 the hourly Hyperliquid
# carry shadow recorder (public data, no orders) after the vetoes; since ADR 0028 the desk database import after it;
# since backlog CD-1 the routine jobs (ops/jobs) after that. Since #2454 the option chain recorder (data only) last.
JOB_ORDER = ['trader', 'probes', 'account', 'scanners', 'intel', 'hedge', 'ledger', 'kalshi', 'preview', 'market_read',
             'brief', 'risk', 'marketdata', 'venue_accounts', 'forward_benchmark', 'backup', 'vetoes', 'hl_carry', 'drift',
             'desk_db', 'routines', 'alerts', 'notifications',
             'markets',  # the Markets boards' background builds (lab/desk/markets, #1608)
             'vol',  # the option chain recorder (lab/data/options_chain.py, #2454)
             'parity_collect',  # the parity scorecard's quote collector (QUEUE row 72)
             'liq_record',  # the liquidation-feed recorder's watch (#3365)
             'kbook_record']  # the Kalshi order-book recorder's watch (#3498)
CADENCES = {'trader': 60, 'probes': 60, 'account': 60, 'scanners': 300, 'intel': 300, 'market_read': 300,
            'hedge': 60, 'brief': 300, 'ledger': 300, 'kalshi': 300, 'marketdata': 60, 'venue_accounts': 60, 'preview': 3600,
            'backup': 300, 'vetoes': 3600, 'alerts': 3600, 'notifications': 60, 'risk': 3600, 'forward_benchmark': 3600,
            'hl_carry': 3600, 'drift': 3600, 'desk_db': 300, 'routines': 60, 'markets': 60, 'vol': 300,
            'parity_collect': 600, 'liq_record': 60, 'kbook_record': 60}
# ``ok_at`` (#538): when the job last ran without an error, the heartbeat's basis (terminal/service.py ``liveness``).
JOB_STATE = {'value': None, 'at': None, 'error': None, 'seconds': None, 'runs': 0, 'ok_at': None}
BACKGROUND_JOBS = {'market_read', 'vetoes', 'alerts', 'notifications', 'risk', 'forward_benchmark', 'hl_carry', 'drift', 'routines', 'vol', 'parity_collect'}  # scheduler.Background jobs: their record also holds ``running``
WARM_JOBS = {'preview', 'market_read', 'intel', 'brief', 'marketdata', 'risk', 'forward_benchmark'}  # warm restart: their record also holds ``restored``


# ---------------------------------------------------------------- name resolution

def _docstrings(nodes):
    out = set()
    for node in nodes:
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(first.value)
    return out


_SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


class Names:
    """What each name in one file stands for: the dotted target of every import (``import lab.trading.live`` binds ``lab``;
    ``import os as o``; ``from lab.trading.live import run``; ``from os import environ as E``) and of every plain alias
    (``go = live.run``; ``a, b = x, y``), looked up as Python does: the name's own function first, then the enclosing
    functions, then the module (a class body does not enclose its methods; ``global`` sends a name to the module). A
    name bound twice in one scope stands for every target, so the checks over-approximate rather than miss."""

    def __init__(self, tree):
        self.tree = tree
        self.parent, self._scope, self.nodes = {}, {}, [tree]
        todo = [(tree, None)]
        while todo:  # every node once, its parent, and the nearest scope that encloses it
            node, scope = todo.pop()
            inner = node if isinstance(node, _SCOPES) else scope
            for child in ast.iter_child_nodes(node):
                self.parent[child], self._scope[child] = node, inner
                self.nodes.append(child)
                todo.append((child, inner))
        self.local = defaultdict(set)  # scope -> every name bound in it
        self.targets = defaultdict(lambda: defaultdict(set))  # scope -> name -> dotted targets
        self.globals = defaultdict(set)  # scope -> names it declares global
        self._chains = None
        for n in self.nodes:
            if isinstance(n, ast.Global):
                self.globals[self.scope(n)] |= set(n.names)
        aliases = []
        for n in self.nodes:
            here = self.scope(n)
            if isinstance(n, ast.Import):
                for a in n.names:
                    root = a.name.split('.')[0]
                    self._bind(here, a.asname or root, a.name if a.asname else root)
            elif isinstance(n, ast.ImportFrom):
                base = '.' * n.level + (n.module or '')
                for a in n.names:
                    self._bind(here, a.asname or a.name, f'{base}.{a.name}')
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.local[self._home(here, n.name)].add(n.name)
            elif isinstance(n, ast.arg):
                self.local[here].add(n.arg)
            elif isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                self.local[self._home(here, n.id)].add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                self.local[here].add(n.name)
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                aliases.append(n)
        for _ in range(20):  # aliases of aliases, to a fixed point (bounded: ``x = x.a`` would grow forever)
            changed = False
            for n in aliases:
                for target, value in self._pairs(n):
                    home = self._home(self.scope(target), target.id)
                    for dotted in self.resolve(value):
                        if dotted not in self.targets[home][target.id]:
                            self.targets[home][target.id].add(dotted)
                            changed = True
            if not changed:
                break

    def scope(self, node):
        return self._scope.get(node)

    def _home(self, scope, name):
        return self.tree if name in self.globals[scope] else scope

    def _bind(self, scope, name, dotted):
        home = self._home(scope, name)
        self.local[home].add(name)
        self.targets[home][name].add(dotted)

    @staticmethod
    def _pairs(n):
        for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
            if isinstance(t, ast.Name):
                yield t, n.value
            elif isinstance(t, (ast.Tuple, ast.List)) and isinstance(n.value, (ast.Tuple, ast.List)) \
                    and len(t.elts) == len(n.value.elts):
                yield from ((a, b) for a, b in zip(t.elts, n.value.elts) if isinstance(a, ast.Name))

    def binder(self, name, scope):
        """The scope whose binding of ``name`` a use in ``scope`` reads; None when no scope binds it (a builtin)."""
        scope = self._home(scope, name)
        first = True
        while scope is not None:
            if not (isinstance(scope, ast.ClassDef) and not first) and name in self.local[scope]:
                return scope
            first = False
            scope = self.scope(scope)
        return None

    def lookup(self, name, scope):
        """The dotted targets ``name`` can stand for in ``scope``; None when no scope binds it (a builtin)."""
        home = self.binder(name, scope)
        return None if home is None else set(self.targets[home].get(name, ()))

    def resolve(self, node):
        """The dotted names a Name or attribute chain stands for (``lab.trading.live.run`` for ``run`` after
        ``from lab.trading.live import run``); empty for anything else, or for a name no import or alias binds."""
        attrs = []
        while isinstance(node, ast.Attribute):
            attrs.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return set()
        tail = ''.join('.' + a for a in reversed(attrs))
        return {t + tail for t in (self.lookup(node.id, self.scope(node)) or ())}

    def builtin(self, node):
        return isinstance(node, ast.Name) and self.lookup(node.id, self.scope(node)) is None

    def chains(self):
        """Every outermost name or attribute chain (``a.b.c``, not its ``a.b``), with what it resolves to, and also
        what it is where it lives when it runs through another module's attribute (``through_modules``). Names only
        where they are read; attributes also where they are set or deleted."""
        if self._chains is None:
            self._chains = []
            for n in self.nodes:
                if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                    continue
                if isinstance(n, (ast.Name, ast.Attribute)):
                    up = self.parent.get(n)
                    if not (isinstance(up, ast.Attribute) and up.value is n):
                        targets = self.resolve(n)
                        self._chains.append((n, targets | {h for t in targets if (h := through_modules(t))}))
        return self._chains

    def called(self, node):
        up = self.parent.get(node)
        return up if isinstance(up, ast.Call) and up.func is node else None

    def statement(self, node):
        while node is not None and not isinstance(node, ast.stmt):
            node = self.parent.get(node)
        return node

    def qualname(self, node):
        parts = []
        while node is not None:
            node = self.parent.get(node)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                parts.append(node.name)
        return '.'.join(reversed(parts)) or '<module>'


@functools.lru_cache(maxsize=8)
def names_of(src):
    """``Names`` for one source text, built once: every check of one file shares it (read-only after construction)."""
    return Names(ast.parse(src))


@functools.lru_cache(maxsize=None)
def through_modules(dotted):
    """What a dotted name is where it lives, when it runs through an attribute another module holds (#405):
    ``os.environ.get`` for ``replay.os.environ.get``, ``lab.desk.intel.run`` for ``lab.desk.regime.intel_mod.run`` (lab/desk/regime.py
    imports intel as ``intel_mod``), ``lab.trading.safety.staging`` for a function another module imported by name. Read from
    the modules themselves, imported here in the test, so no module's own imports hide what service.py reaches through
    it. It follows modules, classes and functions, and stops at any other object; None when nothing changes. Never
    service.py itself or the terminal package (``side_entrances`` refuses those imports): importing a second copy of
    service.py would run its ``scheduler.bind`` again."""
    parts = dotted.split('.')
    if parts[0] in ('', 'service', '__main__', 'terminal'):
        return None
    try:
        obj = importlib.import_module(parts[0])
    except Exception:
        return None
    home = parts[:1]
    for i, attr in enumerate(parts[1:], 1):
        if isinstance(obj, types.ModuleType) and not hasattr(obj, attr):
            try:  # a submodule nothing has imported yet
                importlib.import_module(f'{obj.__name__}.{attr}')
            except Exception:
                pass
        if obj is None or not isinstance(obj, (types.ModuleType, type)) or not hasattr(obj, attr):
            home += parts[i:]
            break
        held, obj = obj, getattr(obj, attr)
        if isinstance(obj, types.ModuleType):
            home = [obj.__name__]
        elif (held is sys.modules.get('lab.trading.live')
              and re.fullmatch(r'lab\.trading\.live_\w+', str(getattr(obj, '__module__', '')))):
            # a split part's name (#2491: lab/trading/live_*.py) that live.py binds back stays live's
            home = ['lab.trading.live', attr]
        elif (inspect.isclass(obj) or inspect.isfunction(obj) or inspect.isbuiltin(obj)) \
                and isinstance(getattr(obj, '__module__', None), str) and '<' not in getattr(obj, '__qualname__', '<'):
            home = [obj.__module__, obj.__qualname__]
        else:
            home += [attr]
    found = '.'.join(home)
    return found if found != dotted else None


@functools.lru_cache(maxsize=None)
def _lab_module(dotted):
    """('trading.live', 'run') for ``lab.trading.live.run``, ('marketdata.cross', 'snapshot_many') for ``lab.marketdata.cross.snapshot_many``:
    split at the longest prefix that is a module or package under lab/; None outside lab."""
    parts = dotted.split('.')
    if parts[0] != 'lab':
        return None
    for i in range(len(parts), 1, -1):
        base = ROOT.joinpath(*parts[:i])
        if base.with_suffix('.py').is_file() or (base / '__init__.py').is_file():
            return '.'.join(parts[1:i]), '.'.join(parts[i:])
    return None


@functools.lru_cache(maxsize=None)
def _money_module(module):
    """A lab module on either of the gate's lists: MONEY_PATHS (the order core) or NOTIFY_PATHS (money paths until
    2026-10-07), so the guard's coverage did not shrink with the risk gate."""
    base = ROOT.joinpath('lab', *module.split('.'))
    path = base.with_suffix('.py') if base.with_suffix('.py').is_file() else base / '__init__.py'
    listed = [path.relative_to(ROOT).as_posix()]
    return bool(REVIEW_GATES.money_files(listed) or REVIEW_GATES.notify_files(listed))


# ---------------------------------------------------------------- the checks (each returns its violations)

def job_definitions(src, job_fns):
    """Functions (at any depth) named as a job function, the runner or the loop, or ending in ``_job``."""
    names = set(job_fns) | {'run_job', 'scheduler'}
    return [f'defines {n.name} (line {n.lineno})' for n in names_of(src).nodes
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and (n.name in names or n.name.endswith('_job'))]


def scheduler_owned(src, sched_src, job_keys):
    """Module-level names scheduler.py defines, (re)defined here; and a cadence table under any name (a dict literal
    keyed by two or more jobs, with numbers for values)."""
    sched = names_of(sched_src).tree
    owned = set()
    for n in sched.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owned.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                owned |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    out = []
    tree = names_of(src)
    for n in tree.tree.body:
        defined = set()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined = {n.name}
        elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                defined |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
        elif isinstance(n, ast.Import):  # ``import scheduler`` names the module itself
            defined = {(a.asname or a.name).split('.')[0] for a in n.names if (a.name, a.asname) != ('scheduler', None)}
        elif isinstance(n, ast.ImportFrom) and n.module != 'scheduler':
            defined = {a.asname or a.name for a in n.names}
        out += [f'defines {name}, which scheduler.py owns (line {n.lineno})' for name in sorted(defined & owned)]
    for n in tree.nodes:  # a function's ``global`` rebinding of one (``global DEV; DEV = True``), #405
        here = tree.scope(n)
        bound = ({n.id} if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)
                 else {n.name} if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                 else {(a.asname or a.name).split('.')[0] for a in n.names} if isinstance(n, (ast.Import, ast.ImportFrom))
                 else set())
        out += [f'defines {name}, which scheduler.py owns (global, line {n.lineno})' for name in sorted(bound & owned)
                if here is not tree.tree and tree._home(here, name) is tree.tree]
    for n in tree.nodes:
        if isinstance(n, ast.Dict) and n.values and all(isinstance(v, ast.Constant) and isinstance(v.value, (int, float))
                                                        and not isinstance(v.value, bool) for v in n.values):
            keyed = {k.value for k in n.keys if isinstance(k, ast.Constant)} & set(job_keys)
            if len(keyed) >= 2:
                out.append(f'a cadence table keyed by jobs (line {n.lineno})')
    return out


def _forward(names):
    """The ``getattr(scheduler, name)`` calls returned by the module-level ``__getattr__(name)``: the forward of the
    ``FORWARDED`` names, the one place service.py may hand the scheduler module on."""
    out = set()
    for fn in names.tree.body:
        if isinstance(fn, ast.FunctionDef) and fn.name == '__getattr__' and [a.arg for a in fn.args.args] == ['name']:
            for n in ast.walk(fn):
                call = n.value if isinstance(n, ast.Return) else None
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == 'getattr' \
                        and not call.keywords and [ast.dump(a) for a in call.args] == [
                            ast.dump(ast.Name('scheduler', ast.Load())), ast.dump(ast.Name('name', ast.Load()))]:
                    out.add(call)
    return out


def scheduler_uses(src):
    """Every use of the scheduler module, under any name, outside ``SCHEDULER_API`` (``__getattr__``'s
    ``return getattr(scheduler, name)`` excepted)."""
    names = names_of(src)
    forward = _forward(names)
    out = []
    for n in names.nodes:
        if isinstance(n, ast.Import):
            out += [f'import scheduler as {a.asname} (line {n.lineno})' for a in n.names if a.name == 'scheduler' and a.asname]
        elif isinstance(n, ast.ImportFrom) and n.module == 'scheduler':
            out += [f'from scheduler import {a.name} (line {n.lineno})' for a in n.names if a.name not in SCHEDULER_API]
    for node, targets in names.chains():
        for t in sorted(targets):
            if t == 'scheduler':
                if names.parent.get(node) not in forward:
                    out.append(f'scheduler passed on as a value (line {node.lineno})')
            elif t.startswith('scheduler.') and t.split('.')[1] not in SCHEDULER_API:
                out.append(f"scheduler.{t.split('.')[1]} (line {node.lineno})")
    return out


DYNAMIC = frozenset({'eval', 'exec', 'compile', 'globals', 'locals', 'vars', '__import__', '__builtins__', 'importlib'})
ATTR_BUILTINS = frozenset({'getattr', 'setattr', 'delattr', 'hasattr'})


def _bind_argument(names):
    """``sys.modules`` in each module-level ``scheduler.bind(sys.modules[__name__])`` statement."""
    out = set()
    for stmt in names.tree.body:
        call = stmt.value if isinstance(stmt, ast.Expr) else None
        if isinstance(call, ast.Call) and 'scheduler.bind' in names.resolve(call.func) and len(call.args) == 1 \
                and not call.keywords and isinstance(call.args[0], ast.Subscript) \
                and 'sys.modules' in names.resolve(call.args[0].value) \
                and isinstance(call.args[0].slice, ast.Name) and call.args[0].slice.id == '__name__':
            out.add(call.args[0].value)
    return out


def dynamic_access(src):
    """The ways to reach a name the other checks cannot see: ``sys.modules`` (the one ``scheduler.bind`` argument
    aside), ``importlib``, ``__import__``, ``eval``/``exec``/``compile``, ``globals()``/``locals()``/``vars()``, and
    ``getattr``/``setattr``/``delattr``/``hasattr`` with a computed name, on an imported name, or handed on
    (``__getattr__``'s forward aside), and ``from x import *``, whose names no check could resolve."""
    names = names_of(src)
    bound, forward = _bind_argument(names), _forward(names)
    out = []
    for n in names.nodes:
        if isinstance(n, ast.Import) and any(a.name.split('.')[0] == 'importlib' for a in n.names):
            out.append(f'imports importlib (line {n.lineno})')
        elif isinstance(n, ast.ImportFrom) and (n.module or '').split('.')[0] == 'importlib':
            out.append(f'imports importlib (line {n.lineno})')
        if isinstance(n, ast.ImportFrom) and any(a.name == '*' for a in n.names):
            out.append(f'from {n.module} import * (line {n.lineno})')
    for node, targets in names.chains():
        root = node
        while isinstance(root, ast.Attribute):
            root = root.value
        if any(t == 'sys.modules' or t.startswith('sys.modules.') for t in targets) and node not in bound:
            out.append(f'sys.modules (line {node.lineno})')
        if any(t.split('.')[0] == 'importlib' for t in targets):
            out.append(f'importlib (line {node.lineno})')
        elif names.builtin(root) and root.id in DYNAMIC:
            out.append(f'{root.id} (line {node.lineno})')
        if names.builtin(node) and node.id in ATTR_BUILTINS and names.called(node) not in forward:
            call = names.called(node)
            if call is None:
                out.append(f'{node.id} handed on (line {node.lineno})')
            elif len(call.args) < 2 or not (isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str)):
                out.append(f'{node.id} with a computed name (line {node.lineno})')
            elif names.resolve(call.args[0]):
                out.append(f'{node.id} on {sorted(names.resolve(call.args[0]))[0]} (line {node.lineno})')
    return out


ENV_READS = frozenset({'os.environ.get', 'os.getenv'})
ENV_WRITES = frozenset({'os.environ.setdefault', 'os.environ.pop', 'os.environ.popitem', 'os.environ.update',
                        'os.environ.clear', 'os.environ.__setitem__', 'os.environ.__delitem__', 'os.putenv', 'os.unsetenv'})


def _env(names, node, targets):
    """What an environment accessor ``node`` is (``os.environ``, ``os.environ.get``, ``os.getenv``, ...), under any name
    and through any module (``targets``, the chain's). An ``environ`` parameter (os.environ unless a test passes its own
    mapping) counts as os.environ."""
    out = set(targets)
    attrs, root = [], node
    while isinstance(root, ast.Attribute):
        attrs.append(root.attr)
        root = root.value
    if isinstance(root, ast.Name) and root.id == 'environ':
        out.add('os.environ' + ''.join('.' + a for a in reversed(attrs)))
    return {t for t in out if t in ('os.environ', 'os.environb', 'os.getenv', 'os.putenv', 'os.unsetenv')
            or t.startswith(('os.environ.', 'os.environb.'))}


def environment(src):
    """(violations, reads): environment writes, os.environ or an accessor handed on (an alias such as
    ``env = os.environ.get`` hides what is read), and each read as (name or None if computed, line, function)."""
    names = names_of(src)
    out, reads = [], []
    for node, targets in names.chains():
        env = _env(names, node, targets)
        if not env:
            continue
        up, line, where = names.parent.get(node), node.lineno, names.qualname(node)
        call = names.called(node)
        if call is not None:
            if env & ENV_WRITES:
                out.append(f'writes the environment (line {line})')
            elif env & ENV_READS:
                reads.append((call.args[0] if call.args else None, line, where))
            else:
                out.append(f'os.environ handed on (line {line})')
        elif 'os.environ' in env and isinstance(up, ast.Subscript) and up.value is node:
            if isinstance(up.ctx, ast.Load):
                reads.append((up.slice, line, where))
            else:
                out.append(f'writes the environment (line {line})')
        elif 'os.environ' in env and isinstance(up, ast.Compare) and node in up.comparators \
                and all(isinstance(op, (ast.In, ast.NotIn)) for op in up.ops):
            reads.append((up.left, line, where))
        elif isinstance(node, ast.Name) and node.id == 'environ' and not names.resolve(node):
            continue  # an ``environ`` parameter itself, handed on as a mapping
        else:
            stmt = names.statement(node)
            if isinstance(stmt, ast.Assign) and [getattr(t, 'id', None) for t in stmt.targets] == ['environ']:
                continue  # environ = os.environ if environ is None else environ
            out.append(f'os.environ handed on (line {line})')
    return out, [(k.value if isinstance(k, ast.Constant) and isinstance(k.value, str) else None, line, where)
                 for k, line, where in reads]


def env_reads(src):
    """Environment writes, accessors handed on, and reads whose variable is not a literal in ``SERVICE_ENV`` or a
    ``SERVICE_SWITCHES`` variable service.py reads directly."""
    out, reads = environment(src)
    allowed = SERVICE_ENV | {k for k, where in SERVICE_SWITCHES.items() if where}
    for key, line, _ in reads:
        if key is None:
            out.append(f'environment read with a computed name (line {line})')
        elif key not in allowed:
            out.append(f'reads {key} (line {line})')
    return out


def switch_read_sites(src):
    """{variable: the functions that read it directly} for the ``SERVICE_SWITCHES`` variables."""
    sites = defaultdict(set)
    for key, _, where in environment(src)[1]:
        if key in SERVICE_SWITCHES:
            sites[key].add(where)
    return dict(sites)


def switch_names(src):
    """String literals naming an execution switch (docstrings aside), and calls of the lab helpers that return one."""
    names = names_of(src)
    docs = _docstrings(names.nodes)
    out = [f'names {n.value} (line {n.lineno})' for n in names.nodes
           if isinstance(n, ast.Constant) and n not in docs and n.value in EXECUTION_SWITCHES]
    for n in names.nodes:
        if isinstance(n, ast.Call):
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, 'id', None)
            if name in SWITCH_HELPERS:
                out.append(f'calls {name}() (line {n.lineno})')
    return out


def money_path_refs(src):
    """Every reach into a lab module the gate lists (``_money_module``) outside ``SERVICE_MONEY_REFS``, called or not;
    such a module handed on as a value; and any attribute set on one."""
    names = names_of(src)
    out = []
    for node, targets in names.chains():
        for t in sorted(targets):
            split = _lab_module(t)
            if split is None or not _money_module(split[0]):
                continue
            module, rest = split
            first = rest.split('.')[0]
            if not isinstance(node.ctx, ast.Load):
                out.append(f'sets lab.{module}.{rest} (line {node.lineno})')
            elif not first:
                out.append(f'hands lab.{module} on as a value (line {node.lineno})')
            elif f'{module}.{first}' not in SERVICE_MONEY_REFS:
                out.append(f'reaches {module}.{first} (line {node.lineno})')
    return out


# Every method that changes a dict, list, set or bytearray in place (a test derives them from the types), and the
# attribute hooks. Called on the scheduler's state or an order path's object, each changes what the jobs read.
MUTATORS = frozenset({'append', 'extend', 'insert', 'remove', 'reverse', 'sort', 'clear', 'pop', 'popitem', 'setdefault',
                      'update', 'add', 'discard', 'difference_update', 'intersection_update', 'symmetric_difference_update',
                      '__setitem__', '__delitem__', '__iadd__', '__imul__', '__ior__', '__iand__', '__isub__', '__ixor__',
                      '__init__', '__setattr__', '__delattr__'})
BUILTIN_TYPES = frozenset({'dict', 'list', 'set', 'bytearray', 'object', 'type'})  # dict.update(JOBS, ...) and the like
OPERATOR_WRITES = frozenset({'setitem', 'delitem', 'iadd', 'iand', 'iconcat', 'ifloordiv', 'ilshift', 'imatmul', 'imod',
                             'imul', 'ior', 'ipow', 'irshift', 'isub', 'itruediv', 'ixor'})
# The shared state service.py changes itself, each with the functions that change it (pinned). None: market_read()
# serves the job's record and never stores a read (#3667), so the endpoint cannot put an older read back over the
# job's (#531/#514).
SERVICE_STATE_WRITES = {}


def _shared(dotted):
    """The object after the module's name, and the attributes read on it, for a name whose object the jobs share:
    anything in the scheduler module, or in a lab module the gate lists (``_money_module``). None for any other name."""
    if dotted.startswith('scheduler.'):
        return dotted.split('.')[1], dotted.split('.')[2:]
    split = _lab_module(dotted)
    if split and split[1] and _money_module(split[0]):
        return split[1].split('.')[0], split[1].split('.')[1:]
    return None


def state_writes(src):
    """Each change service.py makes to an object the jobs share (``_shared``), as (what, how, line, function): a set
    or ``del`` of it, its attributes or items (``scheduler.DEV = True``, ``del scheduler.DEV``, ``CADENCE['trader'] =
    5``, ``x += ...``), a call of one of its ``MUTATORS`` (``CADENCE.update(...)``, ``JOBS.clear()``), and anywhere a
    builtin type's or ``operator``'s mutator taken unbound (``dict.update(JOBS, ...)``). The object is followed through
    what still holds it: its items and attributes, its methods' results (``JOBS['x'].get('value')``), ``a or b``,
    ``a if c else b``, the names it is assigned to or looped over (``job = JOBS['hedge']``, ``for name, job in
    JOBS.items()``), the parameters of this file's functions it is passed to, and their results when they return it.
    A value handed to a function outside this file is outside the checks, as display modules are (#405)."""
    names = names_of(src)
    defs = defaultdict(list)  # (scope, name) -> the functions bound to it there
    for n in names.nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs[(names._home(names.scope(n), n.name), n.name)].append(n)
    held, returning, writes = set(), set(), {}

    def write(node, what, how):
        writes[id(node), how] = (what, how, node.lineno, names.qualname(node))

    def hold(target):  # the names an assignment, a loop or a ``with`` binds to a shared value (not ``g`` in ``g[k] = v``)
        held.update((names._home(names.scope(n), n.id), n.id) for n in ast.walk(target)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))

    def called_defs(call):  # this file's functions a call can run
        f = call.func
        return defs.get((names.binder(f.id, names.scope(f)), f.id), []) if isinstance(f, ast.Name) else []

    def follow(expr):
        """Up from a shared value through what still holds it, recording each change; the outermost holder."""
        while True:
            up = names.parent.get(expr)
            if isinstance(up, (ast.Subscript, ast.Attribute)) and up.value is expr:
                if not isinstance(up.ctx, ast.Load):
                    return write(up, ast.unparse(up), 'set' if isinstance(up.ctx, ast.Store) else 'deleted')
                if isinstance(up, ast.Attribute) and up.attr in MUTATORS:
                    return write(up, ast.unparse(expr), f'.{up.attr}()')
                up = names.called(up) or up
            elif isinstance(up, ast.NamedExpr) and up.value is expr:
                hold(up.target)
            elif not (isinstance(up, (ast.BoolOp, ast.Starred)) or isinstance(up, ast.IfExp) and up.test is not expr):
                return expr
            expr = up

    def bind(top):
        """What a shared value's outermost holder is bound to: names, parameters, or its function's result."""
        up = names.parent.get(top)
        if isinstance(up, (ast.Assign, ast.AnnAssign)) and up.value is top:
            for t in (up.targets if isinstance(up, ast.Assign) else [up.target]):
                hold(t)
        elif isinstance(up, (ast.For, ast.AsyncFor, ast.comprehension)) and up.iter is top:
            hold(up.target)
        elif isinstance(up, ast.withitem) and up.context_expr is top and up.optional_vars is not None:
            hold(up.optional_vars)
        elif isinstance(up, (ast.Tuple, ast.List)) and isinstance(names.parent.get(up), ast.Assign) \
                and names.parent[up].value is up:
            i = next(i for i, e in enumerate(up.elts) if e is top)
            for t in names.parent[up].targets:
                hold(t.elts[i] if isinstance(t, (ast.Tuple, ast.List)) and len(t.elts) == len(up.elts) else t)
        elif isinstance(up, ast.Return):
            fn = up
            while fn is not None and not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn = names.parent.get(fn)
            returning.add(fn)
        elif isinstance(up, ast.Call) and up.func is not top:
            for fn in called_defs(up):
                a = fn.args
                params = [p.arg for p in a.posonlyargs + a.args]
                varargs, kwargs = [a.vararg.arg] if a.vararg else [], [a.kwarg.arg] if a.kwarg else []
                every = params + [p.arg for p in a.kwonlyargs] + varargs + kwargs
                for i, arg in enumerate(up.args):
                    if arg is top:
                        held.update((fn, p) for p in (every if isinstance(arg, ast.Starred) else params[i:i + 1] or varargs))
                for kw in up.keywords:
                    if kw.value is top:
                        held.update((fn, p) for p in (every if kw.arg is None else [kw.arg] if kw.arg in every else kwargs))

    for _ in range(20):  # to a fixed point: a held name can be passed on, assigned again or returned
        size = len(held), len(returning)
        for node, targets in names.chains():
            found = [s for s in map(_shared, sorted(targets)) if s]
            if not found:
                continue
            if not isinstance(node.ctx, ast.Load):
                write(node, ast.unparse(node), 'set' if isinstance(node.ctx, ast.Store) else 'deleted')
                continue
            mutator = next((a for _, attrs in found for a in attrs if a in MUTATORS), None)
            if mutator:
                write(node, ast.unparse(node.value if getattr(node, 'attr', None) == mutator else node), f'.{mutator}()')
                continue
            top = follow(names.called(node) if any(attrs for _, attrs in found) and names.called(node) else node)
            if top is not None:
                bind(top)
        for n in names.nodes:
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                home, call = names.binder(n.id, names.scope(n)), names.called(n)
                if (home, n.id) in held or call is not None and set(called_defs(call)) & returning:
                    top = follow(n if (home, n.id) in held else call)
                    if top is not None:
                        bind(top)
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                t = n.target
                if (names._home(names.scope(t), t.id), t.id) in held or any(map(_shared, names.resolve(t))):
                    write(n, t.id, 'augmented assignment')
        if (len(held), len(returning)) == size:
            break
    for n in names.nodes:
        if isinstance(n, ast.Attribute) and names.builtin(n.value) and n.value.id in BUILTIN_TYPES and n.attr in MUTATORS:
            write(n, ast.unparse(n), 'unbound')
    for node, targets in names.chains():
        for t in sorted(targets):
            module, _, fn = t.rpartition('.')
            if module in ('operator', '_operator') and fn.strip('_') in OPERATOR_WRITES:
                write(node, t, 'unbound')
    return sorted(writes.values(), key=lambda w: (w[2], w[0], w[1]))


def shared_writes(src):
    """The changes ``state_writes`` finds that ``SERVICE_STATE_WRITES`` does not list for their function."""
    return [f'mutates {what} ({how}, line {line})' for what, how, line, where in state_writes(src)
            if where not in SERVICE_STATE_WRITES.get(f'{what} ({how})', ())]


def state_write_sites(src):
    """{'what (how)': the functions that make that change} for every change ``state_writes`` finds."""
    sites = defaultdict(set)
    for what, how, _, where in state_writes(src):
        sites[f'{what} ({how})'].add(where)
    return dict(sites)


SELF_MODULES = frozenset({'service', '__main__'})  # production runs service.py as __main__
# What starts a process or runs code these checks cannot read: a second interpreter could import the scheduler afresh.
OUTSIDE = frozenset({'subprocess', '_posixsubprocess', 'runpy', 'multiprocessing', 'concurrent.futures.process',
                     'asyncio.subprocess', 'pty', 'ctypes', 'code', 'codeop'})
OS_PROCESS = re.compile(r'(os|posix|nt)\.(system|popen|exec\w*|spawn\w*|fork\w*|posix_spawn\w*|startfile)$')


def _outside(dotted):
    return bool(OS_PROCESS.match(dotted)) or any(dotted == m or dotted.startswith(m + '.') for m in OUTSIDE)


def side_entrances(src):
    """The ways into the jobs around the name checks (#405): service.py importing itself (``import service``, ``from
    __main__ import JOB_FNS``: its ``__getattr__`` forwards the jobs, and production runs it as ``__main__``) or a second
    copy of a terminal module (``terminal.scheduler`` would be a second scheduler, with its own ``start``); a process
    or code the checks cannot read (``subprocess``, ``os.system``, ``runpy``, ``multiprocessing``, ``ctypes``); and an
    import in a class body, whose names become class attributes that no check follows."""
    names = names_of(src)
    out = []
    for n in names.nodes:
        if not isinstance(n, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(names.scope(n), ast.ClassDef):
            out.append(f'imports in a class body (line {n.lineno})')
        mods = ([a.name for a in n.names] if isinstance(n, ast.Import) else
                [] if n.level else [n.module] + [f'{n.module}.{a.name}' for a in n.names])
        again = next((m for m in mods if m.split('.')[0] in SELF_MODULES | {'terminal'}), None)
        if again:
            out.append(f'imports {again}: this module again, or a second copy of a terminal module (line {n.lineno})')
        out += [f'imports {m}, which runs code outside these checks (line {n.lineno})' for m in mods if _outside(m)]
    for node, targets in names.chains():
        out += [f'reaches {t}, which runs code outside these checks (line {node.lineno})' for t in sorted(targets)
                if _outside(t)]
    return out


def lab_refs(src, calls_only=False):
    """``module.name`` (module relative to lab) for every name chain that resolves into lab, called or (unless
    ``calls_only``) not: ``from lab.trading import perps as p``: p.x is trading.perps.x; ``from lab.trading.live import run``: run is trading.live.run."""
    names = names_of(src)
    out = set()
    for node, targets in names.chains():
        if calls_only and names.called(node) is None:
            continue
        for t in targets:
            split = _lab_module(t)
            if split and split[1]:
                out.add(f"{split[0]}.{split[1].split('.')[0]}")
    return out


def lab_calls(src):
    return lab_refs(src, calls_only=True)


def job_entry_points(src, sched_src):
    """lab names this file reaches that the jobs call, beyond ``SHARED_READS``: an order, hedge, probe, scan or sync."""
    return [f'calls {c}, which only the jobs call' for c in sorted((lab_refs(src) & lab_calls(sched_src)) - SHARED_READS)]


MAIN_GUARD = ast.dump(ast.parse("__name__ == '__main__'", mode='eval').body)


def start_and_bind(src):
    """Exactly one ``scheduler.start(stop)``, a statement of ``main``'s own body, and exactly one
    ``scheduler.bind(sys.modules[__name__])`` at module level; neither handed on. ``main`` itself is used once: its
    call under ``if __name__ == '__main__':`` (#405). A second start would run every order job twice; since #405
    ``scheduler.start`` also refuses one at runtime."""
    names = names_of(src)
    guards = [s for s in names.tree.body if isinstance(s, ast.If) and ast.dump(s.test) == MAIN_GUARD]
    mains = [n for n in names.nodes if isinstance(n, ast.Name) and n.id == 'main' and isinstance(n.ctx, ast.Load)
             and names.binder('main', names.scope(n)) is names.tree]
    runs = [n for n in mains if names.called(n) is not None and any(names.statement(n) in g.body for g in guards)]
    mains_out = [] if len(mains) == len(runs) == 1 else [
        f"main: {len(mains)} use(s) (line {', '.join(str(n) for n in sorted(n.lineno for n in mains))}); exactly one, "
        f"main() under if __name__ == '__main__'"]
    main = next((n for n in names.tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main'), None)
    calls = {'scheduler.start': [], 'scheduler.bind': []}
    out = []
    for node, targets in names.chains():
        for kind in calls.keys() & targets:
            call = names.called(node)
            if call is None:
                out.append(f'{kind} handed on (line {node.lineno})')
            else:
                calls[kind].append(call)

    starts = [c for c in calls['scheduler.start'] if main is not None and names.statement(c) in main.body
              and not c.keywords and len(c.args) == 1 and isinstance(c.args[0], ast.Name) and c.args[0].id == 'stop']
    bound = _bind_argument(names)
    binds = [c for c in calls['scheduler.bind'] if len(c.args) == 1 and isinstance(c.args[0], ast.Subscript)
             and c.args[0].value in bound]
    if len(calls['scheduler.start']) != 1 or len(starts) != 1:
        lines = ', '.join(str(c.lineno) for c in calls['scheduler.start'])
        out.append(f'scheduler.start: {len(calls["scheduler.start"])} call(s) (line {lines}); exactly one, '
                   f'scheduler.start(stop) in main()\'s own body')
    if len(calls['scheduler.bind']) != 1 or len(binds) != 1:
        lines = ', '.join(str(c.lineno) for c in calls['scheduler.bind'])
        out.append(f'scheduler.bind: {len(calls["scheduler.bind"])} call(s) (line {lines}); exactly one, '
                   f'scheduler.bind(sys.modules[__name__]) at module level')
    return out + mains_out


JOB_FN_NAMES = frozenset(f.__name__ for f in scheduler.JOB_FNS.values())  # trader, scanners_job, preview, ...


# Every check, in order; each takes (src, sched_src) and returns its violations.
CHECKS = (lambda src, sched_src: job_definitions(src, JOB_FN_NAMES),
          lambda src, sched_src: scheduler_owned(src, sched_src, scheduler.JOB_FNS),
          lambda src, sched_src: scheduler_uses(src), lambda src, sched_src: dynamic_access(src),
          lambda src, sched_src: env_reads(src), lambda src, sched_src: switch_names(src),
          lambda src, sched_src: money_path_refs(src), job_entry_points, lambda src, sched_src: start_and_bind(src),
          lambda src, sched_src: shared_writes(src), lambda src, sched_src: side_entrances(src))


def all_violations(src, sched_src=SCHEDULER):
    return [v for check in CHECKS for v in check(src, sched_src)]


def caught(src, expect, sched_src=SCHEDULER):
    """Whether any violation in ``all_violations(src)`` contains ``expect``, the same answer, but it stops at the first
    check that reports it (each check re-analyses the whole of service.py, so the Mutations below would otherwise run
    all of them on every snippet: about 80 s of the lab suite in ci)."""
    return any(expect in v for check in CHECKS for v in check(src, sched_src))


# ---------------------------------------------------------------- the tests

class ServiceHoldsNoScheduler(unittest.TestCase):
    def test_service_defines_no_job_runner_or_loop(self):
        self.assertEqual(job_definitions(SERVICE, JOB_FN_NAMES), [])
        self.assertEqual({f.__module__ for f in scheduler.JOB_FNS.values()}, {'scheduler'})
        for name in ('run_job', 'scheduler', 'start', 'paused', 'switch_settings', 'perps_venue'):
            self.assertEqual(getattr(scheduler, name).__module__, 'scheduler', name)

    def test_service_defines_no_cadence_and_nothing_else_the_scheduler_owns(self):
        self.assertEqual(scheduler_owned(SERVICE, SCHEDULER, scheduler.JOB_FNS), [])

    def test_service_reaches_the_scheduler_only_through_its_display_names(self):
        self.assertEqual(scheduler_uses(SERVICE), [])
        self.assertEqual(dynamic_access(SERVICE), [])

    def test_service_starts_and_binds_the_scheduler_exactly_once(self):
        self.assertEqual(start_and_bind(SERVICE), [])

    def test_service_reads_no_execution_switch_and_writes_no_environment(self):
        self.assertEqual(env_reads(SERVICE), [])
        self.assertEqual(switch_names(SERVICE), [])
        self.assertFalse(SERVICE_ENV & EXECUTION_SWITCHES)
        self.assertFalse(SERVICE_ENV & set(SERVICE_SWITCHES))
        self.assertLessEqual(set(scheduler.switch_settings()), EXECUTION_SWITCHES)  # the Settings page's list is covered

    def test_the_switches_service_still_reads_are_the_listed_ones(self):
        self.assertEqual(switch_read_sites(SERVICE), {k: v for k, v in SERVICE_SWITCHES.items() if v})
        refs = lab_refs(SERVICE)
        self.assertLessEqual({'trading.safety.staging_boot_check', 'trading.safety.staging', 'analyst.documents.save', 'analyst.documents.validate'}, refs)
        names = names_of(SERVICE)
        reached = set().union(*(t for _, t in names.chains()))
        self.assertIn('replay.Lifecycle', reached)

    def test_service_changes_no_shared_state_but_the_listed_write_and_has_no_side_entrance(self):
        self.assertEqual(shared_writes(SERVICE), [])
        self.assertEqual(state_write_sites(SERVICE), SERVICE_STATE_WRITES)  # the list holds nothing service.py no longer does
        self.assertEqual(side_entrances(SERVICE), [])

    def test_the_mutators_are_every_in_place_method_of_the_builtin_containers(self):
        readers = {'fromkeys', 'copy', '__reversed__', '__alloc__', '__release_buffer__'}  # only on the mutable type
        for mutable, frozen in ((dict, types.MappingProxyType), (list, tuple), (set, frozenset), (bytearray, bytes)):
            self.assertLessEqual(set(dir(mutable)) - set(dir(frozen)) - readers, MUTATORS, mutable.__name__)

    def test_service_reaches_money_paths_only_through_the_listed_names(self):
        self.assertEqual(money_path_refs(SERVICE), [])
        money = {r for r in lab_refs(SERVICE) if _money_module(r.rsplit('.', 1)[0])}
        self.assertEqual(money, SERVICE_MONEY_REFS)  # the list holds nothing service.py no longer uses

    def test_a_name_live_binds_back_from_a_split_part_stays_lives(self):
        # #2491: after a move, live.run_summary is a function of lab/trading/live_errors.py; service.py still reaches
        # it as lab.trading.live.run_summary, the name SERVICE_MONEY_REFS lists
        from lab.trading import live
        part = types.ModuleType('lab.trading.live_probe')
        exec('def probe():\n    return 1\n', part.__dict__)
        with patch.dict(sys.modules, {'lab.trading.live_probe': part}), \
                patch.object(live, 'probe', part.probe, create=True):
            self.assertIsNone(through_modules('lab.trading.live.probe'))

    def test_service_calls_no_job_entry_point(self):
        self.assertEqual(job_entry_points(SERVICE, SCHEDULER), [])
        for call in ('trading.live.run', 'trading.perps.cycle', 'predmarkets.kalshi_perps.hedge_cycle',
                     'predmarkets.kalshi_perps.unwind_cycle', 'trading.probe.run_due',
                     'scanners.engine.run_all', 'accounting.ledger.sync', 'core.backup.nightly'):
            self.assertIn(call, lab_calls(SCHEDULER), call)  # the checks read the real entry points, not stale names
        self.assertLessEqual(SHARED_READS, lab_calls(SCHEDULER))  # each allowed shared call is one the jobs make

    def test_the_guard_the_scheduler_and_the_service_are_notify_paths(self):
        # User decision 2026-10-07: RISK only for the order core; these three print a risk notice instead.
        for path in ('terminal/scheduler.py', 'tests/test_scheduler_split.py', 'terminal/service.py'):
            self.assertEqual(REVIEW_GATES.money_files([path]), [], path)
            self.assertEqual(REVIEW_GATES.notify_files([path]), [path], path)
        self.assertFalse(REVIEW_GATES.is_test_file('terminal/scheduler.py'))
        self.assertFalse(REVIEW_GATES.is_test_file('terminal/service.py'))
        self.assertTrue(REVIEW_GATES.is_test_file('tests/test_scheduler_split.py'))
        for module in ('trading.live', 'trading.perps', 'predmarkets.kalshi_trader', 'predmarkets.kalshi_perps',
                       'predmarkets.kalshi_account', 'predmarkets.paper_book', 'trading.probe', 'trading.safety',
                       'analyst.documents', 'scanners.engine', 'venues', 'venues.alpaca'):
            self.assertTrue(_money_module(module), module)  # the order paths money_path_refs covers


class Mutations(unittest.TestCase):
    """Each check fails on service.py with the kind of line it guards against added back."""

    def assertCaught(self, snippet, expect):
        src = SERVICE + '\n\n' + snippet + '\n'
        if not caught(src, expect):
            self.fail((snippet, all_violations(src)))

    def test_a_job_the_runner_or_the_loop(self):
        self.assertCaught('def hedge_job():\n    pass', 'defines hedge_job')
        self.assertCaught('def trader():\n    pass', 'defines trader')
        self.assertCaught('def nightly_job():\n    pass', 'defines nightly_job')
        self.assertCaught('def run_job(name, fn):\n    fn()', 'defines run_job')
        self.assertCaught('def scheduler(stop):\n    pass', 'defines scheduler')

    def test_a_cadence_or_job_table(self):
        self.assertCaught("CADENCE = {'trader': 60}", 'defines CADENCE')
        self.assertCaught("JOB_FNS = {}", 'defines JOB_FNS')
        self.assertCaught("EVERY = {'trader': 30, 'hedge': 30}", 'a cadence table')
        self.assertCaught("from lab.trading.live import run as trader", 'defines trader')
        self.assertCaught("DEV = True", 'defines DEV')
        self.assertCaught("DATA = Path('/tmp/other')", 'defines DATA')

    def test_the_scheduler_internals(self):
        self.assertCaught('from scheduler import run_job', 'from scheduler import run_job')
        self.assertCaught('FNS = scheduler.JOB_FNS', 'scheduler.JOB_FNS')
        self.assertCaught("def go():\n    scheduler.hedge_job()", 'scheduler.hedge_job')
        self.assertCaught('import scheduler as s', 'import scheduler as s')
        self.assertCaught("def go():\n    import scheduler as s\n    s.hedge_job()", 'scheduler.hedge_job')
        self.assertCaught("threading.Thread(target=scheduler.scheduler).start()", 'scheduler.scheduler')
        self.assertCaught("x = getattr(scheduler, 'trader')", 'scheduler passed on')
        self.assertCaught("def go():\n    s = scheduler\n    return s.trader()", 'scheduler.trader')

    def test_a_switch_read_or_an_environment_write(self):
        self.assertCaught("EXECUTE = os.environ.get('LAB_LIVE_EXECUTE') == '1'", 'reads LAB_LIVE_EXECUTE')
        self.assertCaught("H = os.environ['KALSHI_HEDGE']", 'reads KALSHI_HEDGE')
        self.assertCaught("P = os.getenv('DESK_PAUSE')", 'reads DESK_PAUSE')
        self.assertCaught("D = os.environ.get('DESK_ENV') == 'dev'", 'reads DESK_ENV')
        self.assertCaught("V = Path(os.environ.get('DESK_DATA_DIR', '/app'))", 'reads DESK_DATA_DIR')
        self.assertCaught("S = 'OKX_PERPS_TRADE' in os.environ", 'reads OKX_PERPS_TRADE')
        self.assertCaught("def f(name):\n    return os.environ.get(name)", 'computed name')
        self.assertCaught("env = os.environ.get", 'os.environ handed on')
        self.assertCaught("E = dict(os.environ)", 'os.environ handed on')
        self.assertCaught("import os as o\nX = o.environ.get('LAB_LIVE_EXECUTE')", 'reads LAB_LIVE_EXECUTE')
        self.assertCaught("from os import getenv as g\nX = g('PERPS_VENUE')", 'reads PERPS_VENUE')
        self.assertCaught("os.environ.update(LAB_LIVE_DIR='/tmp/other')", 'writes the environment')
        self.assertCaught("del os.environ['LAB_LIVE_DIR']", 'writes the environment')
        self.assertCaught("os.putenv('LAB_LIVE_DIR', '/tmp/other')", 'writes the environment')
        self.assertCaught("SETTINGS = {'PERPS_BUDGET_USD': 1}", 'names PERPS_BUDGET_USD')
        self.assertCaught("def f():\n    from lab.trading import perps\n    return perps.trading_enabled('okx')", 'calls trading_enabled()')
        self.assertCaught("def f():\n    from lab.predmarkets import kalshi_perps as k\n    return k.unwind_enabled()", 'calls unwind_enabled()')

    def test_a_job_entry_point(self):
        self.assertCaught("def f():\n    from lab.trading import live\n    return live.run()", 'calls trading.live.run')
        self.assertCaught("def f():\n    from lab.trading import perps as p\n    return p.cycle(execute=True)", 'calls trading.perps.cycle')
        self.assertCaught("def f():\n    from lab.scanners.engine import run_all\n    return run_all()", 'calls scanners.engine.run_all')
        self.assertCaught("def f():\n    from lab.accounting.ledger import sync\n    return sync()", 'calls accounting.ledger.sync')
        self.assertCaught("def f():\n    from lab.core import backup\n    threading.Thread(target=backup.nightly).start()",
                          'calls core.backup.nightly')

    def test_what_the_risk_review_of_391_found_unflagged(self):
        """Each snippet the #391 risk review appended to service.py, where every check came back empty."""
        for snippet, expect in (
                ('from lab.trading.live import run\nrun()', 'reaches trading.live.run'),
                ('def f():\n    from lab.trading.live import run\n    return run()', 'reaches trading.live.run'),
                ('import lab.trading.live\nlab.trading.live.run()', 'reaches trading.live.run'),
                ('import lab.trading.live as L\nL.run()', 'reaches trading.live.run'),
                ("sys.modules['scheduler'].JOB_FNS['trader']()", 'sys.modules'),
                ("importlib.import_module('scheduler').hedge_job()", 'importlib'),
                ("import importlib\nimportlib.import_module('scheduler').hedge_job()", 'imports importlib'),
                ("__import__('scheduler').hedge_job()", '__import__'),
                ("from os import environ as E\nE.get('LAB_' + 'LIVE_EXECUTE')", 'computed name'),
                ("from os import environ as E\nX = E.get('LAB_LIVE_EXECUTE')", 'reads LAB_LIVE_EXECUTE'),
                ('scheduler.start(threading.Event(), DATA)', 'scheduler.start: 2 call(s)'),
                ('def again():\n    scheduler.start(threading.Event())', 'scheduler.start: 2 call(s)'),
                ('scheduler.bind(sys.modules[__name__])', 'scheduler.bind: 2 call(s)'),
                ("os.environ.setdefault('LAB_LIVE_DIR', '/tmp/other')", 'writes the environment'),
                ("os.environ['LAB_LIVE_DIR'] = '/tmp/other'", 'writes the environment'),
                ("getattr(perps, 'cy' + 'cle')(execute=True)", 'getattr with a computed name'),
                ("from lab.trading import perps\ngetattr(perps, 'cycle')(execute=True)", 'getattr on lab.trading.perps'),
                # order functions the jobs do not call directly
                ('def f():\n    from lab.trading import live\n    return live.Alpaca().order({})', 'reaches trading.live.Alpaca'),
                ('def f():\n    from lab.trading import live\n    return live._send(None, {}, {}, "entry", "now", None)', 'reaches trading.live._send'),
                ('def f():\n    from lab.predmarkets import kalshi_trader\n    return kalshi_trader.place()',
                 'reaches predmarkets.kalshi_trader.place'),
                ('def f():\n    from lab.predmarkets import kalshi_account\n    return kalshi_account.Kalshi().order()',
                 'reaches predmarkets.kalshi_account.Kalshi'),
                ('def f():\n    from lab.venues import alpaca\n    return alpaca.place()', 'reaches venues.alpaca.place'),
                ('def f():\n    from lab.trading import probe\n    return probe.round_trip()', 'reaches trading.probe.round_trip'),
                ('def f():\n    from lab.trading import live\n    go = live.run\n    return go()', 'reaches trading.live.run'),
                ("def f():\n    from lab.trading import live\n    live.STATE_DIR = '/tmp/other'", 'sets lab.trading.live.STATE_DIR'),
                ('def f():\n    from lab.trading import live\n    return helper(live)', 'hands lab.trading.live on as a value'),
                ('F = eval("scheduler.trader")', 'eval'),
                ('from lab.trading.live import *\nrun()', 'from lab.trading.live import *'),
                ("def __getattr__(name):\n    return getattr(scheduler, 'tra' + name)", 'getattr with a computed name'),
                ("T = globals()['scheduler']", 'globals')):
            with self.subTest(snippet=snippet):
                self.assertCaught(snippet, expect)

    def test_what_405_lists(self):
        """#405, from the risk delta review of #391: each snippet it lists, at module level and inside a function."""
        for line, expect in (
                # 1. writes to the scheduler's state through the names service.py may use
                ('scheduler.DEV = True', 'mutates scheduler.DEV (set'),
                ('del scheduler.DEV', 'mutates scheduler.DEV (deleted'),
                ('scheduler.paused = lambda: True', 'mutates scheduler.paused (set'),
                ("CADENCE['trader'] = 5", "mutates CADENCE['trader'] (set"),
                ('CADENCE.update(trader=5)', 'mutates CADENCE (.update()'),
                ('JOBS.clear()', 'mutates JOBS (.clear()'),
                # 2. a second main(): its scheduler.start is the one main() already makes
                ('main()', 'main: 2 use(s)'),
                # 3. service.py importing itself: its __getattr__ forwards the jobs (production runs it as __main__)
                ('import service\nservice.hedge_job()', 'imports service'),
                ('from __main__ import JOB_FNS', 'imports __main__'),
                # 4. process spawns, class-body imports, and order paths reached as attributes of other modules
                ("import subprocess\nsubprocess.run([sys.executable, 'terminal/scheduler.py'])", 'imports subprocess'),
                ("os.system('python3 terminal/scheduler.py')", 'reaches os.system'),
                ("import runpy\nrunpy.run_path('terminal/scheduler.py')", 'imports runpy'),
                ('class K:\n    from lab.trading import live\n\nK.live.run()', 'imports in a class body'),
                ('from lab.desk import regime\nregime.intel_mod.run([], seen=None)', 'reaches desk.intel.run'),
                ("replay.os.environ['LAB_LIVE_DIR'] = '/tmp/other'", 'writes the environment'),
                ("X = replay.os.environ.get('DESK_DATA_DIR')", 'reads DESK_DATA_DIR')):
            for snippet in (line, 'def f():\n    ' + line.replace('\n', '\n    ')):
                with self.subTest(snippet=snippet):
                    self.assertCaught(snippet, expect)

    def test_a_write_through_what_holds_the_shared_state(self):
        """#405: the scheduler's objects and the order paths' are followed through names, loops, this file's functions
        and unbound mutators; a function's ``global`` rebinding and a second main() are caught too."""
        for snippet, expect in (
                ("def f():\n    job = JOBS['hedge']\n    job['value'] = None", "mutates job['value'] (set"),
                ('def f():\n    for name, job in JOBS.items():\n        job.update(value=None)', 'mutates job (.update()'),
                ('def f():\n    [job.clear() for job in JOBS.values()]', 'mutates job (.clear()'),
                ("def f():\n    c = CADENCE\n    c |= {'trader': 5}", 'mutates c (augmented assignment'),
                ("def f():\n    jobs = scheduler.JOBS\n    jobs.pop('trader')", 'mutates jobs (.pop()'),
                ("def f():\n    held = (JOBS['account']['value'] or {}).get('positions')\n    held.append({})",
                 'mutates held (.append()'),
                ('def f():\n    update = CADENCE.update\n    update(trader=5)', 'mutates CADENCE (.update()'),
                ("def f():\n    del JOBS['trader']", "mutates JOBS['trader'] (deleted"),
                ("def f():\n    HISTORY['error'] = None", "mutates HISTORY['error'] (set"),
                ("def f():\n    scheduler.JOBS['trader']['value'] = None", "mutates scheduler.JOBS['trader']['value'] (set"),
                ("def reset(job):\n    job['error'] = None\n\ndef f():\n    reset(JOBS['trader'])", "mutates job['error'] (set"),
                ("def current():\n    return JOBS['trader']\n\ndef f():\n    current()['value'] = None",
                 "mutates current()['value'] (set"),
                ('def f():\n    dict.update(JOBS, trader={})', 'mutates dict.update (unbound'),
                ("def f():\n    import operator\n    operator.setitem(CADENCE, 'trader', 5)", 'mutates operator.setitem (unbound'),
                ("def f():\n    from lab.trading import perps\n    perps.VENUES['okx'] = {}", "mutates perps.VENUES['okx'] (set"),
                ('def f():\n    from lab.trading import perps\n    perps.VENUES.clear()', 'mutates perps.VENUES (.clear()'),
                ("def market_read():\n    JOBS['trader'].update(value=None)", "mutates JOBS['trader'] (.update()"),
                ('def f():\n    global DEV\n    DEV = True', 'defines DEV, which scheduler.py owns (global'),
                ('def again():\n    main()', 'main: 2 use(s)'),
                ('threading.Thread(target=main).start()', 'main: 2 use(s)'),
                ("if __name__ == '__main__':\n    main()", 'main: 2 use(s)'),
                ("def f():\n    from __main__ import JOB_FNS as J\n    J['trader']()", 'imports __main__'),
                ('def f():\n    import __main__\n    return __main__.hedge_job()', 'imports __main__'),
                ('import terminal.scheduler as second\nsecond.start(threading.Event())', 'imports terminal.scheduler'),
                ('def f():\n    from terminal import scheduler as second\n    second.start(threading.Event())', 'imports terminal'),
                ("def f():\n    from os import system as run\n    run('python3 terminal/scheduler.py')", 'reaches os.system'),
                ("def f():\n    import multiprocessing\n    multiprocessing.Process(target=print).start()",
                 'reaches multiprocessing.Process'),
                ('class K:\n    import scheduler\n\nK.scheduler.start(threading.Event())', 'imports in a class body'),
                ("def f():\n    return traceback.sys.modules['scheduler'].trader()", 'sys.modules'),
                ("def f():\n    threading._os.environ['LAB_LIVE_DIR'] = '/tmp/other'", 'writes the environment')):
            with self.subTest(snippet=snippet):
                self.assertCaught(snippet, expect)

    def test_a_local_that_shadows_a_module_is_not_the_module(self):
        # resources() keeps a Path called ``live`` while other functions import lab.trading.live: scopes are kept apart.
        src = "def f():\n    from lab.trading import live\n    return live._journal()\n\ndef g():\n    live = Path('.')\n    return live.glob('*')\n"
        self.assertEqual(money_path_refs(src), [])
        self.assertEqual(money_path_refs(src.replace('_journal', 'run')), ['reaches trading.live.run (line 3)'])

    def test_the_shipped_file_is_clean(self):
        self.assertEqual(all_violations(SERVICE), [])


class SplitKeepsBehaviour(unittest.TestCase):
    """What the split must not change: the same jobs, order, cadences, state shape, loop and start-up."""

    def setUp(self):
        once = patch.object(scheduler, '_WORKER', None)  # scheduler.start starts one loop per process (#405)
        once.start()
        self.addCleanup(once.stop)

    def test_jobs_order_cadences_and_state_shape(self):
        self.assertEqual(list(scheduler.JOB_FNS), JOB_ORDER)
        self.assertEqual(scheduler.CADENCE, CADENCES)
        self.assertEqual(set(scheduler.JOBS), set(JOB_ORDER))
        for name, job in scheduler.JOBS.items():
            self.assertEqual(set(job), set(JOB_STATE) | ({'running'} if name in BACKGROUND_JOBS else set())
                             | ({'restored'} if name in WARM_JOBS else set()), name)
        self.assertEqual(set(scheduler.WARM_JOBS), WARM_JOBS)

    def test_every_job_declares_its_class(self):
        """#3670: JOB_CLASS is the one declaration of the jobs (JOBS is built from it), and every job that runs or has a
        cadence states ``critical`` or ``support``; the critical set is pinned to its basis in the code."""
        self.assertEqual(set(scheduler.JOB_CLASS), set(scheduler.JOB_FNS))
        self.assertEqual(set(scheduler.JOB_CLASS), set(scheduler.CADENCE))
        self.assertEqual(set(scheduler.JOB_CLASS), set(scheduler.JOBS))
        self.assertLessEqual(set(scheduler.JOB_CLASS.values()), {scheduler.CRITICAL, scheduler.SUPPORT})
        self.assertEqual({n for n, c in scheduler.JOB_CLASS.items() if c == scheduler.CRITICAL},
                         {'trader', 'account', 'probes', 'hedge', 'scanners', 'ledger'})
        self.assertLessEqual(set(scheduler.FIRST), {n for n, c in scheduler.JOB_CLASS.items() if c == scheduler.CRITICAL})
        self.assertFalse(set(scheduler.WARM_JOBS) & {n for n, c in scheduler.JOB_CLASS.items() if c == scheduler.CRITICAL})

    def test_every_job_has_a_row_label(self):
        """#3673: a declared job without a label would run without an /api/system row, out of the System page and the
        alerts ``jobs`` class (drift and markets were); every label is distinct, as the alert item keys are."""
        self.assertEqual(set(scheduler.JOB_LABEL), set(scheduler.JOB_CLASS))
        self.assertEqual(len(set(scheduler.JOB_LABEL.values())), len(scheduler.JOB_LABEL))

    def test_the_terminal_shares_the_scheduler_state_and_forwards_only_the_listed_names(self):
        for name in ('JOBS', 'CADENCE', 'HISTORY', 'DEV'):
            self.assertIs(getattr(service, name), getattr(scheduler, name), name)
        self.assertIs(service.now_iso, scheduler.now_iso)
        self.assertIs(scheduler.VIEWS, service)  # bound at import: the jobs build on the terminal's projections
        self.assertEqual(service.FORWARDED, FORWARD)
        for name in FORWARD:
            self.assertIs(getattr(service, name), getattr(scheduler, name), name)  # ci.yml and the tests read service.<name>
        own = set(vars(service))
        others = {n for n in vars(scheduler) if not n.startswith('__')} - FORWARD - own
        self.assertLessEqual({'intel_job', 'scanners_job', 'ledger_job', 'probes', 'preview', 'venue_accounts_job',
                              'ReadFailed', 'VIEWS', 'start', 'bind', 'switch_settings', 'perps_venue', 'DATA'}, others)
        for name in sorted(others) + ['no_such_name']:
            with self.assertRaises(AttributeError, msg=name):
                getattr(service, name)

    def test_the_market_read_and_brief_jobs_build_on_the_terminal_projections(self):
        read = {'at': 'x', 'regime': {}}
        with patch.object(service, 'build_market_read', return_value=read) as build, \
                patch.object(scheduler, '_MARKET_READ', scheduler.Background('market_read')), \
                patch.dict(scheduler.JOBS['market_read'], value=None, at=None, error=None):
            self.assertIs(scheduler.market_read_job().value, read)
        build.assert_called_once_with()
        from lab.analyst import documents as analyst
        seen = {}
        with patch.object(analyst, 'load', return_value=None), \
                patch.object(service, 'kalshi_live', return_value={'error': 'down'}), \
                patch('lab.desk.brief.refresh', side_effect=lambda *a, **k: seen.update(kalshi=a[2]) or {'ok': 1}), \
                patch('lab.core.activity.recent', return_value=[]), patch('lab.scanners.engine.forecast_view', return_value={}):
            self.assertEqual(scheduler.brief_job(), {'ok': 1})
        self.assertEqual(seen['kalshi'], {'error': 'down'})

    def test_the_loop_runs_every_job_in_order_then_by_cadence(self):
        ran, logged = [], []

        class Clock:
            now = 1_790_000_000.0  # 2026-09: every job is due on the first pass, as at a real start

            @classmethod
            def time(cls):
                return cls.now

        class Stop:
            passes = 0

            def is_set(self):
                return self.passes >= 2

            def wait(self, seconds):
                self.passes += 1
                Clock.now += 60  # the second pass runs one minute later

        with patch.object(scheduler, 'run_job', side_effect=lambda name, fn: ran.append((name, fn))), \
                patch.object(scheduler, 'time', Clock), patch('lab.core.activity.log', side_effect=lambda *a, **k: logged.append(a)), \
                patch.dict(scheduler.JOBS['trader'], value={'orders': 2}), \
                patch.dict(os.environ, {'DESK_COMMIT_SHA': 'abcdef1234'}):
            scheduler.scheduler(Stop())
        self.assertEqual(logged, [('system', 'Bot started (source abcdef1)')])
        first, second = ran[:len(JOB_ORDER)], ran[len(JOB_ORDER):]
        self.assertEqual(first, list(scheduler.JOB_FNS.items()))
        # a minute later: the 60-second jobs, and the preview because the trader's last run sent orders
        self.assertEqual([n for n, _ in second], [n for n in JOB_ORDER if CADENCES[n] == 60 or n == 'preview'])

    def test_start_skips_dev_then_checks_the_volume_then_desk_pause_then_starts_the_thread(self):
        data = Path('/app/outputs/trading-desk/data')
        mounted = f'/dev/vol {data} ext4 rw 0 0\n'
        started = []

        class Thread:
            def __init__(self, **kw):
                self.kw = kw

            def start(self):
                started.append(self.kw)
        with patch.object(scheduler, 'DEV', True), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', side_effect=AssertionError('dev reads no mounts')), \
                patch.object(scheduler.threading, 'Thread', Thread):
            self.assertIsNone(scheduler.start(threading.Event()))  # DESK_ENV=dev: nothing checked, nothing started
        with patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', return_value='/dev/root / ext4 rw 0 0\n'), \
                patch.object(scheduler.threading, 'Thread', Thread):
            with self.assertRaisesRegex(RuntimeError, 'persistent_volume_required'):
                scheduler.start(threading.Event())  # before DESK_PAUSE: no volume, no service
        self.assertEqual(started, [])
        with patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', return_value=mounted), patch.object(scheduler.threading, 'Thread', Thread), \
                redirect_stdout(io.StringIO()) as out:
            with patch.dict(os.environ, {'DESK_PAUSE': '1'}):
                self.assertIsNone(scheduler.start(threading.Event()))
            self.assertIn('DESK_PAUSE=1: the scheduler is not started', out.getvalue())
            self.assertEqual(started, [])
            stop = threading.Event()
            with patch.dict(os.environ, {'DESK_PAUSE': ''}):
                worker = scheduler.start(stop)
        self.assertEqual(started, [{'target': scheduler.scheduler, 'args': (stop,), 'daemon': True, 'name': 'scheduler'},
                                  {'target': scheduler.loop_watchdog, 'args': (stop,), 'daemon': True, 'name': 'loop-watchdog'}])
        self.assertIs(worker.kw, started[0])

    def test_a_second_start_or_main_starts_no_second_loop(self):
        """#405: once the loop runs, a second ``scheduler.start``, or a second ``main()``, starts nothing and returns
        the running loop. Before, each started another loop, so every order job ran once per loop."""
        data = Path('/app/outputs/trading-desk/data')
        started = []

        class Thread:
            def __init__(self, **kw):
                self.kw = kw

            def start(self):
                started.append(self.kw)

            def is_alive(self):  # the loop is running (#496: a thread that has ended is not)
                return True
        env = {'DESK_PAUSE': '', 'STAGING': '', 'STAGING_PUBLIC': '', 'PORT': '0',
               'DESK_DASHBOARD_PASSWORD': 'x' * 24, 'DESK_AUTH_ORIGIN': 'https://desk.example.test'}
        with patch.object(scheduler, 'DEV', False), patch.object(service, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', return_value=f'/dev/vol {data} ext4 rw 0 0\n'), \
                patch.object(scheduler.threading, 'Thread', Thread), patch.object(service, 'ThreadingHTTPServer') as server, \
                patch.object(service, 'LIFECYCLE', None), patch.dict(os.environ, env), \
                redirect_stdout(io.StringIO()) as out:
            first = scheduler.start(threading.Event())
            self.assertIs(scheduler.start(threading.Event()), first)
            service.main()
            service.main()
        self.assertEqual([kw['target'] for kw in started], [scheduler.scheduler, scheduler.loop_watchdog])  # one loop, one watchdog
        self.assertEqual(out.getvalue().count('The scheduler is already running: this start starts nothing'), 3)
        self.assertEqual(server.return_value.serve_forever.call_count, 2)  # both main() calls got as far as serving

    def test_a_loop_that_has_ended_is_not_already_running(self):
        """#496: a scheduler thread that has ended (its ``stop`` was set, or the loop died) runs no job, so a later
        ``start`` checks and starts a new loop instead of returning the dead thread as already running. While a loop
        is alive, a start still starts nothing and returns it. Before, the dead thread came back and no loop ran."""
        data = Path('/app/outputs/trading-desk/data')
        loops = []

        def loop(stop):  # stands in for ``scheduler``: runs until its stop is set, then the thread ends
            loops.append(stop)
            stop.wait(30)
        first_stop, second_stop = threading.Event(), threading.Event()
        self.addCleanup(first_stop.set)
        self.addCleanup(second_stop.set)
        with patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', return_value=f'/dev/vol {data} ext4 rw 0 0\n'), \
                patch.object(scheduler, 'scheduler', loop), patch.dict(os.environ, {'DESK_PAUSE': ''}), \
                redirect_stdout(io.StringIO()) as out:
            first = scheduler.start(first_stop)
            self.assertTrue(first.is_alive())
            self.assertIs(scheduler.start(threading.Event()), first)  # alive: already running, nothing started
            first_stop.set()
            first.join(10)
            self.assertFalse(first.is_alive())
            second = scheduler.start(second_stop)  # ended: a new loop, after the same volume and DESK_PAUSE checks
            self.assertIsNot(second, first)
            self.assertTrue(second.is_alive())
            self.assertIs(scheduler.start(threading.Event()), second)
            second_stop.set()
            second.join(10)
        self.assertEqual(loops, [first_stop, second_stop])  # one loop at a time, two in all
        self.assertEqual(out.getvalue().count('The scheduler is already running: this start starts nothing'), 2)

    def test_concurrent_starts_start_one_loop(self):
        """#496: ``_START_LOCK``. Starts released together by a Barrier, each reading /proc/mounts slowly (so without
        the lock every one passes the no-loop check before any records its loop), start one loop between them, and
        every one returns that loop."""
        data = Path('/app/outputs/trading-desk/data')
        started, got, errors, n = [], [], [], 8
        gate = threading.Barrier(n)

        class Thread:
            def __init__(self, **kw):
                self.kw = kw

            def start(self):
                started.append(self)

            def is_alive(self):
                return True

        def mounts(*_):
            time.sleep(0.05)  # a slow mount read: the window two unlocked starts would both pass through
            return f'/dev/vol {data} ext4 rw 0 0\n'

        def call():
            try:
                gate.wait(10)
                got.append(scheduler.start(stop))
            except BaseException as e:  # noqa: BLE001 - reported by the assertion below
                errors.append(e)
        stop = threading.Event()
        callers = [threading.Thread(target=call, daemon=True) for _ in range(n)]  # real threads, before Thread is mocked
        with patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', side_effect=mounts), patch.object(scheduler.threading, 'Thread', Thread), \
                patch.dict(os.environ, {'DESK_PAUSE': ''}), redirect_stdout(io.StringIO()) as out:
            for c in callers:
                c.start()
            for c in callers:
                c.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(len(got), n)
        self.assertEqual(len(started), 2)  # one loop and its watchdog
        self.assertEqual({id(w) for w in got}, {id(started[0])})  # one distinct return value: that loop
        self.assertEqual(started[0].kw, {'target': scheduler.scheduler, 'args': (stop,), 'daemon': True, 'name': 'scheduler'})
        self.assertEqual(out.getvalue().count('The scheduler is already running: this start starts nothing'), n - 1)

    def test_the_volume_state_defaults_and_dev_are_read_by_the_scheduler_before_any_lab_module(self):
        probe = ("import json, os, sys, threading; sys.path.insert(0, 'terminal'); import service, scheduler; "
                 "print(json.dumps({'live': os.environ['LAB_LIVE_DIR'], 'cache': os.environ['LAB_CACHE'], "
                 "'data': str(scheduler.DATA), 'dev': [service.DEV, scheduler.DEV], "
                 "'lab': sorted(m for m in sys.modules if m == 'lab' or m.startswith('lab.')), "
                 "'start': repr(scheduler.start(threading.Event())) if scheduler.DEV else None}))")
        for dev in ('', 'dev'):
            with tempfile.TemporaryDirectory() as data:
                env = {k: v for k, v in os.environ.items() if k not in ('LAB_LIVE_DIR', 'LAB_CACHE', 'DESK_ENV')}
                env.update(DESK_DATA_DIR=data, DESK_ENV=dev)
                run = subprocess.run([sys.executable, '-c', probe], cwd=ROOT, env=env, capture_output=True, text=True,
                                     timeout=120)
                self.assertEqual(run.returncode, 0, run.stderr)
                got = json.loads(run.stdout.strip().splitlines()[-1])
                self.assertEqual((Path(got['live']), Path(got['cache']), Path(got['data'])),
                                 (Path(data, 'lab-live'), Path(data, 'lab-cache'), Path(data)))  # OS separators
                self.assertEqual(got['dev'], [dev == 'dev'] * 2)
                self.assertEqual(got['lab'], ['lab', 'lab.trading', 'lab.trading.safety'])  # no lab module read LAB_LIVE_DIR before the default
                self.assertEqual(got['start'], 'None' if dev else None)  # DESK_ENV=dev: no volume check, no thread
                self.assertEqual(os.listdir(data), [])  # importing the service writes nothing

    def test_the_settings_switches_and_the_perps_venue_are_read_where_the_jobs_read_them(self):
        from lab.trading import perps
        with patch.dict(os.environ, {'PERPS_VENUE': 'bybit', 'LAB_LIVE_EXECUTE': '1'}):
            self.assertEqual((scheduler.perps_venue(), service.perps_base()), ('bybit', {'venue': perps.label('bybit'), 'env': 'demo'}))
            self.assertEqual(service.settings_view()['env'], scheduler.switch_settings())
            self.assertIs(scheduler.switch_settings()['LAB_LIVE_EXECUTE']['value'], True)
        self.assertEqual(list(scheduler.switch_settings()), ['LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'OKX_PERPS_TRADE',
                                                             'BYBIT_PERPS_TRADE', 'BYBIT_SPOT_TRADE', 'CRYPTO_VENUE',
                                                             'KALSHI_PERPS_TRADE', 'KALSHI_PERPS_UNWIND',
                                                             'PERPS_VENUE', 'PERPS_MIRROR', 'PERPS_BUDGET_USD', 'PERPS_LEVERAGE',
                                                             'DAILY_LOSS_LIMIT_PCT', 'MAX_ORDER_NOTIONAL_USD',
                                                             'AI_IDEAS_TRADE', 'AI_RATINGS_TRADE'])

    def test_the_settings_serve_the_ai_sleeves_switches_as_on_or_off(self):
        # #3064 item 2: settings.env had no AI_IDEAS_TRADE or AI_RATINGS_TRADE, so Settings could not say whether the AI
        # sleeves trade. Served as on/off from the helpers their jobs read ('1' only is on), never the raw value.
        for value, on in (('1', True), ('0', False), ('yes', False)):
            with patch.dict(os.environ, {'AI_IDEAS_TRADE': value, 'AI_RATINGS_TRADE': value}):
                env = scheduler.switch_settings()
            self.assertEqual({k: env[k] for k in ('AI_IDEAS_TRADE', 'AI_RATINGS_TRADE')},
                             {k: {'value': on, 'default': False} for k in ('AI_IDEAS_TRADE', 'AI_RATINGS_TRADE')}, value)


if __name__ == '__main__':
    unittest.main()
