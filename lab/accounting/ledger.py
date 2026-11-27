"""Unified trade ledger: every fill on the automated accounts, with fees, P&L and what each fill belongs to.

Sources (synced every few minutes, deduplicated by fill id):
* Alpaca strategy paper account: FILL activities. Crypto fees (25 bp/side, taken in
  kind) are added explicitly as the estimate; equities pay none. The fees the account reports (CFEE/FEE activities)
  are stored beside them, never in their place (v5, below).
* Kalshi demo account: fills with the exchange-reported ``fee_cost``. ``book_side``
  bid/ask = bought/sold YES at ``yes_price``.

Each fill is tagged by what placed it (``fills.tag``). Alpaca: ``strategy`` (client order id ``lab-…``), ``probe``
(execution-quality round trips) or ``other``; ``other`` is provisional while the order lookup fails, and ``attribute``
re-tags such a fill from its order's ``order_tags`` row once any lookup of that order succeeds, its own or a later
fill's (#520). Kalshi (v3; every Kalshi fill was ``probe`` before): the scanner whose
demo order it filled (``kalshi_trader``'s ``demo_orders``: ``cross_venue``, ``ai_forecast``, ...; an exit sold for
several scanners names them joined by ``,``), ``probe``, or ``other``. The ledger starts on 2026-09-25: earlier
campaigns are not part of the current system.

Every fill new to the ledger is also handed to the mainnet fill record (``observe``:
``lab.marketdata.fills.observe_fill``, which queues it for a background thread that stores it next to the mainnet
mid). This is where each Alpaca and Kalshi demo order's fills are confirmed, whichever path placed the order
(sessions, stops, reconcile, probes, Kalshi entries and exits). It is observe-only: it cannot fail the sync, and it
never touches an order.

**Attribution (v3, #321 W1a).** ``attribute`` (run by ``sync`` after the fills; local reads only, plus the Alpaca
order lookup ``sync_alpaca`` already makes, for the few orders whose client id it still needs) gives every fill a
``fill_meta`` row and its sleeve allocations in ``fill_alloc``, with one ``attribution_status``:

* ``split``: an Alpaca strategy fill joined to its order's immutable split record in ``fill_splits.jsonl`` (written
  by ``lab.trading.live`` through ``lab.accounting.fill_nav.record_split`` since release #378, ``SPLITS_SINCE``), by order id, else by
  client order id (a submission that timed out has no order id; a refused duplicate, HTTP 4xx, never matches). The
  record's symbol and side must match the fill. Each sleeve gets its signed fraction; the rest of the fill,
  ``unattributed_frac = 1 - sum(fractions)``, belongs to no sleeve (``lab.accounting.fill_nav``: only the part the sleeves'
  requests explain is attributed). Final: the record never changes.
* ``inferred``: an Alpaca strategy fill of an order sent before split records existed, only where its placer is beyond
  doubt (``_pre_split``): a stop whose own client id names exactly one sleeve, or a fill that can only open (a crypto
  buy, a short sale) whose fill record (``fill_quality.sqlite`` ``alpha``, read within ``RECORD_LAG_MAX_S``) names a
  single sleeve. That owner was read after the session saved its targets, so it names the post-trade holders: never
  the seller of a sell, maybe not the buyer of an equity buy (which can cover a short), and several of them may include
  one that did not trade; those fills stay ``unattributed``. Labelled, never presented as a split.
* ``direct``: the order's own record names its placer: a probe (``probes.jsonl`` or a ``probe-`` client id), or a
  Kalshi demo order (``demo_orders``: the scanner; for ``ai_forecast`` the forecast's author in ``source``).
* ``unattributed``: anything else, with the reason in ``attribution_basis``: an order the bot did not place, a
  post-#378 strategy fill with no (or an empty, or a mismatched) split record, a pre-#378 fill whose placer is not
  beyond doubt. Re-examined on every pass (a split record can reach the file after the fill is synced), so it can still
  become ``split``, ``inferred`` or ``direct``; the other three are final (a ``direct`` Kalshi fill whose tag was
  changed back, e.g. by v2 code after a rollback, is examined again).

Nothing is ever attributed from today's ownership: an exited holding keeps what its own records say.

**Stop owners (critique round 4, rank 15).** The fill record's ``alpha`` (``observe``, served as the fills' Alpha
column) of a stop fill is ``stop_alpha``'s: the stop's split record (path ``intraday_stop``), else the one sleeve its
client id can name (``_stop_sleeve``), else ``'unattributed'``; never the post-trade holder. Its reason is kept next to
it (``alpha_basis``, served as ``recent_fills[].alpha_basis``). ``sync`` relabels recorded stop fills from the
attribution on every pass (``relabel_stops``). ``sleeve_fills`` serves the strategy account's fills since a time with
each one's split, client id and whether the bot placed it, read-only, for ``lab.desk.alphas`` (a sleeve's realized P&L since
its NAV point, its executed stops).

``fill_meta.effect`` says whether a fill opens or closes: an Alpaca ``sell`` closes a long and ``sell_short`` opens a
short (a ``buy`` is unknown: it opens a long or covers a short; an option fill is unknown either way); a Kalshi fill closes when its demo order was an exit.
In ``match`` a closing fill with no open lot to close (a position from before START, or an entry the ledger never
saw) is an ``unmatched_close`` with ``attribution: 'pre_ledger'``, never a new lot on the other side; a buy that
covered a pre-ledger short is found at the next ``sell_short`` and made one too. ``match``, ``round_trips`` and
``summary`` are pooled per (venue, symbol, tag): every Alpaca strategy sleeve is one ``strategy`` book, so a trip's
fills can belong to different sleeves. Per-sleeve trips are built from ``fill_alloc`` (W1b).

**Kalshi settlements (#321 W1c).** ``sync`` ends with ``sync_kalshi_settlements``: it reads the demo account's newly
settled markets (``GET /portfolio/settlements``, read-only; one request per pass in steady state, at most
``SETTLEMENT_PAGES``) into ``settlements``, and ``match`` closes every lot still held in a settled market at what one
YES contract paid (1 or 0; void: at cost). No fee is charged at settlement: Kalshi's fee schedule has no settlement
fee ("Settlement Fees: There is no settlement fee", the schedule filed with the CFTC, rule091222kexdcm003), and the
payload's ``fee_cost`` is "Total fees paid" in that market (docs.kalshi.com, Get Settlements), which the fills already
carry; it is stored as ``fee_reported`` for reconciliation only. Its counts are ``sync()['settlements']``
(``{read, new, skipped, closed, pages, done}``, or the failure ``{error, failed_at, failing_since, failures}``): a
dict, like ``attribution_totals``, because the ledger job and ``ops/jobs/alerts.py`` add up the result's top-level numbers
as new fills. A failed read never stops the fill sync (it runs last, in its own guard); it is recorded in ``meta`` and
served by ``summary()['settlements_health']`` with its age, and a resume cursor that keeps failing is dropped.

**Accounts (v4, #529).** Every fill records the account it came from in ``fills.account``, as a label (``ACCOUNTS``:
``alpaca:strategy``, ``alpaca:explore``, ``kalshi:demo``, the keys ``lab.core.notifications.ACCOUNTS`` uses), never a broker
account id. The caller names the account (``sync_alpaca(con, account, api)``); it is never derived from keys, and only
the strategy account has a default client (``live.Alpaca()``). Each account keeps its own sync checkpoint (the newest
fill of that account), and every broker id of a non-legacy account is stored scoped, ``<label>/<id>`` (``_scoped``), so
two accounts' fill and order ids never meet in ``fills``, ``order_tags``, ``order_meta``, ``fill_meta`` or
``fill_alloc``. Only the strategy and Kalshi demo accounts have attribution sources (split records, probes, the fill
record, ``demo_orders``); another account's fill stays ``unattributed`` with that reason, and it is not handed to the
fill record (``observe``), whose store has no account key. The readers (``summary``, ``match``, ``round_trips``) show
one account per venue: by default ``LEGACY`` (Alpaca strategy, Kalshi demo: byte for byte the v3 output), or the one
account named. Settlements are the Kalshi demo account's. Nothing syncs the explore account yet: that wiring is W5c,
and ``sync_alpaca`` refuses every Alpaca account but the strategy's (``ExploreNotPartitioned``) before any read or write
until the consumers of its fills are account-partitioned (the explore entry gate, ``lab.trading.safety.EXPLORE_PARTITION``).

The v4 step (``_migrate``) adds the column in place (``ALTER TABLE``: every row, value and rowid kept) and labels each
existing row with the account its scoped key names, else the account its venue's writer always read (``LEGACY``:
``live.Alpaca()`` is the strategy paper keys, ``Kalshi`` is ``demo``); a row of any other venue keeps NULL (not known,
in no account's view). Column, labels and version are one transaction, on ``_db``'s connection and on a caller's own
(before any sync work, or a savepoint inside the caller's open transaction), and a partial state (a column without its
labels) is repaired on the next open or sync. The readers apply the same rule to a row not labelled yet, so it is never
dropped. A strategy or Kalshi broker id that reads as a scoped key is refused: that account's sync then stops at that fill
on every pass, reported as its error (no real Alpaca or Kalshi id has that form). A connection must not be shared by
threads while it migrates. Pre-v4 code's positional inserts no longer fit ``fills`` and are refused by SQLite (the sync
step reports the error; nothing is written wrongly).

**Reported fees (v5, #529 item 3).** ``sync`` also reads the Alpaca strategy account's fee activities (CFEE, FEE: the
types ``lab.accounting.fill_nav._fees`` reads) into ``alpaca_fees``, one row per (account, activity id) with its signed USD cost
and how it was valued, the order and symbol it names, the activity's own time (``at``: its date or time, when it took
effect), the time our sync first stored it (``observed_at``: when the fee was known; a re-read never moves it), its raw
type and payload (``sync_alpaca_fees``); each account keeps its own checkpoint in ``meta``. Signs: ``cost_usd`` positive
is a charge, negative a credit (Alpaca's sign reversed: its ``net_amount``, and a coin fee's ``qty``, are negative when
a fee is taken). A recognised fee activity (an id and a CFEE/FEE type) whose amount cannot be established as a finite
number is kept, with its raw payload, as ``cost_usd`` NULL and ``valuation`` ``unvalued``: never dropped, never a zero.
A reported zero needs proof: a FEE's finite cash amount of 0, or a CFEE's finite coin quantity of 0 (a coin fee's cash
is 0 by nature, so its ``net_amount`` 0 proves nothing). A page that is not a list fails the whole read. Only the strategy account is read (the explore
account never is: the explore entry gate, #541).
``fills.fee`` stays the estimate (the 25 bp crypto model, equities 0), so ``summary``, ``match`` and ``round_trips``
are unchanged, byte for byte. A reader that labels fees charges an order's reported fee to its fills
(``reported_fees``) with the basis ``reported`` and keeps the estimate, labelled ``estimated``, for every other
fill; the reconciliation shows the difference (``fee_replacement``), over the reported
orders only. Trips use a fee from the time it was observed, never from its own date. The v5 step adds the
table only (no row, value or rowid changes) in ``_migrate``'s transaction. Pre-v5 code reads and writes a v5 file as
before and ignores the table; v5 code back after a rollback reads the gap from its checkpoint.

**Reported fees beside each fill (v6, #861).** ``sync`` then joins the stored activities to the fills (``attach_fees``,
after the fee read): by the activity's order id first, pro rata by notional over that order's fills, else by its symbol
and UTC date over the fills of that day that carry no order-matched fee; an activity that names an order the ledger has
no fill of waits for it, unmatched, never attaching to another fill. The join is two derived tables, ``fill_fees`` (one
row per Alpaca fill: ``fee_estimated`` = ``fills.fee``, ``fee_reported``, ``fee_basis`` ``reported`` / ``estimated`` /
``omitted``, ``matched_by`` ``order`` / ``symbol_time``, ``late`` when the fee attached on a pass after the row was first
written with its estimate, ``attached_at``, ``observed_at``) and ``fee_links`` (each activity's share per fill, or one
unmatched row with ``why``: unvalued, no fill of its order yet, no fill of its symbol that day, or every fill of that day
already carries its order's fee). An unmatched activity is kept and never charged or smoothed into a fill. The sources
(``fills``, ``alpaca_fees``) are never written by the join; a late fee changes only the derived row, which says so. The
reported fee is also written into the mainnet fill record's ``fee`` (``fill_quality.sqlite``, next to ``fee_model``),
so execution's ``fee_actual_bps`` reads it. ``summary`` stays byte for byte; the service joins ``fee_fields`` into the
served fill rows and adds ``fee_coverage`` as the ledger's ``fees_reported``. The v6 step adds the two tables only, in
``_migrate``'s transaction; pre-v6 code reads and writes a v6 file as before and ignores them.

**One stored time form (v7, #3552).** Each venue sends its own time text (Alpaca ``transaction_time``: ``Z`` and 0-9
fractional digits; Kalshi ``created_time`` and ``settled_time``: ``Z``; Bybit through ccxt: ``.000Z`` or ``+00:00``),
and the ledger orders, compares and windows on the stored text, where ``11:00:00Z`` sorts after ``11:00:00.5Z`` and a
non-UTC offset reads as UTC. So ``fills.at``, ``settlements.settled_at`` and ``alpaca_fees.at`` are stored in one
fixed-width UTC form, ``STAMP`` (``2026-10-01T11:00:00.500000Z``: microseconds, finer digits truncated), by
``utc_stamp`` at insert; a fee activity's date-only ``at`` stays its date (no time is invented), and a value that is
not an ISO time is stored as it came (never guessed; ``lab.accounting.reconcile`` names such a fill or fee untimed).
The mainnet fill record (``observe``) still gets the venue's own text. The v7 step rewrites the existing values in
place, in ``_migrate``'s transaction (ids, rowids and every other column kept; a value already in the form, a date or
an unreadable one is not touched), and ``_complete`` checks for any value not yet in the form, so a row a pre-v7
writer stored after the documented rollback is rewritten on the next open. ``match`` also orders its events by
``utc_stamp``, so a file read before its upgrade matches in true time order too.

**Decision prices and exit evidence (#529 items 2, 4, 5; no schema step).** ``fill_meta.split_ref_price`` is the
decision price the order's own record carries: an Alpaca split record's ``ref_price`` (since this change an equity
session's or reconcile's too: the sleeves' mark the target was sized at, else the AI idea's own price,
``lab.accounting.fill_nav`` **Split records** ``decision``), or a Kalshi demo order's ``decision_price`` (``demo_orders``: an entry's
signal price, an exit's best demo bid at the decision; NULL for an order from before the column, never backfilled).
The split record also keeps the exit evidence the journal held at send time (``exit``), for readers
that need it once the journal record is gone. A Kalshi exit sold for several scanners keeps its stored owner (``fills.tag``
``a,b``, ``summary``/``match`` unchanged); when its demo order recorded a per-scanner ``split``
(``kalshi_trader._exit_split``: pro rata by each scanner's open contracts at send time, a convention), ``attribute``
writes one ``fill_alloc`` row per scanner with that fraction, status ``inferred`` (the order names the scanners, the
split is the record's convention), and the fill is ``inferred`` with that basis; without one it stays ``direct`` with
the one ``a,b`` row, as before.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import urllib.parse
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.trading import options_fence, safety
from lab.data.loaders import ROOT
from lab.paths import EXPERIMENTS, RESULTS

log = logging.getLogger(__name__)
DB = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'ledger.sqlite'
START = '2026-09-25T00:00:00Z'
CRYPTO_FEE = 0.0025
SCHEMA = 7  # v7 (#3552): every fill, settlement and fee time in one stored form, ``STAMP`` (module doc)
STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'  # UTC, fixed width, so the text orders as the time does
STAMP_GLOB = '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]Z'
STAMPED = (('fills', 'at'), ('settlements', 'settled_at'), ('alpaca_fees', 'at'))  # the (table, column)s in ``STAMP``
# v4 (#529): account labels, never broker account ids. The explore account is declared so a caller can name it (W5c).
STRATEGY, EXPLORE, KALSHI_DEMO, BYBIT_DEMO = 'alpaca:strategy', 'alpaca:explore', 'kalshi:demo', 'bybit:demo'
# Bybit demo spot (ADR 0010): the crypto sleeves' venue once switched, and the daily probe before that. Not a LEGACY
# venue: its ids are scoped and the readers show it only when named (``summary(account=BYBIT_DEMO)``).
ACCOUNTS = {'alpaca': (STRATEGY, EXPLORE), 'kalshi': (KALSHI_DEMO,), 'bybit': (BYBIT_DEMO,)}
# The one account each venue's writer read before v4, so every pre-v4 row's account; its ids are stored unscoped, and
# the readers show these by default.
LEGACY = {'alpaca': STRATEGY, 'kalshi': KALSHI_DEMO}
FILL_COLS = 'f.id, f.venue, f.symbol, f.side, f.qty, f.price, f.fee, f.at, f.order_id, f.tag'  # v3's columns, v3's order
# lab.trading.live writes a split record for every order it sends from release #378 (production 454d09f, 2026-09-27 19:09 UTC,
# #375). An order sent before has none, so its fill can at most be ``inferred``; one sent after must have its own.
SPLITS_SINCE = '2026-09-27T19:09:00Z'
STATUSES = ('split', 'inferred', 'direct', 'unattributed')
# The ``attribution_basis`` of a strategy fill whose split record was joined and matches it but gives no sleeve a part
# (``lab.accounting.fill_nav``: a ``{}`` split is attributed to no sleeve); ``sleeve_fills`` serves it as ``split_empty``.
EMPTY_SPLIT = 'has an empty split'
NOT_SLEEVES = frozenset({'', 'strategy', 'reconcile', 'stop', 'probe', 'unattributed'})  # fill-record owners that name no sleeve
LOOKUPS_PER_PASS = 50  # Alpaca order lookups one ``attribute`` pass may make (each order is looked up once)
DUST = 1e-9            # float dust from fee-in-kind arithmetic
SETTLEMENT_PAGES = 5         # /portfolio/settlements pages (200 rows) one pass may read; a longer backlog resumes
SETTLEMENT_OVERLAP_S = 86400  # each sweep re-reads the day before the newest stored settlement (duplicates are ignored)
SETTLE_SINCE, SETTLE_RESUME = 'kalshi_settlements_since', 'kalshi_settlements_resume'  # ``meta`` keys
SETTLE_OK, SETTLE_ERROR = 'kalshi_settlements_ok_at', 'kalshi_settlements_error'          # ``meta`` keys
SETTLE_RESUME_RETRIES = 3     # failed passes in a row after which a saved resume cursor is dropped (sweep restarts)
FEE_TYPES = ('CFEE', 'FEE')  # the Alpaca activity types that report a fee (``lab.accounting.fill_nav._fees`` reads the same two)
FEES_AFTER = 'alpaca_fees_after'  # ``meta`` key prefix: ``<prefix>:<account>``, that account's fee checkpoint (v5)
FILL_OVERLAP_S = 86400  # each fill read re-reads the day before the newest stored fill: a late-posted fill is still booked (#372)
FEE_OVERLAP_S = 86400  # each fee read re-reads the whole UTC day before the checkpoint's day (a fee may carry only its date)
PRE_LEDGER = ('no open lot in the ledger to close: the position predates the ledger START (2026-09-25) '
              'or its entry was never recorded')
PRE_LEDGER_COVER = ('this buy covered a short opened before the ledger START: Alpaca reported a later sale as sell_short, '
                    'so the account was not long, and the long the buy opened in the ledger never existed')
RECORD_LAG_MAX_S = 900  # a fill-record owner read more than 3 ledger intervals after the fill is not used

# v3: new tables only. ``order_tags`` and ``meta`` keep their v2 columns; ``fills`` gained ``account`` in v4 (module doc).
V3_TABLES = (
    # the Alpaca order behind a fill: its client id ('' when the order had none) and submit time, from the lookup
    'CREATE TABLE IF NOT EXISTS order_meta(order_id TEXT PRIMARY KEY, client_order_id TEXT, submitted_at TEXT)',
    '''CREATE TABLE IF NOT EXISTS fill_meta(fill_id TEXT PRIMARY KEY, venue TEXT, client_order_id TEXT, effect TEXT,
        source TEXT, attribution_status TEXT NOT NULL, attribution_basis TEXT, unattributed_frac REAL,
        split_cid TEXT, split_order_id TEXT, split_path TEXT, split_submitted_at TEXT, split_sent_at TEXT,
        split_ref_price REAL, updated_at TEXT)''',
    # qty: the owner's signed position change from the fill (+ bought, - sold; Kalshi in YES contracts)
    '''CREATE TABLE IF NOT EXISTS fill_alloc(fill_id TEXT NOT NULL, strategy TEXT NOT NULL, frac REAL NOT NULL,
        qty REAL NOT NULL, status TEXT NOT NULL, PRIMARY KEY(fill_id, strategy))''',
    'CREATE INDEX IF NOT EXISTS fill_alloc_strategy ON fill_alloc(strategy)',
    # yes_value: what one YES contract paid (1.0 yes, 0.0 no, the scalar value); NULL for void (refunded at cost)
    # fee_reported: the payload's fee_cost ("Total fees paid"), for reconciliation only, never charged (module doc)
    '''CREATE TABLE IF NOT EXISTS settlements(venue TEXT NOT NULL, ticker TEXT NOT NULL, settled_at TEXT NOT NULL,
        result TEXT NOT NULL, yes_value REAL, yes_count REAL, no_count REAL, revenue REAL, fee_reported REAL, raw TEXT,
        PRIMARY KEY(venue, ticker))''',
)


# v5: one new table; no existing table, column or row changes, and ``fills.fee`` stays the estimate (module doc).
# cost_usd: what the activity cost, signed (``_fee_cost``: positive a charge, negative a credit), NULL when it cannot
# be valued (``valuation`` 'unvalued'); valuation: 'cash' (net_amount), 'coins' (qty x price) or 'unvalued'; order_id:
# the ledger's key for the order it names (``fills.order_id``'s form), NULL when it names none; at: the activity's own
# date or time; observed_at: when our sync first stored the row (the sync's clock), the time the fee was known.
V5_TABLES = (
    '''CREATE TABLE IF NOT EXISTS alpaca_fees(account TEXT NOT NULL, id TEXT NOT NULL, activity_type TEXT NOT NULL,
        order_id TEXT, symbol TEXT, qty REAL, price REAL, net_amount REAL, cost_usd REAL, valuation TEXT NOT NULL,
        at TEXT, observed_at TEXT NOT NULL, raw TEXT, PRIMARY KEY(account, id))''',
    'CREATE INDEX IF NOT EXISTS alpaca_fees_order ON alpaca_fees(order_id)',
)


# v6 (#861): the join of the reported fees to the fills, derived from ``fills`` and ``alpaca_fees`` by ``attach_fees`` and
# rewritten by it alone; neither source row ever changes. fill_fees: one row per Alpaca fill of an attached account:
# fee_estimated (``fills.fee``, the model), fee_reported (the sum of its shares of the reported activities, NULL without
# one), fee_basis (``FEE_BASES``), matched_by ('order', 'symbol_time' or NULL), fee_ids (a JSON list of the activity
# ids), shared_n (the most fills one of them was split across), late (1 when the fee attached on a pass after the row
# was first written with its estimate), attached_at (when the reported fee first attached), observed_at (the newest
# linked activity's ``observed_at``: when the fee was known). fee_links: one row per (activity, fill) share in USD, or one
# row with fill_id '' and ``why`` for an activity no fill could take (kept, never charged).
V6_TABLES = (
    '''CREATE TABLE IF NOT EXISTS fill_fees(fill_id TEXT PRIMARY KEY, account TEXT NOT NULL, fee_estimated REAL,
        fee_reported REAL, fee_basis TEXT NOT NULL, matched_by TEXT, fee_ids TEXT, shared_n INTEGER,
        late INTEGER NOT NULL DEFAULT 0, attached_at TEXT, observed_at TEXT, updated_at TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS fee_links(account TEXT NOT NULL, fee_id TEXT NOT NULL, fill_id TEXT NOT NULL,
        usd REAL, matched_by TEXT, why TEXT, updated_at TEXT NOT NULL, PRIMARY KEY(account, fee_id, fill_id))''',
    'CREATE INDEX IF NOT EXISTS fee_links_fill ON fee_links(fill_id)',
)
FEE_BASES = ('reported', 'estimated', 'none', 'omitted')  # a fill's fee basis (``attach_fees``, ``fee_fields``, ``_basis``)


BASE_TABLES = (  # v1/v2's tables; v4's ``account`` is added by ``_v4_accounts``, on a new file too
    '''CREATE TABLE IF NOT EXISTS fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL,
        price REAL, fee REAL, at TEXT, order_id TEXT, tag TEXT)''',
    'CREATE INDEX IF NOT EXISTS fills_at ON fills(at)',
    'CREATE TABLE IF NOT EXISTS order_tags(order_id TEXT PRIMARY KEY, tag TEXT)',
    'CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)',
)


_READY: set[tuple] = set()  # files this process brought to the current schema: (path, device, inode, schema_version)


def _ready_key(con) -> tuple | None:
    """The file's identity and SQLite's ``schema_version`` (bumped by every DDL); None when the file cannot be read."""
    try:
        st = os.stat(DB)
        return str(DB), st.st_dev, st.st_ino, con.execute('PRAGMA schema_version').fetchone()[0]
    except (OSError, sqlite3.Error):
        return None


def _db() -> sqlite3.Connection:
    """A connection to a ledger at the current schema. The schema work (``BASE_TABLES``, v3, ``_migrate``'s check, which
    scans ``fills``) runs once per file and schema in this process (#1797 item 6): a file replaced, recreated or
    altered since has another inode or ``schema_version`` and is checked again."""
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    if _ready_key(con) in _READY:
        return con
    con.executescript(';\n'.join(BASE_TABLES) + ';')
    _v3_tables(con)
    _migrate(con, resync=True)
    key = _ready_key(con)
    if key is not None:
        _READY.add(key)
    return con


def _table(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _version(con) -> int:
    """The schema version in ``meta`` (0 without one; also on a connection a caller built without ``meta``)."""
    if not _table(con, 'meta'):
        return 0
    row = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
    return int(row[0]) if row else 0


def _v3_tables(con) -> None:
    """Create the v3 tables if missing (idempotent; also on a connection a caller built itself)."""
    for statement in V3_TABLES:
        con.execute(statement)


def _ensure(con) -> None:
    """Before any sync work on a connection, also one a caller built itself: v5 completed and committed (``_migrate``),
    or part of the caller's open transaction, all or nothing; then the v3 tables. A refused file is left untouched."""
    _migrate(con)
    _v3_tables(con)


def _has_account(con) -> bool:
    return any(r[1] == 'account' for r in con.execute('PRAGMA table_info(fills)'))


def _complete(con) -> bool:
    """The current schema is complete here: the column exists, no row of a known venue lacks its account, v5's
    ``alpaca_fees`` and v6's ``fill_fees`` and ``fee_links`` exist, ``meta`` says v7 (or later) and every stored time
    ``utc_stamp`` can write is in ``STAMP`` (v7)."""
    return (_has_account(con) and _table(con, 'alpaca_fees') and _table(con, 'fill_fees') and _table(con, 'fee_links')
            and _version(con) >= SCHEMA and con.execute(
        f"SELECT 1 FROM fills WHERE account IS NULL AND venue IN ({', '.join(repr(v) for v in LEGACY)}) LIMIT 1").fetchone() is None
            and not any(con.execute(f'SELECT 1 FROM {t} WHERE {c} NOT GLOB ? AND {c} IS NOT utc_stamp({c}) LIMIT 1',
                                    (STAMP_GLOB,)).fetchone() for t, c in _stamped(con)))


def _migrate(con, resync: bool = False) -> None:
    """Bring ``con`` to v7, or repair a partial v4 to v7 (a column without its labels, a version without its tables, a
    time not in ``STAMP``), atomically and idempotently.

    The column, the labels, v5's table and the version go in one transaction: SQLite's DDL is transactional, but Python's sqlite3
    opens a transaction only before a DML statement, so an ``ALTER TABLE`` on an idle connection would commit on its
    own. On an idle connection it is its own ``BEGIN IMMEDIATE`` transaction, committed before any sync work (a second
    process waits for the lock and finds the work done). Inside a caller's open transaction it is a savepoint: the
    caller's rollback undoes all of it together, never only the labels, and a failure inside it undoes only the
    migration, not the caller's pending work, except an error on which SQLite aborts the whole transaction (an
    interrupt, a full disk): that also rolls back the caller's work, and the original error is raised, never a failed
    rollback's. ``resync`` (``_db`` only) is v2's Alpaca resync of a pre-v2 file; on a caller's connection a pre-v2 file
    is refused instead (open it with ``_db``): a stated version below 2, or Alpaca fills with no version at all (v1's
    writer created no ``meta``). A connection with no ``fills`` table has no ledger yet: it gets every table at v5. One connection must not be shared by threads while it migrates."""
    if _complete(con):
        return
    own = not con.in_transaction
    con.execute('BEGIN IMMEDIATE' if own else 'SAVEPOINT ledger_v4')
    try:
        fresh = not _table(con, 'fills')  # a connection with no ledger yet: nothing to resync or refuse
        for statement in BASE_TABLES:
            con.execute(statement)
        version = _version(con)
        stated = con.execute("SELECT 1 FROM meta WHERE key='version'").fetchone() is not None
        if version < 2 and resync:
            # v2: crypto buys are stored at the net quantity received; resync Alpaca fills.
            con.execute("DELETE FROM fills WHERE venue='alpaca'")
        elif version < 2 and not fresh and (stated or con.execute("SELECT 1 FROM fills WHERE venue='alpaca' LIMIT 1").fetchone()):
            raise RuntimeError(f'ledger schema {version if stated else "unstated, with Alpaca fills"}: open it with '
                               'lab.accounting.ledger._db() first (the v2 Alpaca resync)')
        # v3 adds tables only (``_v3_tables``); ``attribute`` fills them on the next sync. No row is rewritten or removed.
        _v4_accounts(con)
        _v5_fees(con)
        _v6_fill_fees(con)
        rewritten = _v7_stamps(con)
        if version < SCHEMA:
            con.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (str(SCHEMA),))
        con.execute('COMMIT' if own else 'RELEASE ledger_v4')  # SQL, not con.commit(): also under autocommit=True
        if any(rewritten.values()):  # a warning, so the unconfigured root logger prints it: trip pairing may shift
            log.warning('ledger v7: times rewritten to the stored form, rows per table: %s',
                        ', '.join(f'{t}={n}' for t, n in rewritten.items()))
    except BaseException:
        try:
            if con.in_transaction:  # SQLite may already have rolled the whole transaction back (an interrupt)
                if own:
                    con.execute('ROLLBACK')
                else:
                    con.execute('ROLLBACK TO ledger_v4')
                    con.execute('RELEASE ledger_v4')
        except sqlite3.Error:
            pass  # a failed rollback must not hide the error that caused it
        raise


