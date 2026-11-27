"""Keyless, read-only recorder of the venues' public liquidation feeds, for ``perp-liquidation-reversion`` (#3365).

The study (``lab/experiments/perp-liquidation-reversion.toml``, QUEUE row 95, #3255) is forward only: no free archive
of these feeds exists, so this recorder is its data. It keeps the raw pushes and a heartbeat, and computes nothing
from them but counts and coverage: no notional, signal, return or P&L before the study's one look.

Feeds (mainnet public websockets, no key, no account, no order of any kind):

* Bybit v5 ``allLiquidation.<COIN>USDT`` on ``wss://stream.bybit.com/v5/public/linear`` for the toml's 11 coins
  (``COINS``), the study's feed. Each push: ``{topic, type, ts, data: [{T, s, S, v, p}]}``; ``T`` is Bybit's push time
  (ms), ``s`` the symbol, ``S`` the side of the position liquidated (``Buy``: a long was liquidated, a forced sell;
  ``Sell``: a short, a forced buy; ``liquidated_side``, ``forced_flow``), ``v`` the size in coins, ``p`` the
  bankruptcy price (not the fill). A ``{"op": "ping"}`` every ``PING_S`` (Bybit drops a connection idle 30 s).
* OKX v5 ``liquidation-orders`` (``instType SWAP``) on ``wss://ws.okx.com/ws/v5/public``, a cross-check only:
  OKX pushes every swap's liquidations; only the 11 coins' ``<COIN>-USDT-SWAP`` items are kept. A text ``ping``
  every ``PING_S`` (OKX drops a connection silent 30 s).

Files, under ``root`` (production: ``<DESK_DATA_DIR>/liquidations``, the volume; append-only, one file per UTC day of
receipt, a past day gzipped by the recorder at the day's turn):

* ``<venue>/<YYYY-MM-DD>.ndjson[.gz]``: one line per kept push, ``{"rx": <receipt ms>, "m": <the push>}``, the push's
  fields as the venue sent them (strings stay strings).
* ``<venue>/beats/<YYYY-MM-DD>.ndjson[.gz]``: the heartbeat, one line per event: ``up`` once every subscription is
  acknowledged (it starts a session, named by its ``t``), ``beat`` every ``BEAT_S`` while a frame arrived within
  ``LIVE_S``, and ``down`` with its ``reason`` when the session ends or a connection attempt fails. Each line also
  carries the day's ``messages`` count and the ``last_message`` receipt time.

The extension is ``.ndjson``, not ``.jsonl``, on purpose: the desk database import (``lab/core/desk_db.py``) and the
hourly decision-record backup (``lab/core/backup.py``) take every ``*.jsonl``; raw market data is neither, and the
nightly volume backup copies these files with the rest of the volume.

Coverage (the toml's rule): an hour counts as recorded only when one heartbeat interval spans all of it
(``intervals``, ``covered_hours``): an interval starts at ``up`` (or at a beat after a gap) and ends at ``down``, at
the last beat, or where two beats are more than ``BEAT_GAP_S`` apart. A restart or a disconnect inside an hour leaves
that hour uncovered.

Runs: standalone with ``python -m lab.marketdata.liquidations run``, production's own container ``desk-liq`` that a
deploy does not restart (``terraform/prod_vm.cloud-init.yaml``, #3374; the desk's ``liq_record`` job then only reads
the heartbeat, since the container holds the lock below), or inside the desk's trader process, started and watched by the
scheduler job ``liq_record`` (``terminal/scheduler.py``; ``ensure_running``). Either way one daemon thread per venue,
each reconnecting with a backoff from ``BACKOFF_FIRST`` doubling to ``BACKOFF_CAP``. One writer per ``root``: each runner
first takes an exclusive ``flock`` on ``<root>/.recorder.lock`` (``claim``), held for the process's life and dropped
by the kernel when it ends, across containers that share the volume too; a runner that cannot take it records nothing
(``run`` waits for it, ``ensure_running`` serves the status only).
Memory per venue: one socket, a receive buffer capped at ``ws.MAX_MESSAGE``, and counters; nothing accumulates.
CLI: ``run``, ``status``, ``coverage --from YYYY-MM-DD --to YYYY-MM-DD`` (counts and coverage only).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from lab.marketdata import ws
from lab.paths import REPO

COINS = ('BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'ADA', 'LINK', 'LTC', 'BCH', 'DOT', 'AVAX')  # the toml's universe
BYBIT_URL = 'wss://stream.bybit.com/v5/public/linear'
OKX_URL = 'wss://ws.okx.com/ws/v5/public'  # port 443: OKX retires 8443 (its notice 64010, 2026-11-23)
BYBIT_TOPICS = tuple(f'allLiquidation.{c}USDT' for c in COINS)
OKX_INSTRUMENTS = frozenset(f'{c}-USDT-SWAP' for c in COINS)
SUBSCRIBE_ARGS_MAX = 10  # Bybit takes at most 10 topics in one subscribe request
PING_S = 20        # seconds between pings (Bybit asks for one every 20 s)
BEAT_S = 30        # seconds between heartbeat lines while the session is healthy
LIVE_S = 45        # seconds without any frame (data, pong) after which the session is ended and reconnected
BEAT_GAP_S = 75    # coverage: beats further apart than this break the interval
ACK_S = 10         # seconds to wait for every subscription to be acknowledged
RECV_S = 1.0       # seconds one receive waits before the loop checks its clocks
DOWN_GRACE_S = 120  # status: a venue with no healthy beat for this long is down
BACKOFF_FIRST, BACKOFF_CAP = 1.0, 60.0  # seconds between reconnects: doubling, reset by a session that came up
HOUR_MS = 3_600_000
LOCK_NAME = '.recorder.lock'  # the one-writer lock under root (claim)
CLAIM_WAIT_S = 15.0  # run: seconds between tries for a lock another process holds


def default_root() -> Path:
    """``<DESK_DATA_DIR>/liquidations``, or ``data/liquidations`` in a checkout."""
    base = os.environ.get('DESK_DATA_DIR')
    return (Path(base) if base else REPO / 'data') / 'liquidations'


def liquidated_side(S: str) -> str:
    """Bybit's ``S``, the side of the position liquidated: ``Buy`` -> ``long``, ``Sell`` -> ``short``."""
    try:
        return {'Buy': 'long', 'Sell': 'short'}[S]
    except KeyError:
        raise ValueError(f'unknown Bybit liquidation side {S!r}') from None


