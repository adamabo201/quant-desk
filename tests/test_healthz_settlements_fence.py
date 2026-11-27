"""#524 item 2 (in part): /healthz serves whether Kalshi settlements are being read and whether the post-restore entry
fence stands, as status flags only.

Before: a settlements pass that kept failing was visible only in ``ledger.summary()['settlements_health']`` on the
authenticated Desk, and the fence only in the logs and ``python3 -m lab fence status``. Now /healthz (public, no auth)
carries ``settlements: {status, age_s}`` (terminal/service.py ``settlements_brief``) and ``restore_fence: {fenced}``
(``restore_fence_brief``). Neither ever shows error text, timestamps, counts, ids, paths or amounts, neither creates or
writes anything, and a read that fails is ``{status: 'unavailable'}`` while /healthz still answers ``ok``.

The two reads are cached for 30 s with a single flight (RISK BLOCK at 2874bd3): concurrent requests on the threaded
server, on a cold or expired cache, make one settlements read and one fence read between them, and a stuck read never
holds another caller past ``HEALTHZ_READ_WAIT``.

No network, no sleep: the ledger and the fence marker are written in a temporary volume; threads meet on barriers."""
import contextlib
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import service  # noqa: E402  terminal/service.py
from lab.trading import live  # noqa: E402
from lab.accounting import ledger

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)
SECRET = 'HTTPError 401 at https://demo-api.kalshi.co/trade-api/v2/portfolio/settlements?cursor=c-91827&k=sk-demo-7731'