def _account_sql(col: str | None, t: str = 'f') -> str:
    """The account of a row of ``fills`` (alias ``t``) as SQL: the stored ``col``, else by provenance, the rule v4's
    backfill writes: the label its scoped key names (``<label>/<id>``), else its venue's ``LEGACY`` account, else NULL
    (a row of any other venue: not known, in no account's view). Readers use it too, so a row not labelled yet (a file
    opened read-only before its upgrade, or after the documented rollback) is never dropped or pooled. The labels are
    this module's constants."""
    scoped = [(v, a) for v, labels in ACCOUNTS.items() for a in labels if a != LEGACY.get(v)]
    case = ('CASE ' + ''.join(f"WHEN {t}.venue = '{v}' AND substr({t}.id, 1, {len(a) + 1}) = '{a}/' THEN '{a}' " for v, a in scoped)
            + ''.join(f"WHEN {t}.venue = '{v}' THEN '{a}' " for v, a in LEGACY.items()) + 'END')
    return f'COALESCE({t}.{col}, {case})' if col else case


def _v4_accounts(con) -> None:
    """v4: ``fills.account`` (module doc). Additive: ``ADD COLUMN`` keeps every row, value and rowid (the notification
    checkpoints are rowids). Idempotent: only rows without an account are labelled, by ``_account_sql``'s rule, so a
    re-run after the documented rollback (the column dropped) restores every label. Run inside ``_migrate``'s
    transaction."""
    if not _has_account(con):
        con.execute('ALTER TABLE fills ADD COLUMN account TEXT')
    con.execute(f'UPDATE fills SET account = {_account_sql(None, "fills")} WHERE account IS NULL')


def _v5_fees(con) -> None:
    """v5: ``alpaca_fees`` (module doc). Additive: a new table and its index, nothing else is touched, so every row,
    value and rowid stays. Idempotent (``IF NOT EXISTS``). Run inside ``_migrate``'s transaction."""
    for statement in V5_TABLES:
        con.execute(statement)


def _v6_fill_fees(con) -> None:
    """v6: ``fill_fees`` and ``fee_links`` (module doc). Additive: two new tables and an index, nothing else is touched,
    so every row, value and rowid stays. Idempotent (``IF NOT EXISTS``). Run inside ``_migrate``'s transaction."""
    for statement in V6_TABLES:
        con.execute(statement)


def utc_stamp(raw):
    """A venue's time text in the ledger's stored form ``STAMP`` (v7, module doc): an ISO date and time with ``Z``, an
    offset or none (read as UTC), ``T`` or a space between, 0-9 fractional digits (truncated to the microsecond, so the
    order is kept). A date-only value (a fee activity's ``date``) stays its date, and anything else (not text, not an
    ISO time) is returned as it came: never guessed, never an error."""
    if not isinstance(raw, str) or len(raw.strip()) <= 10:
        return raw
    try:
        return _utc(datetime.fromisoformat(raw.strip())).strftime(STAMP)
    except (ValueError, OverflowError):
        return raw


def _stamped(con) -> list[tuple[str, str]]:
    """``STAMPED``'s columns whose table exists on ``con``, with ``utc_stamp`` registered there as the SQL function the
    v7 step and its check (``_complete``) use."""
    con.create_function('utc_stamp', 1, utc_stamp, deterministic=True)
    return [(t, c) for t, c in STAMPED if _table(con, t)]


def _v7_stamps(con) -> dict[str, int]:
    """v7: every stored fill, settlement and fee time in ``STAMP`` (module doc). In place: an ``UPDATE`` of that one
    column keeps every id, rowid and other value; a value already in the form, a date-only fee time and one that is not
    an ISO time are not touched, so a second run writes nothing. Run inside ``_migrate``'s transaction. Returns the
    rows rewritten per table, which ``_migrate`` logs once committed (#3634)."""
    return {t: con.execute(f'UPDATE {t} SET {c} = utc_stamp({c}) WHERE {c} NOT GLOB ? AND {c} IS NOT utc_stamp({c})',
                           (STAMP_GLOB,)).rowcount for t, c in _stamped(con)}


def _scoped(account: str, raw):
    """The ledger's key for a broker id (fill or order) of ``account``: the id itself on a ``LEGACY`` account (every
    pre-v4 row and join keeps its key), ``<account>/<id>`` on any other, so two accounts' ids never meet. A legacy id
    that reads as another account's scoped key is refused, never stored as one."""
    if raw is None:
        return raw
    if account in LEGACY.values():
        if any(str(raw).startswith(a + '/') for labels in ACCOUNTS.values() for a in labels):
            raise ValueError(f'{account}: broker id {raw!r} reads as a scoped ledger key; refused')
        return raw
    return f'{account}/{raw}'