def forced_flow(S: str) -> str:
    """The order the liquidation forces: a long liquidated (``S = Buy``) is a forced sell, a short a forced buy."""
    return {'long': 'sell', 'short': 'buy'}[liquidated_side(S)]


@dataclass(frozen=True)
class Parsed:
    """One received text message: ``kind`` ``data`` (``line``: what is stored, ``rows``: liquidations in it), ``ack``,
    ``error`` (``detail``), ``pong`` or ``other`` (ignored, as are pushes holding none of ``COINS``)."""
    kind: str
    line: str | None = None
    rows: int = 0
    detail: str = ''


def _compact(obj) -> str:
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=False)


def parse_bybit(text: str) -> Parsed:
    m = json.loads(text)
    if not isinstance(m, dict):
        return Parsed('other')
    if m.get('ret_msg') == 'pong' or m.get('op') == 'pong':
        return Parsed('pong')
    if m.get('op') == 'subscribe':
        return Parsed('ack') if m.get('success') else Parsed('error', detail=str(m.get('ret_msg'))[:160])
    topic, data = m.get('topic'), m.get('data')
    if isinstance(topic, str) and topic in BYBIT_TOPICS and isinstance(data, list):
        return Parsed('data', line=_compact(m), rows=len(data))
    return Parsed('other')


def parse_okx(text: str) -> Parsed:
    if text == 'pong':
        return Parsed('pong')
    m = json.loads(text)
    if not isinstance(m, dict):
        return Parsed('other')
    if m.get('event') == 'subscribe':
        return Parsed('ack')
    if m.get('event') == 'error':
        return Parsed('error', detail=f"{m.get('code')}: {m.get('msg')}"[:160])
    arg, data = m.get('arg') or {}, m.get('data')
    if arg.get('channel') == 'liquidation-orders' and isinstance(data, list):
        kept = [d for d in data if isinstance(d, dict) and d.get('instId') in OKX_INSTRUMENTS]
        if kept:
            return Parsed('data', line=_compact({**m, 'data': kept}),
                          rows=sum(len(d.get('details') or []) for d in kept))
    return Parsed('other')