class _Volume(unittest.TestCase):
    """A temporary volume: the ledger, the trader's state directory and an empty /healthz read cache."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(ledger, 'DB', self.dir / 'ledger.sqlite'))
        stack.enter_context(patch.object(live, 'STATE_DIR', self.dir))
        stack.enter_context(patch.dict(service._HEALTHZ_READS, {'at': float('-inf'), 'value': None}))

    def ledger(self, ok_at=None, failures=0, failing_since=None):
        """A real ledger (``ledger._db``) with the settlements meta rows a pass leaves."""
        con = ledger._db()
        try:
            if ok_at:
                con.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (ledger.SETTLE_OK, ok_at))
            for i in range(failures):
                ledger._settlements_failed(con, SECRET, (failing_since or NOW) + timedelta(minutes=5 * i))
            con.commit()
        finally:
            con.close()

    def fence(self, raw):
        (self.dir / live.RESTORE_FENCE).write_text(raw)

    def health(self, now=NOW):
        body = service.health(now)
        json.dumps(body)  # always serialisable
        self.assertTrue(body['ok'])  # a failing or unreadable read is reported, never a failed health check
        return body


class Settlements(_Volume):

    def test_normal_a_good_pass_is_ok_with_no_age(self):
        self.ledger(ok_at=(NOW - timedelta(minutes=4)).isoformat(timespec='seconds'))
        self.assertEqual(self.health()['settlements'], {'status': 'ok', 'age_s': None})

    def test_failing_passes_give_status_and_age_only(self):
        since = NOW - timedelta(minutes=20)
        self.ledger(ok_at=(NOW - timedelta(hours=2)).isoformat(timespec='seconds'), failures=3, failing_since=since)
        body = self.health()
        self.assertEqual(body['settlements'], {'status': 'failing', 'age_s': 1200})
        # the Desk keeps the full record: error text, times and the failure count stay behind auth
        full = ledger.summary()['settlements_health']
        self.assertEqual((full['failures'], full['error']), (3, SECRET))
        text = json.dumps(body)
        for leak in (SECRET, 'HTTPError', 'kalshi.co', 'sk-demo', 'c-91827', full['failed_at'], full['failing_since'],
                     full['ok_at'], '"failures"', '"error"', '"ok_at"', '"failed_at"', '"failing_since"'):
            self.assertNotIn(leak, text)

    def test_a_ledger_with_no_pass_yet_is_never(self):
        self.ledger()
        self.assertEqual(self.health()['settlements'], {'status': 'never', 'age_s': None})

    def test_a_missing_ledger_is_missing_and_is_not_created(self):
        self.assertEqual(self.health()['settlements'], {'status': 'missing', 'age_s': None})
        self.assertFalse(ledger.DB.exists())
        self.assertEqual(list(self.dir.iterdir()), [])  # nothing written to the volume

    def test_a_failed_read_is_unavailable_without_error_text(self):
        self.ledger(failures=1)
        with patch.object(ledger, 'settlements_health', side_effect=sqlite3.DatabaseError(SECRET)):
            body = self.health()
        self.assertEqual(body['settlements'], {'status': 'unavailable'})
        self.assertNotIn('kalshi.co', json.dumps(body))
        self.assertNotIn('DatabaseError', json.dumps(body))

    def test_an_unreadable_ledger_is_unavailable(self):
        ledger.DB.write_bytes(b'not a database ' * 64)
        self.assertEqual(self.health()['settlements'], {'status': 'unavailable'})
        self.assertEqual(ledger.DB.read_bytes(), b'not a database ' * 64)  # read-only: never repaired or migrated

    def test_a_locked_ledger_is_unavailable_quickly(self):
        self.ledger(ok_at=NOW.isoformat(timespec='seconds'))
        holder = sqlite3.connect(ledger.DB)
        self.addCleanup(holder.close)
        holder.execute('BEGIN EXCLUSIVE')  # a ledger pass committing: readers wait
        t = time.monotonic()
        body = self.health()
        self.assertLess(time.monotonic() - t, service.HEALTHZ_DB_TIMEOUT + 1.5)
        self.assertEqual(body['settlements'], {'status': 'unavailable'})
        holder.rollback()

    def test_the_read_is_read_only(self):
        self.ledger(failures=2)
        before = ledger.DB.read_bytes()
        self.assertEqual(self.health()['settlements']['status'], 'failing')
        self.assertEqual(ledger.DB.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ['ledger.sqlite'])  # no journal or side file left


class RestoreFence(_Volume):
    MARKER = {'schema': 'restore-fence/v1', 'status': 'restored', 'fenced_at': '2026-10-06T10:00:00+00:00',
              'restored_at': '2026-10-06T10:01:00+00:00', 'backup_was_fenced': False,
              'backup': {'key': 'daily/2026-10-05T0630Z.tar.gz', 'created_at': '2026-10-05T06:30:00+00:00',
                         'commit': 'c9f3d307aa11', 'archive_sha256': 'ab' * 32}}

    def test_no_marker_is_not_fenced(self):
        self.assertEqual(self.health()['restore_fence'], {'fenced': False})

    def test_a_standing_fence_is_a_flag_and_nothing_of_the_marker(self):
        self.fence(json.dumps(self.MARKER))
        self.assertIsNotNone(live.restore_fence())  # the trader's own reader agrees
        body = self.health()
        self.assertEqual(body['restore_fence'], {'fenced': True})
        text = json.dumps(body)
        for leak in ('daily/2026', 'c9f3d307aa11', 'ab' * 32, str(self.dir), 'restore-fence.json', 'restored'):
            self.assertNotIn(leak, text)

    def test_an_unreadable_marker_counts_as_fenced(self):
        self.fence('{not json')
        self.assertEqual(self.health()['restore_fence'], {'fenced': True})

    def test_a_failed_read_is_unavailable(self):
        with patch.object(live, 'restore_fence', side_effect=OSError(f'{self.dir}/restore-fence.json')):
            body = self.health()
        self.assertEqual(body['restore_fence'], {'status': 'unavailable'})
        self.assertNotIn(str(self.dir), json.dumps(body))


class Shape(_Volume):

    def test_only_status_and_age_are_served(self):
        self.ledger(failures=4, failing_since=NOW - timedelta(minutes=30))
        self.fence(json.dumps(RestoreFence.MARKER))
        body = self.health()
        self.assertEqual(set(body['settlements']), {'status', 'age_s'})
        self.assertEqual(set(body['restore_fence']), {'fenced'})
        numbers = re.findall(r'-?\d+(?:\.\d+)?', json.dumps({k: body[k] for k in ('settlements', 'restore_fence')}))
        self.assertEqual(numbers, [str(body['settlements']['age_s'])])  # no count, time or amount beside the age

    def test_the_reads_are_reused_for_the_ttl_so_a_public_route_does_not_hit_the_volume_per_request(self):
        self.ledger(ok_at=NOW.isoformat(timespec='seconds'))
        with patch.object(ledger, 'settlements_health', wraps=ledger.settlements_health) as read, \
                patch.object(live, 'restore_fence', wraps=live.restore_fence) as fence:
            for _ in range(5):
                self.health()
            self.assertEqual((read.call_count, fence.call_count), (1, 1))
            service._HEALTHZ_READS['at'] -= service.HEALTHZ_READ_TTL  # the TTL passes
            self.fence(json.dumps(RestoreFence.MARKER))
            self.assertEqual(self.health()['restore_fence'], {'fenced': True})
            self.assertEqual((read.call_count, fence.call_count), (2, 2))

    def test_a_caller_cannot_change_the_cached_reads(self):
        self.ledger(ok_at=NOW.isoformat(timespec='seconds'))
        for _ in range(2):  # the read that fills the cache, then one served from it
            body = self.health()
            body['settlements']['status'] = 'tampered'
            body['restore_fence']['fenced'] = True
        body = self.health()
        self.assertEqual((body['settlements']['status'], body['restore_fence']['fenced']), ('ok', False))


OK = {'status': 'ok', 'age_s': None}
UNAVAILABLE_BOTH = {'settlements': {'status': 'unavailable'}, 'restore_fence': {'status': 'unavailable'}}


def _flags(body):
    return {k: body[k] for k in ('settlements', 'restore_fence')}


class SingleFlight(_Volume):
    """Production serves /healthz from a ThreadingHTTPServer: concurrent cold or expired requests share one read."""
    N = 8
    GATHER = 0.5  # seconds a settlements read waits for every other caller to be reading as well

    def setUp(self):
        super().setUp()
        lock = patch.object(service, '_HEALTHZ_LOCK', threading.Lock(), create=True)  # a fresh lock per test
        lock.start()
        self.addCleanup(lock.stop)
        self.ledger(ok_at=NOW.isoformat(timespec='seconds'))
        self.health()  # imports and the rest of /healthz warmed outside the measured runs, then the cache emptied
        service._HEALTHZ_READS.update(at=float('-inf'), value=None)

    def concurrently(self):
        """N callers released together by a barrier. Every settlements read meets the others on a second barrier, so
        callers that each read the volume all read at once, while a lone reader goes on after ``GATHER``. Returns the
        (settlements, fence) read counts and each caller's flags."""
        reads, fences, out = [], [], [None] * self.N
        start, meet = threading.Barrier(self.N), threading.Barrier(self.N)
        real_read, real_fence = ledger.settlements_health, live.restore_fence

        def read(con, now):
            reads.append(threading.get_ident())
            with contextlib.suppress(threading.BrokenBarrierError):
                meet.wait(self.GATHER)
            return real_read(con, now)

        def fence():
            fences.append(threading.get_ident())
            return real_fence()

        def caller(i):
            start.wait(10)
            out[i] = _flags(service.health(NOW))

        with patch.object(ledger, 'settlements_health', read), patch.object(live, 'restore_fence', fence), \
                patch.object(service, 'HEALTHZ_READ_WAIT', 30.0, create=True):  # waiters outlast GATHER
            threads = [threading.Thread(target=caller, args=(i,), daemon=True) for i in range(self.N)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(15)
        self.assertFalse(any(t.is_alive() for t in threads))
        return (len(reads), len(fences)), out

    def test_concurrent_callers_on_a_cold_cache_make_one_read_of_each(self):
        counts, out = self.concurrently()
        self.assertEqual(counts, (1, 1))
        self.assertEqual(out, [{'settlements': OK, 'restore_fence': {'fenced': False}}] * self.N)
        self.assertEqual(self.concurrently()[0], (0, 0))  # warm control: a fresh cache reads nothing

    def test_concurrent_callers_on_an_expired_cache_make_one_read_of_each_and_all_serve_it(self):
        self.health()  # fills the cache: not fenced
        service._HEALTHZ_READS['at'] -= service.HEALTHZ_READ_TTL  # the TTL passes
        self.fence(json.dumps(RestoreFence.MARKER))  # and the fence goes up meanwhile
        counts, out = self.concurrently()
        self.assertEqual(counts, (1, 1))
        self.assertEqual(out, [{'settlements': OK, 'restore_fence': {'fenced': True}}] * self.N)  # none served the old
        self.assertEqual(self.concurrently()[0], (0, 0))

    def stuck(self, callers):
        """One caller's settlements read hangs (until released, at most 3 s); ``callers`` others call /healthz meanwhile.
        Returns the longest wait among them, their flags and how many settlements reads began."""
        entered, release, began = threading.Event(), threading.Event(), []
        real = ledger.settlements_health

        def hang(con, now):
            began.append(threading.get_ident())
            entered.set()
            release.wait(3)
            return real(con, now)

        out, waits = [None] * callers, [None] * callers

        def caller(i):
            t = time.monotonic()
            out[i] = _flags(service.health(NOW))
            waits[i] = time.monotonic() - t

        with patch.object(ledger, 'settlements_health', hang):
            first = threading.Thread(target=service.health, args=(NOW,), daemon=True)
            first.start()
            self.assertTrue(entered.wait(5))
            others = [threading.Thread(target=caller, args=(i,), daemon=True) for i in range(callers)]
            try:
                for t in others:
                    t.start()
                for t in others:
                    t.join(10)
            finally:
                release.set()
                first.join(10)
        self.assertFalse(first.is_alive() or any(t.is_alive() for t in others))
        return max(waits), out, len(began)

    def test_a_stuck_read_does_not_hold_callers_on_a_cold_cache_past_the_wait(self):
        waited, out, began = self.stuck(4)
        self.assertLess(waited, service.HEALTHZ_DB_TIMEOUT + 1.0)  # the ledger's lock wait plus a small margin
        self.assertEqual(out, [UNAVAILABLE_BOTH] * 4)  # nothing read yet: unavailable, never an error
        self.assertEqual(began, 1)

    def test_a_stuck_refresh_never_serves_an_expired_read_as_current(self):
        # RISK at 6f9bea4: an expired ok/false read has no stale mark in this shape, so a waiter that times out serves
        # unavailable, whether the cache expired just now or an hour ago (3600 s against the 30 s TTL)
        for age in (service.HEALTHZ_READ_TTL, 3600):
            with self.subTest(age=age):
                service._HEALTHZ_READS.update(value=None, at=float('-inf'))
                self.health()  # fills the cache: ok, not fenced
                service._HEALTHZ_READS['at'] -= age
                waited, out, began = self.stuck(4)
                self.assertLess(waited, service.HEALTHZ_DB_TIMEOUT + 1.0)
                self.assertEqual(out, [UNAVAILABLE_BOTH] * 4)
                self.assertEqual(began, 1)

    def test_the_wait_is_the_ledger_lock_wait_plus_a_small_margin(self):
        self.assertLessEqual(service.HEALTHZ_READ_WAIT, service.HEALTHZ_DB_TIMEOUT + 0.5)
        self.assertGreater(service.HEALTHZ_READ_WAIT, service.HEALTHZ_DB_TIMEOUT)  # a read at the lock wait is reused


if __name__ == '__main__':
    unittest.main()