def _books(account: str | None) -> dict[str, str]:
    """venue -> the one account a reader shows for it: ``LEGACY`` by default, else only the account named. One account
    per venue, so lots, trips and totals can never pool two accounts. A label that is not in ``ACCOUNTS`` is refused
    (a raw account id is never a reader's key). A row of a venue that has no account here (not Alpaca or Kalshi) is in
    no reader's view; ``accounts`` counts it."""
    if account is None:
        return dict(LEGACY)
    venue = str(account).partition(':')[0]
    if account not in ACCOUNTS.get(venue, ()):
        raise ValueError(f'unknown account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    return {venue: account}


def _where(con, books: dict[str, str]) -> tuple[str, list]:
    """SQL over ``fills f`` selecting the rows of ``books``, by each row's account (``_account_sql``: stored, else by
    provenance, also on a pre-v4 file without the column)."""
    acct = _account_sql('account' if _has_account(con) else None)
    pairs = list(books.items())
    return '(' + ' OR '.join([f'(f.venue = ? AND {acct} = ?)'] * len(pairs)) + ')', [x for p in pairs for x in p]


def accounts(con=None) -> list[dict]:
    """Fills per (venue, account), all of them, each row's account as the readers see it (``_account_sql``):
    ``account`` None is a row of a venue with no account here, in no account's view."""
    con = con or _db()
    acct = _account_sql('account' if _has_account(con) else None)
    return [{'venue': v, 'account': a, 'fills': n} for v, a, n in con.execute(
        f'SELECT f.venue, {acct} AS a, COUNT(*) FROM fills f GROUP BY f.venue, a ORDER BY f.venue, a')]


def _probe_orders() -> set[str]:
    from lab.trading.probe import history
    ids = set()
    for r in history(2000):
        for leg in ('entry', 'exit'):
            if isinstance(r.get(leg), dict) and r[leg].get('order_id'):
                ids.add(r[leg]['order_id'])
        for leg in r.get('legs') or []:
            if leg.get('order_id'):
                ids.add(leg['order_id'])
    return ids


def _alpaca_tag(client_id: str | None) -> str:
    cid = client_id or ''
    return 'strategy' if cid.startswith('lab-') else 'probe' if cid.startswith('probe-') else 'other'


def _remember_order(con, order_id: str, order: dict) -> None:
    con.execute('INSERT OR REPLACE INTO order_meta(order_id, client_order_id, submitted_at) VALUES(?,?,?)',
                (order_id, order.get('client_order_id') or '', order.get('submitted_at')))


def _tag(con, api, order_id: str, probes: set[str], account: str = STRATEGY) -> str:
    """The tag of the order ``order_id`` (the broker's id) on ``account``, looked up once through that account's ``api``
    and cached under the order's ledger key (``_scoped``)."""
    key = _scoped(account, order_id)
    row = con.execute('SELECT tag FROM order_tags WHERE order_id=?', (key,)).fetchone()
    if row:
        return row['tag']
    if order_id in probes:
        tag = 'probe'
    else:
        try:
            order = api.get(f'/v2/orders/{order_id}') or {}
        except Exception:
            return 'other'  # not cached: ``attribute`` looks the order up again and corrects the tag
        tag = _alpaca_tag(order.get('client_order_id'))
        _remember_order(con, key, order)
    con.execute('INSERT OR REPLACE INTO order_tags VALUES(?,?)', (key, tag))
    return tag


def observe(venue: str, env: str, symbol: str, side: str, price: float, qty: float, ts, **kw) -> None:
    """Hand one newly synced fill to the mainnet fill record. Observe-only: queued for a background thread, never
    raises, never waits on the network."""
    try:
        from lab.marketdata import fills
        fills.observe_fill(venue, env, symbol, side, price, qty, ts, **kw)
    except Exception:
        pass


def alpaca_symbol(symbol: str, crypto: bool) -> str:
    """Alpaca reports crypto fills as BTCUSD; market data takes BTC/USD."""
    return symbol[:-3] + '/USD' if crypto and '/' not in symbol and symbol.endswith('USD') else symbol


def alpaca_alpha(client_id: str | None, symbol: str, owners: dict[str, list[str]], split: dict | None = None) -> str | None:
    """What placed an Alpaca order, from its client id: a stop names its sleeve (``stop_alpha``: from its split
    record ``split`` when one exists, else from its client id when exactly one sleeve fits, else ``'unattributed'``;
    never the post-trade holder), a reconcile order is ``reconcile``, a session order nets every sleeve that holds the
    symbol (``a+b``; ``strategy`` when none still holds it), ``probe`` for execution probes, None for orders the bot did
    not place."""
    cid = client_id or ''
    if cid.startswith('probe-'):
        return 'probe'
    if not cid.startswith('lab-'):
        return None
    if cid.startswith('lab-stop-'):
        return stop_alpha(cid, split)[0]
    if cid.startswith('lab-rec-'):
        return 'reconcile'
    return '+'.join(sorted(owners.get(symbol.replace('/', '')) or [])) or 'strategy'


def stop_alpha(cid: str, split: dict | None = None) -> tuple[str, str]:
    """``(alpha, basis)``: the sleeve that placed a stop (critique round 4, rank 15), client id
    ``lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}`` (``lab.trading.live.stop_client_id``; before rank 21,
    ``lab-stop-{YYYYmmddHHMM}-{sleeve[:12]}-{SYM}``), resolved in this order:

    1. its split record (``fill_splits.jsonl``, path ``intraday_stop``: ``lab.trading.live`` writes ``{sleeve: 1.0}``), when one
       exists and names exactly one sleeve;
    2. else the sleeve its client id names (``_stop_sleeve``: the full name, or of the 12-character form the one sleeve
       that fits by the 12-character and births rules);
    3. else ``'unattributed'``, and the basis says why.

    Never the post-trade holder: until this, a prefix match against the sleeves holding the symbol after the trade
    credited crypto-trend's ETH stop of 2026-10-08 15:21 UTC to crypto-trend-basket, the only sleeve still holding ETH."""
    rec = split if isinstance(split, dict) and split.get('path') == 'intraday_stop' else None
    named = sorted(n for n, f in ((rec or {}).get('split') or {}).items() if _num(f)) if rec else []
    if len(named) == 1 and named[0] not in NOT_SLEEVES:
        return named[0], f"its split record ({rec.get('path')})"
    sleeve, why = _stop_sleeve(cid)
    if sleeve is not None:
        return sleeve, f'its client id names the sleeve ({cid})'
    found = f"its split record names {len(named)} sleeves" if rec else 'no split record'
    return 'unattributed', f'{found}, and the stop client id {why}'


def stop_split(order_id: str | None, cid: str | None, records: list[dict] | None = None) -> dict | None:
    """The split record of a stop order (``fill_splits.jsonl``), joined as ``attribute`` joins one: by order id, else by
    client id among the submissions that got no order id and were not refused; None when there is none or the
    candidates disagree. ``records``: ``split_records()`` (read when not given)."""
    recs = split_records() if records is None else records
    by_oid = [r for r in recs if order_id and r.get('order_id') == order_id]
    if by_oid:
        return _one(by_oid)
    by_cid = [r for r in recs if cid and r.get('cid') == cid and not r.get('order_id') and not _refused(r)]
    return _one(by_cid) if by_cid else None


def _alpaca_meta(api, order_id: str, symbol: str):
    """Looked up on the fill-record thread: the order's client id (-> alpha; for a stop, its split record and the
    reason for its owner, ``alpha_basis``) and submit time (-> latency)."""
    def meta() -> dict:
        o = api.get(f'/v2/orders/{order_id}') or {}
        cid = o.get('client_order_id')
        if str(cid or '').startswith('lab-stop-'):  # never the post-trade holder: the journal is not read
            alpha, basis = stop_alpha(cid, stop_split(order_id, cid))
            return {'alpha': alpha, 'alpha_basis': basis, 'order_ts': o.get('submitted_at')}
        from lab.trading import live
        return {'alpha': alpaca_alpha(cid, symbol, live.position_owners(live._journal())), 'order_ts': o.get('submitted_at')}
    return meta


def _kalshi_meta(order_id: str, price: float, count: float):
    """Looked up on the fill-record thread: the scanner that sent the demo order and when (kalshi_trader's
    ``demo_orders``, read-only), and the taker fee the bot's model charges every fill."""
    def meta() -> dict:
        from lab.predmarkets import kalshi_account
        from lab.scanners import engine as scanners
        out = {'fee_model': kalshi_account.fee(price, count)}
        con = sqlite3.connect(f'file:{scanners.DB}?mode=ro', uri=True, timeout=5)
        try:
            row = con.execute('SELECT scanner, at FROM demo_orders WHERE order_id=? ORDER BY id LIMIT 1', (order_id,)).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            con.close()
        return out | ({'alpha': row[0], 'order_ts': row[1]} if row else {})
    return meta


def _is_crypto(symbol: str) -> bool:
    """Alpaca crypto (BTC/USD, BTCUSD): spot crypto is long-only on the account."""
    return '/' in symbol or (symbol.endswith('USD') and len(symbol) > 5)


INSERT_FILL = ('INSERT OR IGNORE INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag, account) '
               'VALUES(?,?,?,?,?,?,?,?,?,?,?)')
# Pages one paged read may take: an Alpaca activities read (fills, fees; 100 rows a page, 50,000 rows) or the Kalshi demo
# fills (200 a page, 100,000 fills), far beyond either account's whole history since START. A read still paging after
# it is incomplete, never finished (``page_bound_exhausted``).
SYNC_MAX_PAGES = 500
_STALL_REPEATS: dict[tuple[str, str], int] = {}


class PagingIncomplete(RuntimeError):
    """A paged venue read (Alpaca activities, Kalshi demo fills and settlements) that stopped before its last page.
    ``reason`` is the census's name for the guard that tripped (``lab.accounting.census.walk``): ``cursor_fixed_point``,
    a page that returned rows but no id the read had not seen (the cursor stopped advancing, as Alpaca's ``page_token``
    has, #1151), or ``page_bound_exhausted``, ``SYNC_MAX_PAGES`` pages without an end; or ``page_malformed``, a page
    without the list it pages (#3547). Without the guards such a read never ended and held the scheduler's ledger job
    (#3492, #3497), or ended early and moved its checkpoint past rows it never read."""

    def __init__(self, what: str, reason: str, pages: int):
        self.what, self.reason, self.pages = what, reason, pages
        super().__init__(f'{what}: {reason} after {pages} pages; the read is incomplete, not finished')


def _paging_incomplete(what: str, reason: str, pages: int) -> PagingIncomplete:
    """The error to raise, after an ``error`` row in the activity log (the first, then the 2nd, 4th, 8th ... repeat of
    the same read and reason, so a cursor stuck across 5-minute ledger passes is one visible line with its count)."""
    err = PagingIncomplete(what, reason, pages)
    _STALL_REPEATS[(what, reason)] = n = _STALL_REPEATS.get((what, reason), 0) + 1
    if n == 1 or n & (n - 1) == 0:
        try:
            from lab.core import activity
            activity.log('error', f'Ledger: {err}' + (f' (x{n} so far)' if n > 1 else ''), source=what, reason=reason,
                         pages=pages, count=n)
        except Exception:
            pass  # the raised error still carries the reason into ledger.sync's result
    return err


def sync_alpaca(con, account: str = STRATEGY, api=None) -> int:
    """New FILL activities of one Alpaca paper account. ``account``: its label (``ACCOUNTS``), named by the caller and
    never derived from the keys; ``api``: the client that reads it. Only the strategy account has a default client
    (``live.Alpaca()``, the strategy keys); any other account needs its ``api``. The checkpoint is this account's
    newest fill, so another account's newer fills never skip this one's. Any account but the strategy's (today
    ``EXPLORE``) is refused by the explore entry gate before any API read or database write, until every consumer of
    its fills is account-partitioned (``lab.trading.safety.EXPLORE_PARTITION``).

    Paging raises ``PagingIncomplete`` when the ``page_token`` stops advancing or after ``SYNC_MAX_PAGES`` full pages:
    the read is reported incomplete (``ledger.sync`` keeps the error under ``alpaca``), never as finished. The fills
    already stored are a prefix in time order, so the next pass resumes from the newest of them (``_fills_after``)."""
    if account not in ACCOUNTS['alpaca']:
        raise ValueError(f'unknown Alpaca account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    if account != STRATEGY:  # the explore entry gate (deploy review 2026-10-05, #541): refused until partitioned
        safety.require_explore_partitioned(f'ledger.sync_alpaca({account})')
    if api is None:
        if account != STRATEGY:
            raise ValueError(f'{account}: pass the client that reads it (only {STRATEGY} has a default one)')
        from lab.trading.live import Alpaca
        api = Alpaca()
    if not api.configured:
        return 0
    _ensure(con)
    last = _fills_after(con.execute("SELECT MAX(at) FROM fills WHERE venue='alpaca' AND account=?", (account,)).fetchone()[0])
    legacy = account == STRATEGY  # the probes and the fill record belong to the strategy account
    probes, added, token, seen, pages = _probe_orders() if legacy else set(), 0, None, set(), 0
    while True:
        q = {'after': last, 'direction': 'asc', 'page_size': 100, **({'page_token': token} if token else {})}
        rows = api.get('/v2/account/activities/FILL?' + urllib.parse.urlencode(q))
        pages += 1
        ids = {a['id'] for a in rows}
        if token and rows and ids <= seen:  # nothing this read had not seen: the cursor stopped advancing
            raise _paging_incomplete('FILL activities', 'cursor_fixed_point', pages)
        seen |= ids
        for a in rows:
            if con.execute('SELECT 1 FROM fills WHERE id=?', (_scoped(account, a['id']),)).fetchone():
                continue  # re-read inside the overlap window: booked already, no order lookup, no second observe
            qty, price = float(a['qty']), float(a['price'])
            crypto = _is_crypto(a['symbol'])
            fee_usd = qty * price * CRYPTO_FEE if crypto else 0.0
            if crypto and a['side'] == 'buy':
                qty *= 1 - CRYPTO_FEE  # the buy fee is taken in coins: we hold the net quantity
            cur = con.execute(INSERT_FILL, (
                _scoped(account, a['id']), 'alpaca', a['symbol'], a['side'], qty, price, fee_usd, utc_stamp(a['transaction_time']),
                _scoped(account, a['order_id']), _tag(con, api, a['order_id'], probes, account), account))
            added += cur.rowcount
            # Alpaca reports no fee: the 25 bp crypto charge is the model, stocks pay none. An option fill has no mainnet
            # stock mid to measure against: the options sleeve's forward record compares it with the shadow book's (B3)
            if cur.rowcount and legacy and not options_fence.is_option(a['symbol']):
                observe('alpaca', 'paper', alpaca_symbol(a['symbol'], crypto), a['side'].split('_')[0], price, float(a['qty']),
                        a['transaction_time'], fill_id=a['id'], fee_model=fee_usd, meta=_alpaca_meta(api, a['order_id'], a['symbol']))
        if len(rows) < 100:
            return added
        if pages >= SYNC_MAX_PAGES:
            raise _paging_incomplete('FILL activities', 'page_bound_exhausted', pages)
        token = rows[-1]['id']


INSERT_FEE = ('INSERT OR IGNORE INTO alpaca_fees(account, id, activity_type, order_id, symbol, qty, price, net_amount, '
              'cost_usd, valuation, at, observed_at, raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)')


def _fee_cost(a: dict) -> tuple[float | None, str]:
    """(cost_usd, valuation) of a recognised fee activity (an id and a ``FEE_TYPES`` type), signed: positive is a
    charge, negative a credit. Alpaca's ``net_amount`` is negative when cash leaves the account and a coin fee's
    ``qty`` is negative when coins are taken, so the cost is their negation.

    ``cash``: a finite nonzero ``net_amount`` (on either type: cash moved; ``lab.accounting.fill_nav._fees``'s order), or a FEE's
    finite ``net_amount`` of 0 (a reported zero). ``coins``: a CFEE's finite ``qty`` times its finite positive
    ``price``, or a finite ``qty`` of 0 (a reported zero at any price). ``unvalued``, cost None, otherwise: a FEE
    without a finite cash amount, a CFEE whose quantity or price is missing, unreadable or not finite. A CFEE's
    ``net_amount`` of 0 is not proof of a zero fee (a coin fee moves no cash), and an amount that cannot be established
    is never stored as a zero nor dropped."""
    net, qty, price = _num(a.get('net_amount')), _num(a.get('qty')), _num(a.get('price'))
    if net:
        return -net, 'cash'
    if a.get('activity_type') == 'FEE' and net is not None:
        return 0.0, 'cash'
    if a.get('activity_type') == 'CFEE' and qty is not None:
        if qty == 0:
            return 0.0, 'coins'
        cost = -qty * price if price is not None and price > 0 else None
        if cost is not None and math.isfinite(cost):
            return cost, 'coins'
    return None, 'unvalued'


def _fills_after(newest: str | None) -> str:
    """The ``after`` of the next FILL read: ``FILL_OVERLAP_S`` before the newest stored fill, never before START; START
    when no fill is stored or its time is unreadable. ``after`` is strict and a fill can post after a newer one was read
    (or share its second), so reading only past the newest fill would skip it forever (#372). A re-read fill is skipped
    by its id. The newest comes from ``MAX(at)``, a string compare; a sub-second misorder is far inside the window."""
    if not newest:
        return START
    start = datetime.fromisoformat(START.replace('Z', '+00:00'))
    try:
        t = _utc(datetime.fromisoformat(str(newest).strip().replace('Z', '+00:00')))
    except ValueError:
        return START
    return max(t - timedelta(seconds=FILL_OVERLAP_S), start).strftime('%Y-%m-%dT%H:%M:%SZ')


def _fee_time(a: dict) -> tuple[str | None, datetime | None]:
    """(the activity's time as reported, the same as a UTC datetime or None). A fee activity may carry only its date."""
    raw = next((str(a[k]) for k in ('transaction_time', 'created_at', 'date') if a.get(k)), None)
    try:
        t = datetime.fromisoformat(str(raw).strip().replace('Z', '+00:00'))
    except ValueError:
        return raw, None
    return raw, (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _fees_after(checkpoint: str | None) -> str:
    """The ``after`` of the next fee read: one second before the start of the UTC day before the checkpoint's day
    (``FEE_OVERLAP_S``), never before START; START without a readable checkpoint. A fee activity may carry only its date,
    which reads as midnight, and ``after`` is strict: flooring the checkpoint to its date first means a fee dated the day
    before the checkpoint, posted after the checkpoint moved, is still read (QA #570). A re-read row is ignored by its key."""
    start = datetime.fromisoformat(START.replace('Z', '+00:00'))
    try:
        t = datetime.fromisoformat(str(checkpoint).replace('Z', '+00:00'))
    except ValueError:
        return START
    t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    t = t.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(seconds=FEE_OVERLAP_S + 1)
    return max(t, start).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _utc(t: datetime) -> datetime:
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def sync_alpaca_fees(con, account: str = STRATEGY, api=None, now: datetime | None = None) -> dict:
    """New reported fee activities (``FEE_TYPES``: CFEE, FEE) of the Alpaca strategy account into ``alpaca_fees`` (v5,
    module doc). Strategy only: any other account is refused before any read or write (the explore entry gate, #541:
    the explore account is never read). ``api``: the client (default ``live.Alpaca()``, the strategy keys).

    One pass reads ``GET /v2/account/activities?activity_types=CFEE,FEE`` from the day before this account's checkpoint
    (``meta`` ``alpaca_fees_after:<account>``: the newest stored activity's time), page by page. A row is stored once,
    by (account, activity id), with ``observed_at``: the sync's clock (``now``, default the current UTC time) when its
    page arrived; a re-read row keeps its first ``observed_at``. A row of another type, or without an id, is ignored and
    counted; a recognised row whose amount cannot be established is stored unvalued, never dropped (``_fee_cost``).
    The rows and the checkpoint are one unit: a transaction of its own on an idle connection, a savepoint inside a
    caller's open transaction, so a failed read stores nothing and the next pass reads the same rows again. A page that
    is not a list, a full page whose last row has no id, a page whose ids were all read already (the cursor stopped
    advancing) or ``SYNC_MAX_PAGES`` full pages fail the read the same way (it is never the end; ``PagingIncomplete``
    for the last two). Returns
    ``{read, new, ignored, pages}`` (a dict: ``sync``'s callers add up its top-level numbers as fills)."""
    if account not in ACCOUNTS['alpaca']:
        raise ValueError(f'unknown Alpaca account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    if account != STRATEGY:
        raise ValueError(f'{account}: reported fees are read for {STRATEGY} only (the explore entry gate, #541)')
    if api is None:
        from lab.trading.live import Alpaca
        api = Alpaca()
    out = {'read': 0, 'new': 0, 'ignored': 0, 'pages': 0}
    if not api.configured:
        return out
    _ensure(con)
    key = f'{FEES_AFTER}:{account}'
    checkpoint = _meta(con, key)
    after, token, newest, seen = _fees_after(checkpoint), None, None, set()
    con.execute('SAVEPOINT ledger_fees')
    try:
        while True:
            q = {'activity_types': ','.join(FEE_TYPES), 'after': after, 'direction': 'asc', 'page_size': 100,
                 **({'page_token': token} if token else {})}
            rows = api.get('/v2/account/activities?' + urllib.parse.urlencode(q))
            if not isinstance(rows, list):  # malformed: never read as the end of the history (all or nothing)
                raise ValueError(f'fee activities page {out["pages"] + 1}: not a list ({type(rows).__name__})')
            observed = _utc(now or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
            out['pages'] += 1
            out['read'] += len(rows)
            ids = {a.get('id') for a in rows if isinstance(a, dict)} - {None}
            if token and ids and ids <= seen:  # nothing this read had not seen: the cursor stopped advancing
                raise _paging_incomplete('fee activities', 'cursor_fixed_point', out['pages'])
            seen |= ids
            for a in rows:
                if not isinstance(a, dict) or a.get('activity_type') not in FEE_TYPES or not a.get('id'):
                    out['ignored'] += 1
                    continue
                cost = _fee_cost(a)  # a recognised activity is always stored: unvalued when its amount is unknown
                at, t = _fee_time(a)
                cur = con.execute(INSERT_FEE, (
                    account, str(a['id']), a['activity_type'], _scoped(account, a.get('order_id') or None), a.get('symbol'),
                    _num(a.get('qty')), _num(a.get('price')), _num(a.get('net_amount')), *cost, utc_stamp(at), observed,
                    json.dumps(a, sort_keys=True, default=str)))
                out['new'] += cur.rowcount
                newest = t if t is not None and (newest is None or t > newest) else newest
            if len(rows) < 100:
                break
            last = rows[-1].get('id') if isinstance(rows[-1], dict) else None
            if not last:  # a full page that cannot be paged past: the read is incomplete
                raise ValueError(f'fee activities page {out["pages"]}: its last row has no id to page from')
            if out['pages'] >= SYNC_MAX_PAGES:
                raise _paging_incomplete('fee activities', 'page_bound_exhausted', out['pages'])
            token = last
        stored = _fee_time({'date': checkpoint})[1] if checkpoint else None
        if newest is not None and (stored is None or newest > stored):  # only forward; a re-read writes nothing
            con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (key, newest.strftime('%Y-%m-%dT%H:%M:%SZ')))
        con.execute('RELEASE ledger_fees')  # on an idle connection this commits the pass
    except BaseException:
        try:
            if con.in_transaction:
                con.execute('ROLLBACK TO ledger_fees')
                con.execute('RELEASE ledger_fees')
        except sqlite3.Error:
            pass  # a failed rollback must not hide the error that caused it
        raise
    return out


def reported_fees(con, account: str = STRATEGY) -> dict[str, float]:
    """Signed USD fee cost per order that ``account`` reported (``alpaca_fees``, summed over the order's activities: a
    credit is negative, so a charge and an equal credit net to 0), keyed like ``fills.order_id``: the shape
    keyed by order id. Activities that name no order are left out, and so is an order with an activity
    that could not be valued (``unvalued``): its sum would be partial. {} on a file without the table (pre-v5)."""
    if account not in ACCOUNTS['alpaca']:
        raise ValueError(f'unknown Alpaca account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    if not _table(con, 'alpaca_fees'):
        return {}
    return {o: cost for o, cost in con.execute(
        'SELECT order_id, SUM(cost_usd) FROM alpaca_fees WHERE account = ? AND order_id IS NOT NULL GROUP BY order_id '
        'HAVING COUNT(cost_usd) = COUNT(*) ORDER BY order_id', (account,))}


# ------------------------------------------------------------------ reported fees to fills (v6, #861)

def _sym_key(symbol) -> str:
    """A symbol as a join key: upper case, letters and digits only (``BTC/USD`` and ``BTCUSD`` are one key)."""
    return re.sub(r'[^A-Z0-9]', '', str(symbol or '').upper())


def _shares(fills: list[dict], usd: float) -> dict[str, float]:
    """``usd`` split over ``fills`` pro rata by gross notional (|qty| x price; equal parts when it is 0), the rule
    ``lab.accounting.fill_nav`` uses for an order's fee."""
    gross = {f['id']: abs(float(f['qty'] or 0)) * float(f['price'] or 0) for f in fills}
    total = sum(gross.values())
    return {i: usd * (g / total if total > 0 else 1 / len(gross)) for i, g in gross.items()}


def _match_fees(fills: list[dict], fees: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Pure: (per activity id: ``{'fills': {fill_id: usd}, 'by': 'order'|'symbol_time'}`` or ``{'why': str}``;
    per fill id: its links). By order first: an activity that names an order attaches only to that order's fills
    (pro rata, ``_shares``) and otherwise waits, unmatched, for its fill (never to another fill of the symbol). Else by
    symbol and UTC date of the activity's own time, over the fills of that key that carry no order-matched fee (a fee
    is never charged twice to a fill that has its order's). An unvalued activity (``cost_usd`` NULL) attaches to
    nothing. Every unmatched activity says why."""
    by_order: dict = defaultdict(list)
    by_key: dict = defaultdict(list)
    for f in fills:
        if f['order_id']:
            by_order[f['order_id']].append(f)
        t = _utc_time(f['at'])
        if t is not None:
            by_key[(_sym_key(f['symbol']), t.date().isoformat())].append(f)
    out, links = {}, defaultdict(dict)
    pending = []
    for a in sorted(fees, key=lambda a: (str(a['at'] or ''), str(a['id']))):
        if a['cost_usd'] is None:
            out[a['id']] = {'why': f"unvalued ({a['valuation']}): its amount could not be established"}
        elif a['order_id']:
            if a['order_id'] in by_order:
                out[a['id']] = {'fills': _shares(by_order[a['order_id']], float(a['cost_usd'])), 'by': 'order'}
                for i, usd in out[a['id']]['fills'].items():
                    links[i][a['id']] = (usd, 'order')
            else:
                out[a['id']] = {'why': f"no fill of its order {a['order_id']} in the ledger (yet)"}
        else:
            pending.append(a)
    for a in pending:  # symbol and time, after every order match is known
        t = _utc_time(a['at'])
        key = (_sym_key(a['symbol']), t.date().isoformat()) if t is not None else None
        if not key or not key[0]:
            out[a['id']] = {'why': 'names no order, and no symbol with a readable time'}
            continue
        free = [f for f in by_key.get(key, []) if not any(v[1] == 'order' for v in links[f['id']].values())]
        if not by_key.get(key):
            out[a['id']] = {'why': f'no fill of {key[0]} on {key[1]} in the ledger'}
        elif not free:
            out[a['id']] = {'why': f"every fill of {key[0]} on {key[1]} already carries its order's reported fee"}
        else:
            out[a['id']] = {'fills': _shares(free, float(a['cost_usd'])), 'by': 'symbol_time'}
            for i, usd in out[a['id']]['fills'].items():
                links[i][a['id']] = (usd, 'symbol_time')
    return out, links


def _basis(estimate, symbol) -> str:
    """The fee basis of an Alpaca fill with no reported fee (``FEE_BASES``): ``estimated`` when the model charges
    something, else ``none`` for a US equity (no commission and no fee joined to the fill: the paper account's
    REG/TAF/CAT fees are account-level FEE rows without an order id, which ``lab.accounting.fill_nav`` books per sleeve), else ``omitted`` (a model of 0 on a fill the venue does charge: whatever it took is missing)."""
    if estimate:
        return 'estimated'
    return 'none' if symbol and not _is_crypto(str(symbol)) else 'omitted'


def attach_fees(con, account: str = STRATEGY, now: datetime | None = None, record: Path | None = None) -> dict:
    """Join the reported fees (``alpaca_fees``) to the fills of ``account`` (v6, module doc): ``_match_fees`` decides,
    this writes ``fill_fees`` (one row per fill: the estimate ``fills.fee`` keeps, the reported sum, its basis
    ``FEE_BASES``: ``reported`` with a link, else ``estimated`` when the model charges something, else ``none`` for a
    US equity, which Alpaca trades without commission (its REG/TAF/CAT fees post as account-level FEE rows that join
    no fill; ``lab.accounting.fill_nav`` books them per sleeve), else
    ``omitted``: no report and a model of 0 on a fill the venue does charge, so any fee it took is omitted here;
    ``_basis``) and ``fee_links`` (each activity's shares, or
    its one unmatched row with ``why``). Only rows whose values differ are written, so a settled file is untouched;
    ``fills`` and ``alpaca_fees`` are never written. A fee that attaches to a fill whose row already held its estimate
    marks the row ``late`` (kept for good) with ``attached_at`` this pass's clock, and ``observed_at`` is the newest
    linked activity's: the row says when its fee was known. An activity's shares are replaced as one when a later fill of
    its order changes them. For the strategy account the reported fee is also written to the mainnet fill record
    (``fill_quality.sqlite`` ``fee``, next to ``fee_model``; ``lab.marketdata.execution.quality``'s ``fee_actual_bps``),
    like ``relabel_stops``: only where it differs, never creating the record. Run by ``sync`` after
    ``sync_alpaca_fees``. Returns a dict (never a number: ``sync``'s numbers are new fills)."""
    if account not in ACCOUNTS['alpaca']:
        raise ValueError(f'unknown Alpaca account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    _ensure(con)
    stamp = _utc(now or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
    where, params = _where(con, {'alpaca': account})
    fills = [dict(r) for r in con.execute(f'SELECT f.id, f.symbol, f.qty, f.price, f.fee, f.at, f.order_id FROM fills f '
                                          f'WHERE {where} ORDER BY f.at, f.id', params)]
    fees = [dict(r) for r in con.execute('SELECT id, order_id, symbol, cost_usd, valuation, at, observed_at FROM alpaca_fees '
                                         'WHERE account = ? ORDER BY at, id', (account,))]
    observed = {a['id']: a['observed_at'] for a in fees}
    matched, links = _match_fees(fills, fees)
    old = {r['fill_id']: dict(r) for r in con.execute('SELECT * FROM fill_fees WHERE account = ?', (account,))}
    out = {'fills': len(fills), 'reported': 0, 'estimated': 0, 'none': 0, 'omitted': 0, 'late': 0, 'written': 0,
           'activities': len(fees), 'matched': sum('fills' in m for m in matched.values()),
           'unmatched': sum('why' in m for m in matched.values()), 'unvalued': sum(a['cost_usd'] is None for a in fees),
           'links': 0, 'record': 0}
    reported_usd = {}
    for f in fills:
        est = f['fee']
        mine = links.get(f['id']) or {}
        if mine:
            basis, by = 'reported', next(iter({v[1] for v in mine.values()}))
            rep = sum(v[0] for v in mine.values())
            ids = sorted(mine)
            shared = max(len(matched[i]['fills']) for i in ids)
            seen = max(observed.get(i) or '' for i in ids) or None
        else:
            basis, by, rep, ids, shared, seen = _basis(est, f['symbol']), None, None, None, None, None
        out[basis] += 1
        prev = old.get(f['id'])
        late = int(bool(prev and (prev['late'] or (prev['fee_basis'] != 'reported' and basis == 'reported'))))
        attached = (prev or {}).get('attached_at') or (stamp if basis == 'reported' else None)
        row = {'fill_id': f['id'], 'account': account, 'fee_estimated': est, 'fee_reported': rep, 'fee_basis': basis,
               'matched_by': by, 'fee_ids': json.dumps(ids) if ids else None, 'shared_n': shared, 'late': late,
               'attached_at': attached, 'observed_at': seen}
        out['late'] += late
        if basis == 'reported':
            reported_usd[f['id']] = rep
        if prev is None or any(prev[k] != v for k, v in row.items()):
            con.execute('INSERT OR REPLACE INTO fill_fees(fill_id, account, fee_estimated, fee_reported, fee_basis, matched_by, '
                        'fee_ids, shared_n, late, attached_at, observed_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (*row.values(), stamp))
            out['written'] += 1
    have: dict = defaultdict(dict)
    for r in con.execute('SELECT fee_id, fill_id, usd, matched_by, why FROM fee_links WHERE account = ?', (account,)):
        have[r['fee_id']][r['fill_id']] = (r['usd'], r['matched_by'], r['why'])
    for aid, m in matched.items():
        want = ({i: (usd, m['by'], None) for i, usd in m['fills'].items()} if 'fills' in m else {'': (None, None, m['why'])})
        out['links'] += len(want) if 'fills' in m else 0
        if have.get(aid) != want:  # an activity's rows are replaced as one
            con.execute('DELETE FROM fee_links WHERE account = ? AND fee_id = ?', (account, aid))
            con.executemany('INSERT INTO fee_links(account, fee_id, fill_id, usd, matched_by, why, updated_at) VALUES(?,?,?,?,?,?,?)',
                            [(account, aid, i, usd, by, why, stamp) for i, (usd, by, why) in want.items()])
    if account == STRATEGY and reported_usd:
        out['record'] = _record_fees(reported_usd, record)
    return out


def _record_fees(usd: dict[str, float], record: Path | None = None) -> int:
    """Write each strategy fill's reported fee into the mainnet fill record's ``fee`` (``fill_quality.sqlite``), only
    where the record holds the fill and its value differs; never creates the record. Returns the rows written."""
    path = record or DB.parent / 'fill_quality.sqlite'
    if not path.exists():
        return 0
    from lab.marketdata import fills as record_db
    rec = record_db.connect(path)
    try:
        ids, have = sorted(usd), {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            have.update((r[0], r[1]) for r in rec.execute(
                "SELECT fill_id, fee FROM fills WHERE venue='alpaca' AND env='paper' "
                f"AND fill_id IN ({','.join('?' * len(chunk))})", chunk))
        changes = [(usd[fid], fid) for fid, fee in have.items() if fee is None or abs(fee - usd[fid]) > DUST]
        rec.executemany("UPDATE fills SET fee=? WHERE venue='alpaca' AND env='paper' AND fill_id=?", changes)
        rec.commit()
    finally:
        rec.close()
    return len(changes)


FEE_FIELDS = ('fee_estimated', 'fee_reported', 'fee_basis', 'fee_matched_by', 'fee_late', 'fee_observed_at')


def fee_fields(rows, con=None) -> list[dict]:
    """Copies of ledger fill rows (``summary()['recent_fills']``'s shape) with the fee fields (``FEE_FIELDS``) beside
    ``fee``, which stays what it was (Alpaca: the estimate; Kalshi: the exchange's ``fee_cost``). Alpaca rows read
    ``fill_fees``; one not attached yet (no pass since the fill) says ``estimated`` or ``omitted`` from its ``fee``
    with no reported figure. A Kalshi or Bybit row's fee is the exchange's: ``reported``, matched by ``exchange``; a
    Bybit row whose fee is NULL (the venue reported none) is ``omitted``. Any other row keeps its keys and gets every
    fee field null. Read-only."""
    rows = [dict(r) for r in rows or [] if isinstance(r, dict)]
    ids = [str(r['id']) for r in rows if r.get('venue') == 'alpaca' and r.get('id') is not None]
    meta = {}
    if ids:
        con = con or _db()
        if _table(con, 'fill_fees'):
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                meta.update((r['fill_id'], dict(r)) for r in con.execute(
                    f'SELECT * FROM fill_fees WHERE fill_id IN ({",".join("?" * len(chunk))})', chunk))
    for r in rows:
        r.update(dict.fromkeys(FEE_FIELDS))
        if r.get('venue') == 'alpaca':
            m = meta.get(str(r.get('id')))
            if m:
                r.update(fee_estimated=m['fee_estimated'], fee_reported=m['fee_reported'], fee_basis=m['fee_basis'],
                         fee_matched_by=m['matched_by'], fee_late=bool(m['late']), fee_observed_at=m['observed_at'])
            else:
                r.update(fee_estimated=r.get('fee'), fee_basis=_basis(r.get('fee'), r.get('symbol')), fee_late=False)
        elif r.get('venue') == 'kalshi':
            r.update(fee_reported=r.get('fee'), fee_basis='reported', fee_matched_by='exchange', fee_late=False)
        elif r.get('venue') == 'bybit':
            known = r.get('fee') is not None  # NULL: the venue reported none (``sync_bybit_spot``)
            r.update(fee_reported=r.get('fee'), fee_basis='reported' if known else 'omitted',
                     fee_matched_by='exchange' if known else None, fee_late=False)
    return rows


def fee_coverage(con=None, account: str = STRATEGY, limit: int = 60) -> dict:
    """The served reconciliation of reported fees to fills for ``account`` (read-only): fills per basis and how many
    attached late, the activities stored, matched and unmatched (``unvalued`` among them), the newest unmatched
    activities with ``why`` (never dropped, never charged), and the difference reported minus estimated over the
    reported fills only (``fee_replacement``). ``as_of`` is the last pass that wrote a row."""
    if account not in ACCOUNTS['alpaca']:
        raise ValueError(f'unknown Alpaca account label {account!r} (lab.accounting.ledger.ACCOUNTS)')
    con = con or _db()
    out = {'account': account, 'fills': dict.fromkeys(FEE_BASES, 0) | {'late': 0}, 'activities': 0, 'matched': 0,
           'unmatched': 0, 'unvalued': 0, 'fee_replacement': None, 'unmatched_rows': [], 'as_of': None}
    if not _table(con, 'fill_fees') or not _table(con, 'alpaca_fees'):
        return out
    for basis, n, late in con.execute('SELECT fee_basis, COUNT(*), SUM(late) FROM fill_fees WHERE account = ? GROUP BY fee_basis',
                                      (account,)):
        out['fills'][basis] = n
        out['fills']['late'] += late or 0
    out['activities'] = con.execute('SELECT COUNT(*) FROM alpaca_fees WHERE account = ?', (account,)).fetchone()[0]
    out['unvalued'] = con.execute('SELECT COUNT(*) FROM alpaca_fees WHERE account = ? AND cost_usd IS NULL', (account,)).fetchone()[0]
    out['matched'] = con.execute("SELECT COUNT(DISTINCT fee_id) FROM fee_links WHERE account = ? AND fill_id != ''", (account,)).fetchone()[0]
    out['unmatched'] = con.execute("SELECT COUNT(*) FROM fee_links WHERE account = ? AND fill_id = ''", (account,)).fetchone()[0]
    diff = con.execute("SELECT SUM(fee_reported - fee_estimated) FROM fill_fees WHERE account = ? AND fee_basis = 'reported'",
                       (account,)).fetchone()[0]
    out['fee_replacement'] = round(diff, 6) if diff is not None else None
    out['unmatched_rows'] = [dict(r) for r in con.execute(
        "SELECT a.id, a.activity_type, a.order_id, a.symbol, a.cost_usd, a.valuation, a.at, a.observed_at, l.why "
        "FROM fee_links l JOIN alpaca_fees a ON a.account = l.account AND a.id = l.fee_id "
        "WHERE l.account = ? AND l.fill_id = '' ORDER BY a.at DESC, a.id DESC LIMIT ?", (account, limit))]
    out['as_of'] = con.execute('SELECT MAX(updated_at) FROM fill_fees WHERE account = ?', (account,)).fetchone()[0]
    return out


def sync_kalshi(con) -> int:
    """New fills of the Kalshi demo account (``KALSHI_DEMO``: the only Kalshi account the ledger reads), newest first
    back to START. Paging raises ``PagingIncomplete`` when the cursor serves a page of fills all seen already
    (``cursor_fixed_point``) or after ``SYNC_MAX_PAGES`` pages (``page_bound_exhausted``), as ``sync_alpaca`` does
    (#3497): ``ledger.sync`` keeps the error under ``kalshi``. Fills are keyed by id and every pass re-reads from the
    newest, so the fills booked before the error are re-read, never doubled."""
    from lab.predmarkets.kalshi_account import Kalshi
    k = Kalshi('demo')
    if not k.configured:
        return 0
    _ensure(con)
    sources = _KalshiSources()
    cursor, added, seen, pages = '', 0, set(), 0
    while True:
        page = k.get('/portfolio/fills?limit=200' + (f'&cursor={cursor}' if cursor else ''))
        pages += 1
        fills = page.get('fills', [])
        ids = {f['fill_id'] for f in fills}
        if cursor and fills and ids <= seen:  # nothing this read had not seen: the cursor stopped advancing
            raise _paging_incomplete('Kalshi demo fills', 'cursor_fixed_point', pages)
        seen |= ids
        for f in fills:
            if f['created_time'] < START:
                return added
            cur = con.execute(INSERT_FILL, (
                _scoped(KALSHI_DEMO, f['fill_id']), 'kalshi', f['ticker'], 'buy' if f['book_side'] == 'bid' else 'sell',
                float(f['count_fp']), float(f['yes_price_dollars']), float(f['fee_cost']), utc_stamp(f['created_time']),
                _scoped(KALSHI_DEMO, f['order_id']), sources.of(f['order_id'])['tag'], KALSHI_DEMO))
            added += cur.rowcount
            if cur.rowcount:
                price, count = float(f['yes_price_dollars']), float(f['count_fp'])
                observe('kalshi', 'demo', f['ticker'], 'buy' if f['book_side'] == 'bid' else 'sell', price, count, f['created_time'],
                        fill_id=f['fill_id'], fee=float(f['fee_cost']), meta=_kalshi_meta(f['order_id'], price, count))
        cursor = page.get('cursor')
        if not cursor or not fills:
            return added
        if pages >= SYNC_MAX_PAGES:
            raise _paging_incomplete('Kalshi demo fills', 'page_bound_exhausted', pages)


def sync_bybit_spot(con) -> int:
    """New fills of the Bybit demo spot account (``BYBIT_DEMO``; ADR 0010): the crypto session's orders (client id
    ``lab-…``, tag ``strategy``), the daily probe's (``probe-…``, ``probe``) and anything else (``other``), read per
    symbol the trader's venue broker or the probe traded (``lab.venues.broker_shape`` order book, ``BTC/USDT``). Fees
    are the venue's own: a fee taken in the coin is valued at the fill's price and, on a buy, netted from the quantity
    (we hold the net coins, as ``sync_alpaca`` books it), so the account's open lots match the venue's balance; a fee
    in a third currency is booked at face value (as ``broker_shape._fees_since``). A fee the venue did not report
    (``Fill.fee`` None) is stored as ``fee`` NULL with the gross quantity, and handed to the fill record as None: unknown,
    never a zero (``fee_fields`` basis ``omitted``, ``match`` trips ``fee_omitted``, #3547). Ids are scoped (``_scoped``); a
    fill seen before is ignored by id, so the venue's bounded history is re-read safely (no checkpoint: the venue's
    execution history is its recent window, so fills older than it after a long outage are lost, docs/architecture/venues.md). No
    reads without demo keys. Every new fill is handed to the mainnet fill record (``observe``) at the venue's gross
    quantity with its reported fee in USD, so the venue's execution quality is measured like Alpaca's and Kalshi's."""
    from lab import venues
    from lab.venues import broker_shape
    v = venues.get('bybit', kind='spot')
    if not v.configured:
        return 0
    _ensure(con)
    state_dir = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live'))
    broker = broker_shape.VenueBroker(v, state_dir)
    symbols = sorted({rec['symbol'] for rec in broker._orders_book()} | {'BTC/USDT'})
    added = 0
    for symbol in symbols:
        base = symbol.split('/')[0]
        for f in v.fills(symbol, limit=200):
            if not f.id or not f.ts or f.ts < START:
                continue
            cid = f.client_id or ''
            tag = 'strategy' if cid.startswith('lab-') else 'probe' if cid.startswith('probe-') else 'other'
            fee, qty = None if f.fee is None else float(f.fee), float(f.qty)  # unreported: unknown, never a zero (#3547)
            if fee is not None and f.fee_currency == base:
                if f.side == 'buy':
                    qty -= fee  # the buy fee is taken in coins: we hold the net quantity (risk review of #1411)
                fee *= float(f.price)
            cur = con.execute(INSERT_FILL, (
                _scoped(BYBIT_DEMO, f.id), 'bybit', symbol, f.side, qty, float(f.price), fee, utc_stamp(f.ts),
                _scoped(BYBIT_DEMO, f.order_id) if f.order_id else None, tag, BYBIT_DEMO))
            added += cur.rowcount
            if cur.rowcount:  # the venue's gross quantity and its own fee, against the Bybit mainnet mid (#321)
                observe('bybit', 'demo', symbol, f.side, float(f.price), float(f.qty), f.ts, fill_id=f.id, fee=fee)
            if cur.rowcount and cid:
                con.execute('INSERT OR IGNORE INTO order_tags(order_id, tag) VALUES(?, ?)',
                            (_scoped(BYBIT_DEMO, f.order_id) if f.order_id else _scoped(BYBIT_DEMO, cid), tag))
    return added


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _settlement(s: dict) -> tuple | None:
    """One ``/portfolio/settlements`` row as a ``settlements`` row, or None when it is not a settlement this ledger can
    close on: no ticker, a settled time that is not an ISO time or is before START, or a result it does not know (never
    a guessed payout). ``fee_cost`` ("Total fees paid") is kept as ``fee_reported`` for reconciliation only: Kalshi
    charges no settlement fee, so it restates the fees already charged on the market's fills (module doc)."""
    if not isinstance(s, dict) or not s.get('ticker') or not isinstance(s.get('settled_time'), str):
        return None
    try:
        if _epoch(s['settled_time']) < _epoch(START):
            return None
    except ValueError:
        return None
    result = str(s.get('market_result') or '').lower()
    if result in ('yes', 'no'):
        value = 1.0 if result == 'yes' else 0.0
    elif result == 'scalar':
        value = _num(s.get('value_dollars'))
        if value is None and _num(s.get('value')) is not None:
            value = _num(s['value']) / 100  # cents per YES contract
        if value is None:
            return None
    elif result == 'void':
        value = None
    else:
        return None
    count = lambda side: _num(s.get(f'{side}_count_fp')) if s.get(f'{side}_count_fp') is not None else _num(s.get(f'{side}_count'))
    revenue = _num(s.get('revenue_dollars'))
    if revenue is None and _num(s.get('revenue')) is not None:
        revenue = _num(s['revenue']) / 100
    return ('kalshi', s['ticker'], utc_stamp(s['settled_time']), result, value, count('yes'), count('no'), revenue,
            _num(s.get('fee_cost')), json.dumps(s, sort_keys=True, default=str))


def _epoch(ts: str) -> int:
    """Seconds since the epoch of a UTC ISO time (to the second); ValueError when it is not one."""
    return int(datetime.fromisoformat(_ts(ts) + '+00:00').timestamp())


def _meta(con, key: str) -> str | None:
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _meta_json(con, key: str) -> dict | None:
    try:
        value = json.loads(_meta(con, key) or 'null')
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _resume(con) -> dict | None:
    """The saved state of a settlement sweep that stopped at its page limit, or None (none, or unreadable)."""
    state = _meta_json(con, SETTLE_RESUME)
    ok = (isinstance(state, dict) and isinstance(state.get('min_ts'), int) and isinstance(state.get('cursor'), str)
          and isinstance(state.get('newest'), str))
    return state if ok else None


def _sweep_start(con) -> dict:
    """A new sweep from the newest stored settlement less the overlap (START at first, or when the stored time is not
    an ISO time: a sweep from START only re-reads, it never loses a settlement)."""
    since = _meta(con, SETTLE_SINCE) or START
    try:
        base = _epoch(since)
    except ValueError:
        since, base = START, _epoch(START)
    return {'min_ts': max(_epoch(START), base - SETTLEMENT_OVERLAP_S), 'cursor': '', 'newest': since}


def sync_kalshi_settlements(con, k=None) -> dict:
    """Read-only: the Kalshi demo account's newly settled markets (``GET /portfolio/settlements``) into ``settlements``,
    once per market; ``match`` then closes the lots held in them.

    Bounded: a pass reads at most ``SETTLEMENT_PAGES`` pages of 200, from ``min_ts`` = the newest settlement already
    stored (``meta`` ``SETTLE_SINCE``, START at first) less ``SETTLEMENT_OVERLAP_S``, so a settlement posted late is
    still seen and the steady state is one request per pass. A backlog longer than that resumes on the next pass from
    the saved page cursor (``SETTLE_RESUME``); the stored cursor only advances when a sweep reads to its end. Every page
    is read before anything is written, so the write lock is held only for the short write at the end. A row this
    ledger cannot use (``_settlement``: no ticker, a settled time that is not an ISO time, an unknown result) is skipped
    and counted, and never becomes the cursor. A page that is not a body with a ``settlements`` list (the demo API
    answers some reads empty) raises ``PagingIncomplete`` (``page_malformed``): only a list, empty or not, ends a sweep.
    The caller commits (``sync`` rolls back on an error, so a failed read stores nothing and moves no cursor; ``sync``
    records the failure, ``settlements_health``).

    Returns ``{read, new, skipped, closed, pages, done}``: rows returned, rows new to the ledger, rows skipped, lots
    those new settlements closed, requests made, and whether the sweep reached its end."""
    if k is None:
        from lab.predmarkets.kalshi_account import Kalshi
        k = Kalshi('demo')
    out = {'read': 0, 'new': 0, 'skipped': 0, 'closed': 0, 'pages': 0, 'done': True}
    if not k.configured:
        return out
    _v3_tables(con)
    state = _resume(con) or _sweep_start(con)
    rows, done = [], False
    while out['pages'] < SETTLEMENT_PAGES:  # read first...
        page = k.get(f"/portfolio/settlements?limit=200&min_ts={state['min_ts']}"
                     + (f"&cursor={urllib.parse.quote(state['cursor'], safe='')}" if state['cursor'] else ''))
        out['pages'] += 1
        got = page.get('settlements') if isinstance(page, dict) else None
        if not isinstance(got, list):  # an empty read of the demo API, never the end of the history (#3547)
            raise _paging_incomplete('Kalshi demo settlements', 'page_malformed', out['pages'])
        rows += got
        state['cursor'] = page.get('cursor') or ''
        if not state['cursor'] or not got:
            done = True
            break
    out['read'] = len(rows)
    tickers = set()
    for s in rows:  # ...then write
        row = _settlement(s)
        if row is None:
            out['skipped'] += 1
            continue
        if con.execute('INSERT OR IGNORE INTO settlements(venue, ticker, settled_at, result, yes_value, yes_count, '
                       'no_count, revenue, fee_reported, raw) VALUES(?,?,?,?,?,?,?,?,?,?)', row).rowcount:
            out['new'] += 1
            tickers.add(row[1])
        state['newest'] = max(state['newest'], row[2], key=_ts)
    if done:
        con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (SETTLE_SINCE, state['newest']))
        con.execute('DELETE FROM meta WHERE key=?', (SETTLE_RESUME,))
    else:
        con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (SETTLE_RESUME, json.dumps(state)))
        out['done'] = False
    if tickers:
        out['closed'] = sum(1 for t in match(con)['closed'] if t['exit'] == 'settlement' and t['symbol'] in tickers)
    return out


def _settlements_failed(con, error: str, now: datetime) -> dict:
    """Record a failed settlements pass (``SETTLE_ERROR``: the error, when it failed first and last, how many passes in a
    row) and return it for ``sync()['settlements']``. After ``SETTLE_RESUME_RETRIES`` failed passes in a row a saved
    resume cursor is dropped, so a cursor the API keeps refusing restarts the sweep instead of stalling it."""
    prev = _meta_json(con, SETTLE_ERROR) or {}
    at = now.isoformat(timespec='seconds')
    failures = int(prev.get('failures') or 0) + 1
    record = {'error': error, 'failed_at': at, 'failing_since': prev.get('failing_since') or at, 'failures': failures}
    if failures >= SETTLE_RESUME_RETRIES and _meta(con, SETTLE_RESUME) is not None:
        con.execute('DELETE FROM meta WHERE key=?', (SETTLE_RESUME,))
        record['resume_dropped'] = True
    con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (SETTLE_ERROR, json.dumps(record)))
    con.commit()
    return record


def settlements_health(con, now: datetime | None = None) -> dict:
    """Whether settlements are being read: ``ok_at`` (the last pass that read them), and while passes fail ``error``,
    ``failed_at``, ``failing_since``, ``failures`` (passes in a row) and ``age_s`` (seconds since it started failing).
    Served in ``summary()`` so a read that keeps failing is visible, not only a missing close."""
    now = now or datetime.now(timezone.utc)
    err = _meta_json(con, SETTLE_ERROR)
    out = {'ok_at': _meta(con, SETTLE_OK), 'error': None}
    if err:
        try:
            age = int(now.timestamp()) - _epoch(err.get('failing_since') or '')
        except ValueError:
            age = None
        out.update({k: err.get(k) for k in ('error', 'failed_at', 'failing_since', 'failures')}, age_s=age)
    return out


def sync() -> dict:
    """One ledger pass: new fills, then the strategy account's reported fees, then the fills' attribution, then Kalshi
    demo settlements; each step in its own guard, so one failing never stops the others (an error is kept under that
    step's key). ``alpaca`` and ``kalshi`` are the new fill counts; ``fees`` (``sync_alpaca_fees``'s counts, or
    ``{error}``), ``fee_links`` (``attach_fees``'s counts, or ``{error}``), ``attribution_totals`` (every fill's status,
    all time), ``stop_alphas`` (``relabel_stops``, or
    ``{error}``) and ``settlements`` (this pass, or the
    failure with ``failures`` and ``failing_since``) are dicts, never numbers, because the ledger job
    (``terminal/scheduler.py``) and ``ops/jobs/alerts.py`` add up this result's top-level numbers as new fills."""
    con = _db()
    out = {}
    for name, fn in (('alpaca', sync_alpaca), ('kalshi', sync_kalshi), ('bybit', sync_bybit_spot)):
        try:
            out[name] = fn(con)
            con.commit()
        except Exception as e:
            out[name] = f'error: {type(e).__name__}: {e}'[:200]
    try:  # v5: the strategy account only; the pass is one savepoint, so a failure stores nothing of it
        out['fees'] = sync_alpaca_fees(con)
        con.commit()
    except Exception as e:
        out['fees'] = {'error': f'{type(e).__name__}: {e}'[:200]}
    try:  # v6: the reported fees joined to the strategy account's fills (a dict, never a number)
        out['fee_links'] = attach_fees(con)
        con.commit()
    except Exception as e:
        con.rollback()
        out['fee_links'] = {'error': f'{type(e).__name__}: {e}'[:200]}
    try:
        out['attribution_totals'] = attribute(con, lookup=_order_lookup())
        con.commit()
    except Exception as e:
        con.rollback()
        out['attribution_totals'] = f'error: {type(e).__name__}: {e}'[:200]
    try:  # the fill record's owner of each stop fill, from the attribution just made (a dict, never a number)
        out['stop_alphas'] = relabel_stops(con)
    except Exception as e:
        out['stop_alphas'] = {'error': f'{type(e).__name__}: {e}'[:200]}
    now = datetime.now(timezone.utc)
    try:
        out['settlements'] = sync_kalshi_settlements(con)
        con.execute('DELETE FROM meta WHERE key=?', (SETTLE_ERROR,))
        con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (SETTLE_OK, now.isoformat(timespec='seconds')))
        con.commit()
    except Exception as e:
        con.rollback()
        try:
            out['settlements'] = _settlements_failed(con, f'{type(e).__name__}: {e}'[:200], now)
        except Exception as e2:  # the record itself failed (e.g. the database is locked): still say so
            out['settlements'] = {'error': f'{type(e).__name__}: {e}'[:200], 'record_error': f'{type(e2).__name__}: {e2}'[:200]}
    con.close()
    return out


# ------------------------------------------------------------------ attribution (v3)

def _ts(s) -> str:
    """A UTC timestamp to the second, for comparison ('2026-09-27T19:09:00')."""
    return str(s or '')[:19].replace(' ', 'T')


def _order_lookup():
    """The Alpaca order by id (``GET /v2/orders/{id}``, the read ``_tag`` makes), or None without an account."""
    from lab.trading.live import Alpaca
    api = Alpaca()
    return (lambda order_id: api.get(f'/v2/orders/{order_id}')) if api.configured else None


def _ro(path: Path) -> sqlite3.Connection | None:
    """A read-only connection to a sibling database on the volume, or None when it does not exist (never created)."""
    if not path.exists():
        return None
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def split_records(path: Path | None = None) -> list[dict]:
    """``fill_splits.jsonl`` as ``lab.accounting.fill_nav.flush_splits`` writes it: exact duplicate lines dropped (a crash can
    append a batch twice), lines that do not parse skipped (a torn write). A missing file is no records."""
    if path is None:
        from lab.accounting.fill_nav import SPLITS
        path = DB.parent / SPLITS
    if not path.exists():
        return []
    seen, out = set(), []
    with open(path, 'rb') as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line in seen:
                continue
            seen.add(line)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                out.append(r)
    return out


def _refused(rec: dict) -> bool:
    """A submission the broker refused (HTTP 4xx, e.g. a duplicate client id): it created no order, so no fill."""
    return not rec.get('order_id') and bool(re.match(r'HTTPError: HTTP Error 4\d\d', str(rec.get('submit_error') or '')))


def _one(recs: list[dict]) -> dict | None:
    """The record when every candidate says the same (symbol, side, split), else None (ambiguous)."""
    keys = {json.dumps([r.get('symbol'), r.get('side'), r.get('split')], sort_keys=True, default=str) for r in recs}
    return recs[0] if len(keys) == 1 else None


class _KalshiSources:
    """What placed each Kalshi demo order: the probe history and ``kalshi_trader``'s ``demo_orders`` (read-only)."""

    def __init__(self):
        self.probes = _probe_orders()
        self.orders, authors = {}, {}
        con = _ro(DB.parent / 'scanners.sqlite')
        if con is None:
            return
        try:
            cols = {r[1] for r in con.execute('PRAGMA table_info(demo_orders)')}
            extra = ', decision_price, split' if {'decision_price', 'split'} <= cols else ''  # #529: a pre-column table reads as before
            for r in con.execute(f'SELECT order_id, scanner, kind, signal_id{extra} FROM demo_orders WHERE order_id IS NOT NULL ORDER BY id'):
                self.orders.setdefault(r['order_id'], dict(r))
            ids = sorted({r['signal_id'] for r in self.orders.values() if r['scanner'] == 'ai_forecast' and r['signal_id']})
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for r in con.execute(f'SELECT id, meta FROM signals WHERE id IN ({",".join("?" * len(chunk))})', chunk):
                    try:
                        fid = str(json.loads(r['meta'] or '{}').get('forecast_id') or '')
                    except (ValueError, AttributeError):
                        continue
                    authors[r['id']] = 'analyst' if fid.startswith('analyst-') else 'curated'  # scanners.ai_author
        except sqlite3.Error:
            pass
        finally:
            con.close()
        for r in self.orders.values():
            r['author'] = authors.get(r['signal_id'])

    def of(self, order_id: str) -> dict:
        if order_id in self.probes:
            return {'tag': 'probe', 'status': 'direct', 'basis': 'probe order (probes.jsonl)', 'source': 'probe', 'effect': None}
        r = self.orders.get(order_id)
        if r and r['scanner']:
            source = f"ai_forecast:{r['author']}" if r['scanner'] == 'ai_forecast' and r['author'] else r['scanner']
            effect = {'entry': 'open', 'exit': 'close'}.get(r['kind'])
            return {'tag': r['scanner'], 'status': 'direct', 'basis': f"demo_orders ({r['kind']})", 'source': source,
                    'effect': effect, 'ref_price': _num(r.get('decision_price')), 'split': _joint_split(r)}
        return {'tag': 'other', 'status': 'unattributed', 'basis': 'no demo order or probe record names this order',
                'source': None, 'effect': None}


def _joint_split(r: dict) -> dict[str, float] | None:
    """The per-scanner split a joint Kalshi exit's demo order recorded (``split`` JSON, #529 item 5): a dict over the
    scanners the owner ``a,b`` names, finite fractions in [0, 1] summing to at most 1; else None (an entry, a single
    owner, an order from before the column, an unreadable or inconsistent record)."""
    names = [x for x in str(r.get('scanner') or '').split(',') if x]
    if r.get('kind') != 'exit' or len(names) < 2 or not r.get('split'):
        return None
    try:
        doc = json.loads(r['split'])
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict) or not doc or not set(doc) <= set(names):
        return None
    out = {}
    for name, f in doc.items():
        v = _num(f)
        if v is None or v < 0 or v > 1 + DUST:
            return None
        out[name] = v
    return out if sum(out.values()) <= 1 + DUST else None


class _Pass:
    """One ``attribute`` pass: the sources, each read once and only when a fill needs it."""

    def __init__(self, con, lookup, pending: list[dict]):
        self.con, self.lookup, self.pending, self.lookups = con, lookup, pending, 0
        self._splits = self._owners = self._kalshi = None

    def kalshi(self) -> _KalshiSources:
        if self._kalshi is None:
            self._kalshi = _KalshiSources()
        return self._kalshi

    def splits(self) -> tuple[dict, dict]:
        if self._splits is None:
            by_oid, by_cid = defaultdict(list), defaultdict(list)
            for r in split_records():
                if r.get('order_id'):
                    by_oid[r['order_id']].append(r)
                if r.get('cid'):
                    by_cid[r['cid']].append(r)
            self._splits = (by_oid, by_cid)
        return self._splits

    def owner(self, fill_id: str):
        """``(alpha, lag_s)``: the owner the mainnet fill record named for this Alpaca fill (``fill_quality.sqlite``)
        and how many seconds after the fill it recorded it (None when a time does not parse); ``...`` if no record."""
        if self._owners is None:
            self._owners = {}
            ids = [f['id'] for f in self.pending if f['venue'] == 'alpaca']
            con = _ro(DB.parent / 'fill_quality.sqlite')
            if con is not None:
                try:
                    for i in range(0, len(ids), 500):
                        chunk = ids[i:i + 500]
                        q = ("SELECT fill_id, alpha, ts, recorded_at FROM fills WHERE venue='alpaca' AND env='paper' "
                             f"AND fill_id IN ({','.join('?' * len(chunk))})")
                        for r in con.execute(q, chunk):
                            try:
                                lag = _epoch(r['recorded_at'] or '') - _epoch(r['ts'] or '')
                            except ValueError:
                                lag = None
                            self._owners[r['fill_id']] = (r['alpha'], lag)
                except sqlite3.Error:
                    pass
                finally:
                    con.close()
        return self._owners.get(fill_id, ...)

    def order(self, order_id: str, fetch: bool) -> dict | None:
        """The Alpaca order's client id and submit time (``order_meta``); looked up once when ``fetch`` allows it."""
        if not order_id:
            return None
        row = self.con.execute('SELECT * FROM order_meta WHERE order_id=?', (order_id,)).fetchone()
        if row:
            return dict(row)
        if not (fetch and self.lookup and self.lookups < LOOKUPS_PER_PASS):
            return None
        self.lookups += 1
        try:
            order = self.lookup(order_id)
        except Exception:
            return None
        if not isinstance(order, dict):
            return None
        _remember_order(self.con, order_id, order)
        return {'order_id': order_id, 'client_order_id': order.get('client_order_id') or '', 'submitted_at': order.get('submitted_at')}


def _unattributed(basis: str, **kw) -> dict:
    return {'status': 'unattributed', 'basis': basis, 'allocs': [], 'unattributed_frac': 1.0, **kw}


def _split_fields(rec: dict) -> dict:
    return {'split_cid': rec.get('cid'), 'split_order_id': rec.get('order_id'), 'split_path': rec.get('path'),
            'split_submitted_at': rec.get('submitted_at'), 'split_sent_at': rec.get('sent_at'),
            'split_ref_price': _num(rec.get('ref_price')), 'source': rec.get('path')}


def _alpaca_effect(f: dict) -> str | None:
    """``fill_meta.effect`` of an Alpaca fill from its side: a ``sell`` closes a long, a ``sell_short`` opens a short, a
    ``buy`` is unknown. An option fill is unknown either way: Alpaca writes a sell to open a contract as ``sell`` (the
    open or close is on the order's ``position_intent``), so a sell of a contract the ledger holds no long of opens a
    short lot instead of booking an unmatched close (ADR 0037, plan 2026-11-13-options-sleeve-order-path A1b)."""
    return None if options_fence.is_option(f['symbol']) else {'sell': 'close', 'sell_short': 'open'}.get(f['side'])


def _attribute_alpaca(p: _Pass, f: dict) -> dict:
    tag, oid = f['tag'], f['order_id']
    effect = _alpaca_effect(f)
    if tag == 'other':  # provisional when the order lookup failed as the fill was synced (``_tag`` cached nothing)
        cached = p.con.execute('SELECT tag FROM order_tags WHERE order_id=?', (oid,)).fetchone()
        if cached is not None:
            tag = cached['tag']  # a later fill's lookup of the same order succeeded and cached its tag (#520)
        elif p.lookup:
            order = p.order(oid, fetch=True)
            if order is not None:
                tag = _alpaca_tag(order['client_order_id'])
                p.con.execute('INSERT OR REPLACE INTO order_tags VALUES(?,?)', (oid, tag))
        if tag != f['tag']:
            p.con.execute('UPDATE fills SET tag=? WHERE id=?', (tag, f['id']))
    if tag == 'probe':
        return {'status': 'direct', 'basis': 'probe order', 'source': 'probe', 'effect': effect, 'allocs': [('probe', 1.0)],
                'unattributed_frac': 0.0}
    if tag != 'strategy':
        return _unattributed('not an order the bot placed', effect=effect)
    by_oid, by_cid = p.splits()
    rec, how = None, None
    if by_oid.get(oid):
        rec, how = _one(by_oid[oid]), 'order id'
        if rec is None:
            return _unattributed('several different split records name this order id', effect=effect)
    order = p.order(oid, fetch=rec is None)  # its client id: joins a timed-out submission, or says which path sent it
    placed = (order or {}).get('submitted_at') or f['at']
    if rec is None and order and order['client_order_id']:
        cands = [r for r in by_cid.get(order['client_order_id'], []) if not r.get('order_id') and not _refused(r)]
        if cands:
            rec, how = _one(cands), 'client order id'
            if rec is None:
                return _unattributed('several different split records name this client order id', effect=effect)
    base = {'effect': effect, 'client_order_id': (order or {}).get('client_order_id') or None}
    if rec is not None:
        fields = base | _split_fields(rec)
        if (str(rec.get('symbol') or '').replace('/', '') != f['symbol'].replace('/', '')
                or rec.get('side') != f['side'].split('_')[0]):
            return _unattributed(f"the split record found by {how} does not match the fill "
                                 f"({rec.get('symbol')} {rec.get('side')})", **fields)
        split = {k: _num(v) for k, v in (rec.get('split') or {}).items()} if isinstance(rec.get('split'), dict) else {}
        split = {k: v for k, v in split.items() if v is not None}
        if not split:
            why = f": {rec['inputs_error']}" if rec.get('inputs_error') else ''
            return _unattributed(f'the split record found by {how} {EMPTY_SPLIT}{why}', **fields)
        return {'status': 'split', 'basis': f'fill_splits.jsonl, joined by {how}', 'allocs': list(split.items()),
                'unattributed_frac': 1.0 - sum(split.values()), **fields}
    if _ts(placed) >= _ts(SPLITS_SINCE):
        return _unattributed('no split record in fill_splits.jsonl for this order', **base)
    return _pre_split(p, f, order, effect, base)


def _sleeve_names() -> frozenset:
    """Every sleeve name a stop's client id can name or abbreviate: the experiment files' names and the AI sleeve."""
    return frozenset({x.stem for x in EXPERIMENTS.glob('*.toml')} | {'ai-ideas'})


_TRIALS = RESULTS / 'trials.jsonl'
_BIRTHS: tuple = (None, None)  # ((mtime_ns, size) of _TRIALS, the births it gave)


def _sleeve_births() -> dict[str, datetime] | None:
    """Each experiment's first trial-row time in ``lab/results/trials.jsonl`` (append-only): a sleeve cannot have
    placed a stop before its experiment existed. Missing evidence never becomes evidence of absence (#666 review): an
    experiment with any row whose time cannot be read has no known birth (it is never dropped), and a non-blank row
    that names no experiment makes the whole read unusable (None: no date narrowing). An unreadable file is None."""
    global _BIRTHS
    try:
        st = _TRIALS.stat()
        key = (st.st_mtime_ns, st.st_size)
        if _BIRTHS[0] == key:
            return _BIRTHS[1]
        births: dict[str, datetime] | None = {}
        unknown: set[str] = set()
        with open(_TRIALS, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    name = row['experiment']
                    if not isinstance(name, str) or not name:
                        raise TypeError('no experiment')
                except (ValueError, KeyError, TypeError):
                    births = None  # a row we cannot assign could be anyone's earliest
                    break
                try:
                    at = datetime.fromisoformat(row['at'])
                except (ValueError, KeyError, TypeError):
                    unknown.add(name)
                    continue
                at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
                if name not in births or at < births[name]:
                    births[name] = at
        if births is not None:
            births = {n: t for n, t in births.items() if n not in unknown}
    except OSError:
        return None
    _BIRTHS = (key, births)
    return births


_FULL_NAME_STAMP = re.compile(r'\d{8}T\d{4}Z')  # lab.trading.live.stop_client_id's stamp: the id carries the full sleeve name


def _stop_sleeve(cid: str) -> tuple[str | None, str]:
    """The sleeve a stop's client id names, or (None, why). Two forms (``lab.trading.live.stop_client_id``):

    * ``lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}`` (critique round 4, rank 21): the whole name, so it names that sleeve
      when it is a known one, with no further rule.
    * ``lab-stop-{YYYYmmddHHMM}-{sleeve[:12]}-{SYM}`` (sent before): a part shorter than 12 characters is the whole
      name. A 12-character part may be cut from a longer name, so it names a sleeve only when exactly one known sleeve
      starts with it (``crypto-trend`` is ``crypto-trend-basket``'s first 12 characters too). Of several such sleeves,
      one whose experiment's first trial row is later than the stop's own UTC minute cannot have placed it and is
      dropped (#655: etf-tsmom-ls-presample-replication, first trial 2026-10-07, shares ``etf-tsmom-ls``'s 12
      characters); a sleeve with no trial row (``ai-ideas``) is never dropped."""
    stamp, _, rest = cid[len('lab-stop-'):].partition('-')
    part = rest.rpartition('-')[0]
    if _FULL_NAME_STAMP.fullmatch(stamp):
        return (part, '') if part in _sleeve_names() else (None, f'names no known sleeve ({part!r})')
    cands = sorted(n for n in _sleeve_names() if (n[:12] == part if len(part) >= 12 else n == part))
    if len(cands) > 1:
        try:
            at = datetime.strptime(stamp, '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
        except ValueError:
            at = None
        if at is not None:
            births = _sleeve_births()
            if births is not None:
                alive = [n for n in cands if n not in births or births[n] <= at + timedelta(minutes=1)]
                cands = alive or cands
    if len(cands) == 1:
        return cands[0], ''
    return None, (f"may be any of {len(cands)} sleeves ({', '.join(cands)})" if cands else f'names no known sleeve ({part!r})')


def _pre_split(p: _Pass, f: dict, order: dict | None, effect: str | None, base: dict) -> dict:
    """An Alpaca strategy fill of an order sent before split records existed (#378): ``inferred`` only where the
    placer is beyond doubt, else ``unattributed`` with the reason (QA511-A1).

    * A stop (``lab-stop-``): the sleeve its own client id names, when exactly one sleeve fits (``_stop_sleeve``).
    * A reconcile order (``lab-rec-``): no sleeve.
    * A session order: the fill record read its owner from the journal after the session saved its new targets, so it
      names the sleeves holding the symbol after the trade. For a sell that is who kept holding, not who sold: never
      used. For a fill that can only open (a crypto buy, spot crypto being long-only, or a short sale) the opener holds
      after the trade, so a single holder is the placer. An equity buy may cover a short (its placer then holds nothing
      afterwards) and several holders may include one that did not trade: both stay unattributed. The owner must have
      been read within ``RECORD_LAG_MAX_S`` of the fill, before a later session could move the holdings.
    Without the order's client id yet (no lookup this pass), it stays unattributed and is examined again."""
    pre = 'sent before split records (#378)'
    if order is None:
        return _unattributed(f'{pre}; its client order id is not known yet', **base)
    cid = order['client_order_id'] or ''
    if cid.startswith('lab-stop-'):
        sleeve, why = _stop_sleeve(cid)
        if sleeve is None:
            return _unattributed(f'{pre}; the stop client id {why}', **base)
        return {'status': 'inferred', 'basis': f"the stop order's client id names the sleeve ({cid})", 'source': 'stop',
                'allocs': [(sleeve, 1.0)], 'unattributed_frac': 0.0, **base}
    if cid.startswith('lab-rec-'):
        return _unattributed(f'{pre} by the reconciler, which names no sleeve', **base)
    if effect == 'close':
        return _unattributed(f'{pre}; the fill record names post-trade holders, not the seller', **base)
    rec = p.owner(f['id'])
    if rec is ...:
        return _unattributed(f'{pre} and not in the fill record', **base)
    alpha, lag = rec
    if lag is None or lag > RECORD_LAG_MAX_S:
        return _unattributed(f'{pre}; the fill record read its owner {lag}s after the fill, too late to be the placer', **base)
    if not alpha or alpha in NOT_SLEEVES:
        return _unattributed(f'{pre}; the fill record names no sleeve ({alpha!r})', **base)
    if '+' in alpha:
        return _unattributed(f'{pre}; the fill record names several post-trade holders ({alpha}), not which one traded', **base)
    if effect != 'open' and not _is_crypto(f['symbol']):
        return _unattributed(f'{pre}; an equity buy may cover a short, so its post-trade holder need not be the buyer', **base)
    return {'status': 'inferred', 'basis': 'the only post-trade holder the fill record named, for a fill that can only '
            'open (fill_quality.sqlite alpha)', 'source': alpha, 'allocs': [(alpha, 1.0)], 'unattributed_frac': 0.0, **base}


def _attribute_kalshi(p: _Pass, f: dict) -> dict:
    src = p.kalshi().of(f['order_id'])
    if src['tag'] != f['tag']:
        p.con.execute('UPDATE fills SET tag=? WHERE id=?', (src['tag'], f['id']))
    direct = src['status'] == 'direct'
    base = {'source': src['source'], 'effect': src['effect'], 'split_ref_price': src.get('ref_price')}
    split = src.get('split')
    if direct and split:  # a joint exit whose demo order recorded its per-scanner split (module doc): explicit, inferred
        return {'status': 'inferred', 'basis': src['basis'] + ' sold for ' + src['tag'] + '; the per-scanner split is the '
                'exit record\'s own convention (demo_orders split: pro rata by each scanner\'s open contracts at send '
                'time), not a fill fact', 'allocs': sorted(split.items()),
                'unattributed_frac': max(0.0, 1.0 - sum(split.values())), **base}
    return {'status': src['status'], 'basis': src['basis'], 'allocs': [(src['tag'], 1.0)] if direct else [],
            'unattributed_frac': 0.0 if direct else 1.0, **base}


def attribute(con, lookup=None) -> dict:
    """Give every fill without a final attribution its ``fill_meta`` row and ``fill_alloc`` rows (module doc).
    ``lookup(order_id)`` returns an order of the Alpaca strategy account (``sync`` passes it); without it no order is
    looked up. A fill of any account but ``LEGACY``'s stays ``unattributed``: its sources are not read (module doc).
    A ``direct`` Kalshi fill whose tag no longer names its allocation (v2 code, after a rollback, tags Kalshi fills
    ``probe``) is examined again, so a redeploy restores its tag. Returns the number of fills per
    ``attribution_status``, all time. The caller commits (the schema is completed first, ``_ensure``)."""
    _ensure(con)
    pending = [dict(r) for r in con.execute(
        "SELECT f.* FROM fills f LEFT JOIN fill_meta m ON m.fill_id = f.id "
        "WHERE m.fill_id IS NULL OR m.attribution_status = 'unattributed' "
        "OR (f.venue = 'kalshi' AND m.attribution_status = 'direct' AND NOT EXISTS "
        "(SELECT 1 FROM fill_alloc a WHERE a.fill_id = f.id AND a.strategy = f.tag)) ORDER BY f.at, f.id")]
    p = _Pass(con, lookup, pending)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    for f in pending:
        account = f['account']
        if f['venue'] not in LEGACY:
            a = _unattributed('unknown venue')
        elif account != LEGACY[f['venue']]:  # the sources below are the legacy accounts' own records
            a = _unattributed(f'no attribution source for the {account or "unknown"} account yet',
                              effect=_alpaca_effect(f) if f['venue'] == 'alpaca' else None)
        elif f['venue'] == 'alpaca':
            a = _attribute_alpaca(p, f)
        else:
            a = _attribute_kalshi(p, f)
        con.execute('INSERT OR REPLACE INTO fill_meta(fill_id, venue, client_order_id, effect, source, attribution_status, '
                    'attribution_basis, unattributed_frac, split_cid, split_order_id, split_path, split_submitted_at, '
                    'split_sent_at, split_ref_price, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
            f['id'], f['venue'], a.get('client_order_id'), a.get('effect'), a.get('source'), a['status'], a['basis'],
            a['unattributed_frac'], a.get('split_cid'), a.get('split_order_id'), a.get('split_path'),
            a.get('split_submitted_at'), a.get('split_sent_at'), a.get('split_ref_price'), now))
        con.execute('DELETE FROM fill_alloc WHERE fill_id=?', (f['id'],))
        sign = 1 if f['side'] == 'buy' else -1
        con.executemany('INSERT INTO fill_alloc(fill_id, strategy, frac, qty, status) VALUES(?,?,?,?,?)',
                        [(f['id'], name, frac, sign * f['qty'] * frac, a['status']) for name, frac in a['allocs']])
    counts = dict.fromkeys(STATUSES, 0)
    counts.update(con.execute('SELECT attribution_status, COUNT(*) FROM fill_meta GROUP BY attribution_status').fetchall())
    return counts


def relabel_stops(con, record: Path | None = None) -> dict:
    """Correct the fill record's owner (``fill_quality.sqlite`` ``alpha``, served as ``recent_fills[].alpha``) of every
    Alpaca strategy stop fill (client id ``lab-stop-``) to ``stop_alpha``'s, from the split record ``attribute`` joined
    (``fill_alloc``, status ``split``, path ``intraday_stop``), else the client id (critique round 4, rank 15), and keep
    ``stop_alpha``'s reason next to it (``alpha_basis``, served as ``recent_fills[].alpha_basis``; review of #747,
    finding 3: an ``unattributed`` says why). The record names an owner once, when it stores the fill
    (``_alpaca_meta``), so a row stored under the post-trade holder, or before the stop's split record was flushed, is
    relabelled on the next ledger pass. Only rows whose owner or reason differs are written; a fill the record does not
    hold is skipped, and without the record nothing is read or created. Run by ``sync`` after ``attribute``. Returns
    ``{'stops', 'relabelled', 'unattributed'}`` (a dict: ``sync``'s numbers are new fills): the stop fills the ledger
    holds, the record rows rewritten, and the stops whose owner is ``unattributed``."""
    where, params = _where(con, {'alpaca': STRATEGY})
    rows = con.execute(
        "SELECT f.id, COALESCE(NULLIF(m.client_order_id, ''), m.split_cid) AS cid, m.attribution_status, m.split_path "
        f"FROM fills f JOIN fill_meta m ON m.fill_id = f.id WHERE {where} "
        "AND (m.client_order_id LIKE 'lab-stop-%' OR m.split_cid LIKE 'lab-stop-%')", params).fetchall()
    want = {}
    for r in rows:
        split = None
        if r['attribution_status'] == 'split':
            split = {'path': r['split_path'], 'split': {a['strategy']: a['frac'] for a in con.execute(
                "SELECT strategy, frac FROM fill_alloc WHERE fill_id=? AND status='split'", (r['id'],))}}
        want[r['id']] = stop_alpha(r['cid'], split)
    path = record or DB.parent / 'fill_quality.sqlite'
    unattributed = sum(alpha == 'unattributed' for alpha, _ in want.values())
    if not want or not path.exists():
        return {'stops': len(want), 'relabelled': 0, 'unattributed': unattributed}
    from lab.marketdata import fills as record_db
    rec = record_db.connect(path)  # adds the alpha_basis column to a record from before it
    try:
        ids, have = sorted(want), {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            have.update((r[0], (r[1], r[2])) for r in rec.execute(
                "SELECT fill_id, alpha, alpha_basis FROM fills WHERE venue='alpaca' AND env='paper' "
                f"AND fill_id IN ({','.join('?' * len(chunk))})", chunk))
        changes = [(*want[fid], fid) for fid, now in have.items() if now != want[fid]]
        rec.executemany("UPDATE fills SET alpha=?, alpha_basis=? WHERE venue='alpaca' AND env='paper' AND fill_id=?", changes)
        rec.commit()
    finally:
        rec.close()
    return {'stops': len(want), 'relabelled': len(changes), 'unattributed': unattributed}


# ------------------------------------------------------------------ round trips

def _trip(venue, symbol, lot, q, exit_price, exit_fee_per, closed_at, exit_kind, exit_fill, exit_fee_known=True) -> dict:
    """One closed trip of ``q`` from ``lot``: fees are the entry fill's and the exit fill's (a settlement charges none);
    an option contract's gross is per share times ``options_fence.MULTIPLIER``. ``fee_omitted`` (present only then, so
    a book with every fee known reads byte for byte as before): either fill's fee is unknown (``fills.fee`` NULL), so
    ``fees`` holds only the known part and ``pnl`` is before the rest."""
    gross = (exit_price - lot['price']) * q * lot['sign'] * options_fence.multiplier(symbol)  # an option is priced per share
    fees = (lot['fee_per'] + exit_fee_per) * q
    known = lot.get('fee_known', True) and exit_fee_known
    return {'venue': venue, 'symbol': symbol, 'tag': lot['tag'], 'qty': q, 'direction': 'long' if lot['sign'] > 0 else 'short',
            'entry_price': lot['price'], 'exit_price': exit_price, 'opened_at': lot['at'], 'closed_at': closed_at,
            'fees': fees, 'gross': gross, 'pnl': gross - fees, 'exit': exit_kind, 'entry_fill': lot['fill'], 'exit_fill': exit_fill,
            **({} if known else {'fee_omitted': True})}


def _phantom_longs(lots: dict, symbol: str) -> list[dict]:
    """Before an Alpaca ``sell_short`` of ``symbol``: take any net long the ledger holds in it (all tags together) off
    the oldest long lots, as unmatched closes of a pre-ledger short (``match``)."""
    books = [b for k, b in list(lots.items()) if k[0] == 'alpaca' and k[1] == symbol and b]
    excess = sum(l['qty'] * l['sign'] for b in books for l in b)
    out = []
    for lot in sorted((l for b in books for l in b if l['sign'] > 0), key=lambda l: (l['at'], l['seq'])):
        if excess <= DUST:
            break
        q = min(excess, lot['qty'])
        out.append({'kind': 'unmatched_close', 'venue': 'alpaca', 'symbol': symbol, 'tag': lot['tag'], 'qty': q,
                    'direction': 'short', 'exit_price': lot['price'], 'closed_at': lot['at'], 'fees': lot['fee_per'] * q,
                    'exit': 'fill', 'exit_fill': lot['fill'], 'attribution': 'pre_ledger', 'reason': PRE_LEDGER_COVER})
        lot['qty'] -= q
        excess -= q
    for b in books:
        kept = [l for l in b if l['qty'] > DUST]
        b.clear()
        b.extend(kept)
    return out


def match(con=None, account: str | None = None) -> dict:
    """FIFO-matched round trips (``closed``), the lots still open (``open``) and the closes with no lot to close
    (``unmatched``: ``kind: 'unmatched_close'``, ``attribution: 'pre_ledger'``, no entry price and so no P&L).

    One account per venue (``_books``): by default the ``LEGACY`` accounts (Alpaca strategy, Kalshi demo), else only
    ``account``. Another account's fills are not read, so its lots can never close, net with or be taken as phantoms of
    these; settlements (the Kalshi demo account's) are read only with that account.

    Lots are kept per (venue, symbol, tag), so sleeves' and probes' lots never net. **Pooled, not per sleeve:** every
    Alpaca strategy sleeve shares the one ``strategy`` book, so a trip's ``entry_fill`` and ``exit_fill`` can belong to
    different sleeves; per-sleeve trips are built from ``fill_alloc`` (W1b). A Kalshi exit tagged with several scanners
    (``a,b``) closes those scanners' lots, oldest first. A closing fill (``effect``) never opens a lot on the other side.

    An Alpaca ``sell_short`` means the account was not long before the sale (Alpaca labels the side from the account's
    position). If the ledger's lots for the symbol, all tags together, are net long then, that long never existed: a
    buy covered a short opened before START and was booked as a new long. The excess is taken off the oldest long lots
    as unmatched closes of the pre-ledger short (``exit_fill``: that buy), before the sale is matched (QA511-A3). A buy
    covering a pre-ledger short with no later ``sell_short`` cannot be told from a new long: it stays a long lot.

    A Kalshi settlement closes every lot held in its market at what a YES contract paid (void: at cost), with no fee:
    Kalshi charges no settlement fee, and the payload's ``fee_cost`` restates the market's fill fees, which the lots
    already carry. It is served per trip as ``settlement_fee_reported`` (its share per contract) for reconciliation
    only. Contracts it settled beyond the ledger's lots are unmatched closes too."""
    books = _books(account)
    con = con or _db()
    where, params = _where(con, books)
    fills = [dict(r) for r in con.execute('SELECT f.*, m.effect AS effect FROM fills f LEFT JOIN fill_meta m '
                                          f'ON m.fill_id = f.id WHERE {where} ORDER BY f.at, f.id', params)]
    settled = [dict(r) for r in con.execute('SELECT * FROM settlements ORDER BY settled_at, venue, ticker')
               ] if books.get('kalshi') == KALSHI_DEMO else []
    events = sorted([(str(utc_stamp(f['at']) or ''), 0, i) for i, f in enumerate(fills)]
                    + [(str(utc_stamp(s['settled_at'])), 1, i) for i, s in enumerate(settled)])  # true time order (v7)
    lots: dict[tuple, deque] = defaultdict(deque)
    closed, unmatched, seq = [], [], 0
    for _, kind, i in events:
        if kind == 1:
            s = settled[i]
            keys = [k for k in lots if k[0] == s['venue'] and k[1] == s['ticker'] and lots[k]]
            held = sorted((lot for k in keys for lot in lots[k]), key=lambda l: l['seq'])  # lots open in event order
            count = (s['yes_count'] or 0) + (s['no_count'] or 0)
            reported = s['fee_reported'] / count if count and s['fee_reported'] is not None else None
            done = {1: 0.0, -1: 0.0}
            for lot in held:
                exit_ = s['yes_value'] if s['yes_value'] is not None else lot['price']
                closed.append(_trip(s['venue'], s['ticker'], lot, lot['qty'], exit_, 0.0, s['settled_at'], 'settlement', None)
                              | {'result': s['result'],
                                 'settlement_fee_reported': reported * lot['qty'] if reported is not None else None})
                done[lot['sign']] += lot['qty']
            for k in keys:
                lots[k].clear()
            for sign, n in ((1, s['yes_count']), (-1, s['no_count'])):
                if n is not None and n - done[sign] > DUST:
                    unmatched.append({'kind': 'unmatched_close', 'venue': s['venue'], 'symbol': s['ticker'], 'tag': None,
                                      'qty': n - done[sign], 'direction': 'long' if sign > 0 else 'short',
                                      'exit_price': s['yes_value'], 'closed_at': s['settled_at'], 'fees': 0.0,
                                      'exit': 'settlement', 'exit_fill': None, 'result': s['result'],
                                      'attribution': 'pre_ledger', 'reason': PRE_LEDGER})
            continue
        f = fills[i]
        qty, sign = f['qty'], 1 if f['side'] == 'buy' else -1
        fee_known = f['fee'] is not None  # NULL: the venue reported none (``sync_bybit_spot``); the trip says so
        fee_per = f['fee'] / qty if qty and fee_known else 0.0
        effect = f['effect'] or (_alpaca_effect(f) if f['venue'] == 'alpaca' else None)
        if f['venue'] == 'alpaca' and f['side'] == 'sell_short':
            unmatched += _phantom_longs(lots, f['symbol'])
        own = (f['venue'], f['symbol'], f['tag'])
        keys = [own]
        if f['venue'] == 'kalshi' and ',' in (f['tag'] or ''):
            keys += [(f['venue'], f['symbol'], t) for t in f['tag'].split(',') if t]
        while qty > DUST:
            heads = [lots[k] for k in keys if lots[k] and lots[k][0]['sign'] != sign]
            if not heads:
                break
            book = min(heads, key=lambda b: b[0]['seq'])
            lot = book[0]
            q = min(qty, lot['qty'])
            closed.append(_trip(f['venue'], f['symbol'], lot, q, f['price'], fee_per, f['at'], 'fill', f['id'], fee_known))
            lot['qty'] -= q
            qty -= q
            if lot['qty'] <= DUST:
                book.popleft()
        if qty > DUST:
            if effect == 'close':
                unmatched.append({'kind': 'unmatched_close', 'venue': f['venue'], 'symbol': f['symbol'], 'tag': f['tag'],
                                  'qty': qty, 'direction': 'long' if sign < 0 else 'short', 'exit_price': f['price'],
                                  'closed_at': f['at'], 'fees': fee_per * qty, 'exit': 'fill', 'exit_fill': f['id'],
                                  'attribution': 'pre_ledger', 'reason': PRE_LEDGER})
            else:
                seq += 1
                lots[own].append({'sign': sign, 'qty': qty, 'price': f['price'], 'fee_per': fee_per, 'fee_known': fee_known,
                                  'at': f['at'], 'fill': f['id'], 'tag': f['tag'], 'seq': seq})
    open_lots = [{'venue': k[0], 'symbol': k[1], 'tag': k[2], 'qty': l['qty'] * l['sign'], 'price': l['price'],
                  'opened_at': l['at'], 'fill': l['fill']} for k, book in lots.items() for l in book]
    return {'closed': closed, 'open': open_lots, 'unmatched': unmatched}


def round_trips(con=None, account: str | None = None) -> tuple[list[dict], list[dict]]:
    """FIFO-matched closed trades and remaining open lots (``match`` without the unmatched closes). Pooled per
    (venue, symbol, tag), not per sleeve (``match``); per-sleeve trips are W1b's. One account per venue (``match``)."""
    m = match(con, account)
    return m['closed'], m['open']


def summary(limit: int = 60, account: str | None = None) -> dict:
    """The desk's ledger view. ``closed``, ``open`` and ``by`` are pooled per (venue, tag): every Alpaca strategy
    sleeve is one ``strategy`` book (``match``); per-sleeve trips are W1b's. ``attribution`` counts fills per status;
    ``settlements_health`` says whether Kalshi settlements are being read (``settlements_health``); ``fees_omitted``
    (present only when nonzero) counts the closed trips whose ``fees`` lack a fee the venue did not report (``_trip``).
    Every count and
    list covers one account per venue: by default the ``LEGACY`` accounts, else only ``account`` (``match``);
    ``recent_fills`` keep v3's columns."""
    books = _books(account)
    con = _db()
    m = match(con, account)
    closed, open_lots = m['closed'], m['open']
    by = defaultdict(lambda: {'trades': 0, 'pnl': 0.0, 'fees': 0.0, 'wins': 0})
    for t in closed:
        b = by[f"{t['venue']}:{t['tag']}"]
        b['trades'] += 1
        b['pnl'] += t['pnl']
        b['fees'] += t['fees']
        b['wins'] += t['pnl'] > 0
    where, params = _where(con, books)
    fills = [dict(r) for r in con.execute(f'SELECT {FILL_COLS} FROM fills f WHERE {where} ORDER BY f.at DESC LIMIT ?',
                                          (*params, limit))]
    total_fills = con.execute(f'SELECT COUNT(*) FROM fills f WHERE {where}', params).fetchone()[0]
    by_venue = {v: n for v, n in con.execute(f'SELECT f.venue, COUNT(*) FROM fills f WHERE {where} GROUP BY f.venue', params)}
    attribution = dict.fromkeys(STATUSES, 0)
    attribution.update(con.execute('SELECT m.attribution_status, COUNT(*) FROM fill_meta m JOIN fills f ON f.id = m.fill_id '
                                   f'WHERE {where} GROUP BY m.attribution_status', params).fetchall())
    health = settlements_health(con)
    con.close()
    omitted = sum(1 for t in closed if t.get('fee_omitted'))
    return {'since': START, 'fills': total_fills, 'fills_by_venue': by_venue, 'recent_fills': fills, 'closed': list(reversed(closed))[:limit],
            'open': open_lots, 'by': dict(by), 'realized_pnl': sum(t['pnl'] for t in closed),
            'fees': sum(t['fees'] for t in closed), **({'fees_omitted': omitted} if omitted else {}), 'unmatched_closes': list(reversed(m['unmatched']))[:limit],
            'unmatched_total': len(m['unmatched']), 'attribution': attribution, 'settlements_health': health}


def sleeve_fills(since, path: Path | None = None) -> list[dict] | None:
    """The Alpaca strategy account's fills at or after ``since`` (an ISO time), oldest first, with the sleeves their
    split records give them: what ``lab.desk.alphas`` books as a sleeve's realized P&L since its NAV point and the stops it
    executed since its last session (critique round 4, ranks 2 and 23). Each row is ``{id, order_id, symbol, side, qty,
    price, fee, at, status, path, sleeves, client_order_id, bot, split_empty}``: ``fee`` the ledger's (the 25 bp crypto
    estimate, 0 for equities), ``status`` its ``attribution_status`` (None before ``attribute`` reached it), ``path`` its
    split record's (``crypto_session``, ``equity_session``, ``reconcile`` or ``intraday_stop``) and ``sleeves``
    ``{sleeve: signed fraction}`` from that record (``fill_alloc`` rows of status ``split``); any other fill (a probe, an
    order the bot did not place, one whose split record is not read yet) has ``{}``. ``client_order_id`` is its order's
    (the attribution's, else the order lookup's, else the split record's; None when not looked up yet) and ``bot``
    whether the bot placed it (review of #747, finding 1): True for a ``lab-`` order, False for a probe or an order the
    bot did not place, None while its order's lookup has not succeeded (``_tag``: a provisional ``other``).
    ``split_empty`` is True for an ``unattributed`` fill whose split record was joined and matches it but has an empty
    split (``EMPTY_SPLIT``): final and no sleeve's, as ``lab.accounting.fill_nav`` books it (#760, review of #747); False for every
    other fill, a missing, ambiguous or mismatched record included. Read-only, never creating the ledger: None when it
    does not exist, cannot be read or ``since`` is not a time (never an empty list for an unread ledger)."""
    t0 = _utc_time(since)
    try:
        con = _ro(path or DB) if t0 is not None else None
    except sqlite3.Error:
        return None
    if con is None:
        return None
    try:
        where, params = _where(con, {'alpaca': STRATEGY})
        rows = [dict(r) for r in con.execute(
            'SELECT f.id, f.order_id, f.symbol, f.side, f.qty, f.price, f.fee, f.at, m.attribution_status AS status, '
            'm.split_path AS path, m.attribution_basis AS basis, f.tag, t.tag AS order_tag, '
            "COALESCE(NULLIF(m.client_order_id, ''), NULLIF(o.client_order_id, ''), m.split_cid) AS client_order_id "
            'FROM fills f LEFT JOIN fill_meta m ON m.fill_id = f.id LEFT JOIN order_tags t ON t.order_id = f.order_id '
            f'LEFT JOIN order_meta o ON o.order_id = f.order_id WHERE {where} '
            'AND f.at >= ? ORDER BY f.at, f.id', (*params, t0.strftime('%Y-%m-%dT%H:%M:%S')))]  # to the second, on the index
        rows = [r for r in rows if (_utc_time(r['at']) or t0) >= t0]  # to the microsecond; a row whose time is unread stays
        allocs: dict[str, dict] = defaultdict(dict)
        ids = [r['id'] for r in rows]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for a in con.execute("SELECT fill_id, strategy, frac FROM fill_alloc WHERE status='split' "
                                 f"AND fill_id IN ({','.join('?' * len(chunk))})", chunk):
                allocs[a['fill_id']][a['strategy']] = a['frac']
    except sqlite3.Error:
        return None
    finally:
        con.close()
    return [{k: v for k, v in r.items() if k not in ('tag', 'order_tag', 'basis')}
            | {'sleeves': dict(allocs.get(r['id']) or {}) if r['status'] == 'split' else {}, 'bot': _bot(r['order_tag'], r['tag']),
               'split_empty': r['status'] == 'unattributed' and r['path'] is not None and EMPTY_SPLIT in (r['basis'] or '')}
            for r in rows]


UNOWNED = ('reconcile', 'probe', 'unattributed')  # ``fill_sleeve``'s labels for a fill no sleeve owns


def is_sleeve(name) -> bool:
    """Whether an owner name can be a sleeve: a non-empty name outside ``NOT_SLEEVES`` and not a netted ``a+b``."""
    return isinstance(name, str) and bool(name) and name not in NOT_SLEEVES and '+' not in name


def fill_sleeve(owners, *, path: str | None = None, cid: str | None = None, tag: str | None = None) -> dict:
    """The one rule naming a fill's sleeve (#3007), read by the Trades column (``terminal/service.py`` ``fill_rows``),
    the Journal's positions and trades and a strategy's order list (``lab.desk.pnl_calendar``). ``owners``: the fill's
    ``(name, frac, status)`` (its ``fill_alloc`` rows; a perps fill's one ``alpha``). The sleeve is the owner with the
    largest share (ties by name) among names ``is_sleeve`` accepts, ``attribution`` its alloc status (``split``,
    ``inferred``, ``direct``) and ``share`` its fraction (below 1 when the order served several sleeves). With no such
    owner, ``sleeve`` is None and ``attribution`` one of ``UNOWNED``: ``reconcile`` for a reconcile order (its split
    path, or a ``lab-rec-`` client id), ``probe`` for an execution probe, else ``unattributed``; never a strategy name."""
    named = sorted(((str(o[0]), abs(o[1] or 0.0), o[2] if len(o) > 2 else None) for o in owners or [] if is_sleeve(o[0])),
                   key=lambda o: (-o[1], o[0]))
    if named:
        name, frac, status = named[0]
        return {'sleeve': name, 'attribution': status or 'direct', 'share': round(min(frac, 1.0), 4)}
    if path == 'reconcile' or str(cid or '').startswith('lab-rec-'):
        return {'sleeve': None, 'attribution': 'reconcile', 'share': None}
    return {'sleeve': None, 'attribution': 'probe' if tag == 'probe' else 'unattributed', 'share': None}


def _split_owners(order_id, orders: dict) -> tuple | None:
    """``(owners, path, cid)`` of a fill of an account ``attribute`` does not read (Bybit demo spot: only the ``LEGACY``
    accounts' sources are attributed) from its order's line in ``fill_splits.jsonl`` (the crypto session's Bybit orders
    share it since #2827), joined by the venue order id (the ledger's ``order_id`` less its ``<account>/`` scope); None
    when the order has no line."""
    r = orders.get(str(order_id or '').removeprefix(BYBIT_DEMO + '/'))
    if r is None:
        return None
    return [(k, _num(v) or 0.0, 'split') for k, v in r['split'].items()], r.get('path'), r.get('cid')


def fill_sleeves(con, ids) -> dict[str, dict]:
    """``{fill_id: fill_sleeve(...) | {order_id, client_order_id, path}}`` for the ledger fills ``ids``, read from
    ``fill_alloc`` (every status), ``fill_meta`` and ``order_meta`` (client id as ``sleeve_fills`` takes it); a Bybit
    demo spot fill, which ``attribute`` does not reach, from its order's split record (``_split_owners``). A ledger
    without the attribution tables gives each fill its ``unattributed`` label; an id the ledger lacks is left out."""
    ids = list(dict.fromkeys(i for i in ids if i is not None))
    out: dict[str, dict] = {}
    orders: dict | None = None  # the split records by venue order id, read once and only for a Bybit spot fill
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        try:
            rows = con.execute(
                'SELECT f.id, f.order_id, f.tag, m.split_path AS path, '
                "COALESCE(NULLIF(m.client_order_id, ''), NULLIF(o.client_order_id, ''), m.split_cid) AS cid, "
                'm.attribution_basis AS basis '
                'FROM fills f LEFT JOIN fill_meta m ON m.fill_id = f.id LEFT JOIN order_meta o ON o.order_id = f.order_id '
                f'WHERE f.id IN ({marks})', chunk).fetchall()
            allocs: dict[str, list] = defaultdict(list)
            for a in con.execute(f'SELECT fill_id, strategy, frac, status FROM fill_alloc WHERE fill_id IN ({marks})', chunk):
                allocs[a[0]].append((a[1], a[2], a[3]))
        except sqlite3.Error:  # a ledger from before the attribution tables: the fills only
            rows = [(*r, None, None, None) for r in con.execute(f'SELECT id, order_id, tag FROM fills WHERE id IN ({marks})', chunk)]
            allocs = defaultdict(list)
        for fid, order_id, tag, path, cid, basis in rows:
            owners = allocs.get(fid)
            if not owners and str(order_id or '').startswith(BYBIT_DEMO + '/'):
                if orders is None:
                    try:
                        orders = {str(r['order_id']): r for r in split_records()
                                  if r.get('order_id') is not None and isinstance(r.get('split'), dict)}
                    except OSError:  # an unreadable record names no sleeve: the fills stay unattributed
                        orders = {}
                owners, path, cid = _split_owners(order_id, orders) or (owners, path, cid)
            out[fid] = fill_sleeve(owners, path=path, cid=cid, tag=tag) | {
                'order_id': order_id, 'client_order_id': cid, 'path': path, 'basis': basis}
    return out


def _ledger_row(r: dict) -> bool:
    """A fill row the ledger holds (Alpaca, Kalshi, Bybit demo spot, its id scoped ``bybit:demo/``), not a perps fill-log row."""
    return r.get('id') is not None and (r.get('venue') in LEGACY or r.get('account') == BYBIT_DEMO
                                        or str(r['id']).startswith(BYBIT_DEMO + '/'))


def sleeve_fields(rows, con=None) -> list[dict]:
    """Copies of fill rows (``fill_rows``' shape: the ledger's and the perps fill log's) with ``sleeve``,
    ``attribution`` and ``share`` (``fill_sleeve``). A ledger fill (``_ledger_row``) reads ``fill_sleeves`` (and its
    ``order_id`` when the row has none); a perps
    fill names its ``alpha``, else its ``owners`` split evenly. A ledger that cannot be read labels its fills
    ``unattributed`` and says so in ``attribution_error``, never a guessed sleeve. An ``unattributed`` fill also
    carries ``attribution_basis``, the reason (#3007): the ledger's own ``fill_meta.attribution_basis`` (a fill placed
    before split records existed, ``SPLITS_SINCE``, says so there), else why there is none."""
    rows = [dict(r) for r in rows or [] if isinstance(r, dict)]
    ledger_ids = [r['id'] for r in rows if _ledger_row(r)]
    found, error = {}, None
    if ledger_ids:
        own = con is None
        try:
            c = _ro(DB) if own else con
            if c is None:
                error = 'the ledger does not exist'
            else:
                try:
                    found = fill_sleeves(c, ledger_ids)
                finally:
                    if own:
                        c.close()
        except sqlite3.Error as e:
            error = f'{type(e).__name__}: {str(e)[:120]}'
    for r in rows:
        if _ledger_row(r):
            got = found.get(r.get('id')) or fill_sleeve(None, tag=r.get('tag'))
            r.update({k: got[k] for k in ('sleeve', 'attribution', 'share')})
            if got['attribution'] == 'unattributed':  # #3007: why no sleeve owns it, as ``attribute`` recorded it
                r['attribution_basis'] = got.get('basis') or ('not attributed yet' if r.get('id') in found else
                                                              'the ledger holds no attribution row for this fill')
            if r.get('order_id') is None and got.get('order_id'):
                r['order_id'] = got['order_id']
            if error:
                r['attribution_error'] = error
        else:
            owners = [(r['alpha'], 1.0, 'direct')] if r.get('alpha') else [
                (o, 1.0 / len(r['owners']), 'direct') for o in r.get('owners') or []]
            r.update(fill_sleeve(owners, tag=r.get('tag')))
            if r['attribution'] == 'unattributed':
                r['attribution_basis'] = 'the perps fill log recorded no owner (alpha) for this fill'
    return rows


def _bot(order_tag: str | None, tag: str | None) -> bool | None:
    """Whether the bot placed a fill's order: its cached order tag (``order_tags``, written once the lookup succeeded),
    else the fill's own tag; an ``other`` with no cached tag is provisional (``_tag``: the lookup failed), so None."""
    t = order_tag or tag
    if t == 'strategy':
        return True
    if t == 'probe' or order_tag:
        return False
    return None


def _utc_time(stamp) -> datetime | None:
    """An ISO time (``Z`` or an offset; naive is UTC) as an aware UTC datetime, or None."""
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