@dataclass(frozen=True)
class Venue:
    name: str
    url: str
    subscribe: tuple[str, ...]  # the subscribe requests, each acknowledged once
    ping: str
    parse: Callable[[str], Parsed]


VENUES = {
    'bybit': Venue('bybit', BYBIT_URL,
                   tuple(_compact({'op': 'subscribe', 'req_id': f'liq{i}',
                                   'args': list(BYBIT_TOPICS[i:i + SUBSCRIBE_ARGS_MAX])})
                         for i in range(0, len(BYBIT_TOPICS), SUBSCRIBE_ARGS_MAX)),
                   _compact({'op': 'ping'}), parse_bybit),
    'okx': Venue('okx', OKX_URL,
                 (_compact({'op': 'subscribe', 'args': [{'channel': 'liquidation-orders', 'instType': 'SWAP'}]}),),
                 'ping', parse_okx),
}


def day_of(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')


def iso(ms: int | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='seconds')


def compact_days(folder: Path, today: str) -> list[str]:
    """Gzip every ``<day>.ndjson`` in ``folder`` older than ``today`` (to a temporary name, then renamed, then the
    original removed), so a crash at any point leaves one complete copy. Returns the days compressed."""
    done = []
    for p in sorted(folder.glob('*.ndjson')):
        if p.stem >= today:
            continue
        gz = p.with_name(p.name + '.gz')
        if not gz.exists():
            tmp = p.with_name(p.name + '.gz.tmp')
            with p.open('rb') as src, gzip.open(tmp, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, gz)
        p.unlink()
        done.append(p.stem)
    return done


def _lines(path: Path) -> int:
    if not path.exists():
        return 0
    n = 0
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            n += chunk.count(b'\n')
    return n


class RecorderStopped(Exception):
    """The recorder's stop event was set: the session ends without a reconnect."""


class Recorder:
    """One venue's recorder. ``run`` loops sessions until ``stop`` is set; every failure is a ``down`` line with its
    reason and a reconnect after the backoff. ``connect``, ``clock`` (wall seconds) and the backoff are injectable
    for tests."""

    def __init__(self, venue: Venue, root: Path, stop: threading.Event | None = None,
                 connect: Callable = ws.connect, clock: Callable[[], float] = time.time,
                 backoff: tuple[float, float] = (BACKOFF_FIRST, BACKOFF_CAP)):
        self.venue, self.dir = venue, Path(root) / venue.name
        self.stop = stop or threading.Event()
        self.connect, self.clock, self.backoff = connect, clock, backoff
        self.day = None
        self.messages = 0       # lines in today's data file
        self.last_message = None  # receipt ms of the last kept push
        self.sessions = 0       # sessions that came up since start
        self.bad = 0            # messages that were not JSON (dropped, counted)
        self.started = self.now_ms()

    def now_ms(self) -> int:
        return int(self.clock() * 1000)

    def _roll(self, ms: int) -> str:
        day = day_of(ms)
        if day != self.day:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / 'beats').mkdir(exist_ok=True)
            compact_days(self.dir, day)
            compact_days(self.dir / 'beats', day)
            self.day, self.messages = day, _lines(self.dir / f'{day}.ndjson')
        return day

    @staticmethod
    def _append(path: Path, line: str) -> None:
        with path.open('a', encoding='utf-8') as f:
            f.write(line + '\n')

    def store(self, parsed: Parsed) -> None:
        rx = self.now_ms()
        day = self._roll(rx)
        self._append(self.dir / f'{day}.ndjson', f'{{"rx":{rx},"m":{parsed.line}}}')
        self.messages += 1
        self.last_message = rx

    def beat(self, event: str, session: int | None, reason: str | None = None) -> None:
        t = self.now_ms()
        day = self._roll(t)
        rec = {'t': t, 'at': iso(t), 'event': event, 'session': session, 'messages': self.messages,
               'last_message': self.last_message, **({'reason': reason[:300]} if reason else {})}
        self._append(self.dir / 'beats' / f'{day}.ndjson', _compact(rec))

    def handle(self, text: str) -> Parsed | None:
        try:
            parsed = self.venue.parse(text)
        except (ValueError, TypeError, AttributeError):
            self.bad += 1
            return None
        if parsed.kind == 'data':
            self.store(parsed)
        return parsed

    def session(self) -> None:
        """One connection: subscribe, wait for every ack, then receive, ping and beat until it fails (``WsError``)
        or ``stop`` is set (``RecorderStopped``)."""
        conn = session = None
        try:
            conn = self.connect(self.venue.url)
            for request in self.venue.subscribe:
                conn.send_text(request)
            acks, deadline = 0, time.monotonic() + ACK_S
            while acks < len(self.venue.subscribe):
                if self.stop.is_set():
                    raise RecorderStopped()
                if time.monotonic() > deadline:
                    raise ws.WsError(f'WsError: {acks} of {len(self.venue.subscribe)} subscriptions acknowledged '
                                     f'within {ACK_S} s')
                text = conn.recv(RECV_S)
                parsed = self.handle(text) if text is not None else None
                if parsed is not None and parsed.kind == 'error':
                    raise ws.WsError(f'WsError: subscription refused: {parsed.detail}')
                if parsed is not None and parsed.kind == 'ack':
                    acks += 1
            session = self.now_ms()
            self.sessions += 1
            self.beat('up', session)
            last_ping = last_beat = time.monotonic()
            while not self.stop.is_set():
                text = conn.recv(RECV_S)
                if text is not None:
                    parsed = self.handle(text)
                    if parsed is not None and parsed.kind == 'error':
                        raise ws.WsError(f'WsError: the venue sent an error: {parsed.detail}')
                mono = time.monotonic()
                if mono - conn.last_rx > LIVE_S:
                    raise ws.WsError(f'WsError: no frame for {LIVE_S} s')
                if mono - last_ping >= PING_S:
                    conn.send_text(self.venue.ping)
                    last_ping = mono
                if mono - last_beat >= BEAT_S:
                    self.beat('beat', session)
                    last_beat = mono
            self.beat('down', session, 'stopped')
            raise RecorderStopped()
        except ws.WsError as e:
            self.beat('down', session, str(e))
            raise
        finally:
            if conn is not None:
                conn.close()

    def run(self) -> None:
        """Sessions until ``stop``: a failed one is followed by a wait of the backoff (doubling from its first value
        to its cap, back to the first after a session that came up)."""
        wait = self.backoff[0]
        while not self.stop.is_set():
            before = self.sessions
            try:
                self.session()
            except RecorderStopped:
                return
            except Exception as e:  # noqa: BLE001 - a recorder never dies of a session: the failure is its down line
                if not isinstance(e, ws.WsError):
                    try:
                        self.beat('down', None, f'{type(e).__name__}: {e}')
                    except OSError:
                        pass
            wait = self.backoff[0] if self.sessions > before else min(wait * 2, self.backoff[1])
            self.stop.wait(wait)


# ---------------------------------------------------------------- the heartbeat read: coverage and status

def read_beats(folder: Path, days) -> list[dict]:
    """The beat records of ``days`` (``YYYY-MM-DD``, oldest first) in ``folder``, plain or gzipped; unreadable lines
    are skipped."""
    out = []
    for day in days:
        for path, opener in ((folder / f'{day}.ndjson.gz', gzip.open), (folder / f'{day}.ndjson', open)):
            if not path.exists():
                continue
            with opener(path, 'rt', encoding='utf-8') as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and isinstance(rec.get('t'), int):
                        out.append(rec)
    return out


def intervals(beats: list[dict], gap_ms: int = BEAT_GAP_S * 1000) -> list[tuple[int, int]]:
    """``(start_ms, end_ms)`` spans the recorder was connected throughout: from an ``up`` (or the first beat after a
    break) to its session's ``down`` or last beat; a gap over ``gap_ms`` or another session's line breaks a span."""
    out, cur = [], None  # cur: [start, end, session]

    def close():
        nonlocal cur
        if cur and cur[1] > cur[0]:
            out.append((cur[0], cur[1]))
        cur = None

    for rec in sorted(beats, key=lambda r: r['t']):
        event, t, session = rec.get('event'), rec['t'], rec.get('session')
        if event == 'up':
            close()
            cur = [t, t, t if session is None else session]
        elif event in ('beat', 'down') and session is not None:
            if cur and cur[2] == session and t - cur[1] <= gap_ms:
                cur[1] = t
            else:
                close()
                if event == 'beat':
                    cur = [t, t, session]
            if event == 'down':
                close()
        else:
            close()
    close()
    return out


def covered_hours(spans: list[tuple[int, int]], start_ms: int, end_ms: int) -> list[int]:
    """The hour starts ``h`` in ``[start_ms, end_ms)`` (on hour boundaries) that one span covers whole: ``s <= h``
    and ``h + 1 h <= e``."""
    first = -(-start_ms // HOUR_MS) * HOUR_MS
    return [h for h in range(first, end_ms - HOUR_MS + 1, HOUR_MS)
            if any(s <= h and h + HOUR_MS <= e for s, e in spans)]


def _days(start_ms: int, end_ms: int) -> list[str]:
    d, last, out = datetime.fromtimestamp(start_ms / 1000, timezone.utc).date(), \
        datetime.fromtimestamp(end_ms / 1000, timezone.utc).date(), []
    d -= timedelta(days=1)  # a session that came up the day before
    while d <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def coverage(root: Path, venue: str, start_ms: int, end_ms: int) -> dict:
    """Hours of ``[start_ms, end_ms)`` complete by ``end_ms``, how many were recorded, and which were not."""
    beats = read_beats(Path(root) / venue / 'beats', _days(start_ms, end_ms))
    hours = list(range(-(-start_ms // HOUR_MS) * HOUR_MS, end_ms - HOUR_MS + 1, HOUR_MS))
    covered = set(covered_hours(intervals(beats), start_ms, end_ms))
    missing = [iso(h) for h in hours if h not in covered]
    return {'venue': venue, 'from': iso(start_ms), 'to': iso(end_ms), 'hours': len(hours), 'covered': len(covered),
            'share': round(len(covered) / len(hours), 4) if hours else None, 'uncovered': missing[:48],
            'uncovered_count': len(missing)}


def venue_status(root: Path, venue: str, now_ms: int, started_ms: int | None = None) -> dict:
    """One venue's state from its heartbeat files: ``state`` ``connected`` (a healthy line within ``BEAT_GAP_S``),
    ``connecting`` (this process's recorder started under ``DOWN_GRACE_S`` ago and is not up yet) or ``down`` (with
    ``reason``; a beat up to ``DOWN_GRACE_S`` late still reads connected), the
    session's start, today's message count, the last message's receipt time, and the last 24 complete hours'
    coverage. Counts and coverage only."""
    folder = Path(root) / venue / 'beats'
    end = now_ms // HOUR_MS * HOUR_MS
    beats = read_beats(folder, _days(end - 24 * HOUR_MS, now_ms))
    last = max(beats, key=lambda r: r['t']) if beats else None
    downs = [r for r in beats if r.get('event') == 'down' and r.get('reason') and r.get('reason') != 'stopped']
    age_s = None if last is None else round((now_ms - last['t']) / 1000)
    mine = last is not None and (started_ms is None or last['t'] >= started_ms)  # not an earlier process's line
    if mine and last.get('event') in ('up', 'beat') and now_ms - last['t'] <= DOWN_GRACE_S * 1000:
        state = 'connected'  # a beat a little late is not yet a disconnect; ``last_beat_age_s`` shows it
    elif started_ms is not None and now_ms - started_ms < DOWN_GRACE_S * 1000:
        state = 'connecting'
    else:
        state = 'down'
    hours = covered_hours(intervals(beats), end - 24 * HOUR_MS, end)
    today = day_of(now_ms)
    fresh = last is not None and day_of(last['t']) == today
    return {'state': state, 'session_since': iso(last.get('session')) if last and state == 'connected' else None,
            'last_beat_at': iso(last['t']) if last else None, 'last_beat_age_s': age_s,
            'messages_today': last.get('messages', 0) if fresh else 0,
            'last_message_at': iso(last.get('last_message')) if last else None,
            'last_down_at': iso(downs[-1]['t']) if downs else None,
            'last_down_reason': downs[-1]['reason'] if downs else None,
            'reason': None if state == 'connected' else (
                last.get('reason') if mine and last.get('event') == 'down' else
                'no heartbeat yet' if not mine else f'no heartbeat for {age_s} s'),
            'hours_covered_24h': len(hours), 'hours_24h': 24}


def status(root: Path, now_ms: int | None = None, started: dict | None = None) -> dict:
    """Every venue's ``venue_status`` and ``down``, the venues in state ``down``; ``as_of`` is this read's time."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    venues = {name: venue_status(root, name, now_ms, (started or {}).get(name)) for name in VENUES}
    return {'as_of': iso(now_ms), 'root': str(root), 'venues': venues,
            'down': [name for name, v in venues.items() if v['state'] == 'down']}


# ---------------------------------------------------------------- the runners: one writer, in process or standalone

def claim(root: Path):
    """The one-writer lock: an exclusive, non-blocking ``flock`` on ``<root>/.recorder.lock``. Returns the open file
    (keep it open: closing it, or the process ending, releases the lock), or None when another process (or another
    open of the file) holds it."""
    import fcntl  # POSIX only: the desk and its tests run on Linux

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    f = open(root / LOCK_NAME, 'a')  # noqa: SIM115 - held open for the process's life by design
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


_LOCK = threading.Lock()
_RUNNING: dict = {}  # venue -> (Recorder, Thread)
_HELD: dict = {}  # 'file': this process's claim, once taken


def ensure_running(root: Path) -> dict:
    """Start each venue's recorder thread unless it is alive (a thread that ended is started again), once this process
    holds ``claim(root)``. Returns ``{'started': [venues started now], 'since': {venue: recorder start ms}}``; while
    another process holds the lock (the ``desk-liq`` container), ``{'started': [], 'since': None, 'elsewhere': True}``
    and nothing starts, so there is never a second writer."""
    started = []
    with _LOCK:
        if _HELD.get('file') is None:
            _HELD['file'] = claim(root)
            if _HELD['file'] is None:
                return {'started': [], 'since': None, 'elsewhere': True}
        for name, venue in VENUES.items():
            rec, thread = _RUNNING.get(name, (None, None))
            if thread is not None and thread.is_alive():
                continue
            rec = Recorder(venue, root)
            thread = threading.Thread(target=rec.run, name=f'liq-{name}', daemon=True)
            thread.start()
            _RUNNING[name] = (rec, thread)
            started.append(name)
        return {'started': started, 'since': {name: rec.started for name, (rec, _) in _RUNNING.items()}}


def stop_all(timeout: float = 5.0) -> None:
    """Stop the in-process recorders (tests and a clean shutdown)."""
    with _LOCK:
        running = list(_RUNNING.values())
        _RUNNING.clear()
    for rec, _ in running:
        rec.stop.set()
    for _, thread in running:
        thread.join(timeout)
    held = _HELD.pop('file', None)
    if held is not None:
        held.close()


def run_forever(root: Path, stop: threading.Event | None = None, wait_s: float = CLAIM_WAIT_S) -> int:
    """The standalone runner (``run``): wait for ``claim(root)``, then record every venue until ``stop`` is set (each
    recorder writes its ``down`` line ``stopped``); the lock is released on the way out."""
    stop = stop or threading.Event()
    held = claim(root)
    if held is None:
        print(f'another process records {root}: waiting for its lock', flush=True)
    while held is None and not stop.wait(wait_s):
        held = claim(root)
    if held is None:
        return 0
    try:
        threads = [threading.Thread(target=Recorder(v, root, stop).run, name=f'liq-{n}', daemon=True)
                   for n, v in VENUES.items()]
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads) and not stop.wait(1):
            pass
        stop.set()
        for t in threads:
            t.join(RECV_S * 3)
    finally:
        held.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.marketdata.liquidations', description=__doc__.split('\n')[0])
    ap.add_argument('--root', type=Path, default=None, help='default: <DESK_DATA_DIR>/liquidations')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('run', help='record both venues in the foreground until interrupted')
    sub.add_parser('status', help='each venue: state, messages today, last 24 h coverage')
    cov = sub.add_parser('coverage', help='recorded hours between two UTC dates (from inclusive, to exclusive)')
    cov.add_argument('--from', dest='start', required=True)
    cov.add_argument('--to', dest='end', required=True)
    cov.add_argument('--venue', default='bybit', choices=sorted(VENUES))
    args = ap.parse_args(argv)
    root = args.root or default_root()
    if args.cmd == 'run':
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):  # docker stop, Ctrl-C: a clean ``down stopped`` line
            signal.signal(sig, lambda *_: stop.set())
        return run_forever(root, stop)
    if args.cmd == 'status':
        print(json.dumps(status(root), indent=1))
        return 0
    ms = lambda d: int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
    end = min(ms(args.end), int(time.time() * 1000))
    print(json.dumps(coverage(root, args.venue, ms(args.start), end), indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
