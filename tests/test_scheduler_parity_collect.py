"""terminal/scheduler.py ``parity_collect``: the scheduled quote collector of kalshi-polymarket-parity-scorecard (QUEUE.md
row 72). It is registered every 10 minutes on its own thread, collects nothing after the pre-registered window end,
stops a venue for the run on its first 429 and backs off across runs, and reads failed when any league failed. No
test calls a venue (tests/netguard.py): every reader is a fake over the study's own fixtures."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py (KNOWN_ERROR_CLASSES)
from lab.research.studies import parity_scorecard as study  # noqa: E402
from tests.research.studies.test_parity_scorecard import kalshi_event, poly_game  # noqa: E402

NOW = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)  # inside the forward window
END = datetime(2027, 2, 14, 23, 59, tzinfo=timezone.utc)  # the window's last minute (toml holdout[1], UTC date)


def too_many(*_):
    raise urllib.error.HTTPError('https://example.invalid/events', 429, 'Too Many Requests', {}, None)


class Fakes:
    """``parity_scorecard.Sources`` that count their calls; ``kalshi`` replaces the Kalshi reader."""

    def __init__(self, kalshi=None, clock=NOW):
        self.calls = {'kalshi': 0, 'poly': 0}

        def events(series):
            self.calls['kalshi'] += 1
            if kalshi:
                return kalshi(series)
            return [kalshi_event()] if series == 'KXNBAGAME' else []

        def games(league):
            self.calls['poly'] += 1
            return [poly_game()] if league == 'nba' else []
        self.src = study.Sources(kalshi_events=events, poly_games=games,
                                 poly_asks=lambda toks: {'tb': 0.50, 'tl': 0.55},
                                 poly_book=lambda tok: {'asks': [{'price': '0.50', 'size': '12'}]},
                                 clock=lambda: clock)


def pairs(desk):
    con = sqlite3.connect(Path(desk) / study.STORE)
    try:
        return con.execute('SELECT event_ticker, phase FROM pairs').fetchall()
    finally:
        con.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.desk = self.tmp.name
        patcher = patch.dict(scheduler.PARITY_BACKOFF, {'until': None, 'wait': 0, 'venue': None})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)


class Registered(unittest.TestCase):
    def test_every_ten_minutes_on_its_own_thread_and_on_the_system_page(self):
        self.assertEqual(scheduler.CADENCE['parity_collect'], 600)
        self.assertIs(scheduler.JOB_FNS['parity_collect'], scheduler.parity_collect_job)
        self.assertIn('running', scheduler.JOBS['parity_collect'])  # a Background job: never runs on the loop's thread
        self.assertIsNotNone(scheduler._PARITY.still_running)  # a pass that finds a run in flight starts none
        self.assertIn('RateLimited', service.KNOWN_ERROR_CLASSES)

    def test_the_window_end_is_the_pre_registered_one(self):
        self.assertEqual(study.spec()['holdout'], ['2026-11-17', '2027-02-14'])

    def test_off_by_switch_and_on_staging(self):
        for env in ({'PARITY_COLLECT': '0'}, {'STAGING': '1'}):
            with patch.dict(os.environ, env), patch.object(scheduler, 'parity_collect', side_effect=AssertionError):
                self.assertEqual(scheduler.parity_collect_job(), {'off': 'PARITY_COLLECT=0 or staging'})


class Window(Base):
    def test_collects_inside_the_window_into_the_store_beside_the_scanners(self):
        fakes = Fakes()  # the job gates on `now`; the snapshot keeps its own clock (NOW)
        out = scheduler.parity_collect(now=END, desk=self.desk, sources=fakes.src)
        self.assertEqual((out['new_pairs'], out['errors']), (1, {}))
        self.assertEqual(pairs(self.desk), [('KXNBAGAME-26NOV18LALBOS', 'forward')])

    def test_nothing_runs_after_the_window_end(self):
        fakes = Fakes()
        for now in (datetime(2027, 2, 15, 0, 0, tzinfo=timezone.utc), datetime(2027, 6, 1, tzinfo=timezone.utc)):
            out = scheduler.parity_collect(now=now, desk=self.desk, sources=fakes.src)
            self.assertEqual(out, {'off': f'the forward window ended 2027-02-14 ({study.EXPERIMENT}); nothing is '
                                          'collected after it'})
        self.assertEqual(fakes.calls, {'kalshi': 0, 'poly': 0})
        self.assertFalse((Path(self.desk) / study.STORE).exists())


class RateLimits(Base):
    def test_a_429_stops_that_venue_for_the_run_and_backs_off_across_runs(self):
        fakes = Fakes(kalshi=too_many)
        with self.assertRaises(scheduler.RateLimited) as caught:
            scheduler.parity_collect(now=NOW, desk=self.desk, sources=fakes.src)
        self.assertEqual(fakes.calls['kalshi'], 1)  # one 429, then no further Kalshi request in this run
        self.assertEqual(len(caught.exception.value['errors']), len(study.em.LEAGUES))
        self.assertIn('kalshi answered 429; 9 of 9 leagues not read, backing off 20 min', str(caught.exception))
        self.assertEqual(scheduler.PARITY_BACKOFF['until'], NOW + timedelta(seconds=1200))
        con = sqlite3.connect(Path(self.desk) / study.STORE)  # each league's failure is on its run row
        self.assertEqual(con.execute('SELECT COUNT(*) FROM runs WHERE error IS NOT NULL').fetchone()[0], 9)
        con.close()

        with self.assertRaises(scheduler.RateLimited) as caught:  # inside the back-off: no request at all
            scheduler.parity_collect(now=NOW + timedelta(minutes=10), desk=self.desk, sources=fakes.src)
        self.assertIn('backing off until 2026-11-18T00:20:00+00:00, no request sent', str(caught.exception))
        self.assertEqual(fakes.calls['kalshi'], 1)

        later = NOW + timedelta(minutes=20)  # limited again: the wait doubles, up to the cap
        with self.assertRaises(scheduler.RateLimited):
            scheduler.parity_collect(now=later, desk=self.desk, sources=fakes.src)
        self.assertEqual(scheduler.PARITY_BACKOFF['wait'], 2400)
        scheduler.PARITY_BACKOFF.update(wait=scheduler.PARITY_BACKOFF_CAP, until=None)
        with self.assertRaises(scheduler.RateLimited):
            scheduler.parity_collect(now=later, desk=self.desk, sources=fakes.src)
        self.assertEqual(scheduler.PARITY_BACKOFF['wait'], scheduler.PARITY_BACKOFF_CAP)

        scheduler.PARITY_BACKOFF['until'] = None  # a run with no 429 resets it
        out = scheduler.parity_collect(now=later, desk=self.desk, sources=Fakes().src)
        self.assertEqual(out['new_pairs'], 1)
        self.assertEqual(scheduler.PARITY_BACKOFF, {'until': None, 'wait': 0, 'venue': None})

    def test_another_failure_reads_failed_and_keeps_the_good_leagues(self):
        def kalshi(series):
            if series == 'KXNHLGAME':
                raise urllib.error.URLError('timed out')
            return [kalshi_event()] if series == 'KXNBAGAME' else []
        with self.assertRaises(scheduler.ReadFailed) as caught:
            scheduler.parity_collect(now=NOW, desk=self.desk, sources=Fakes(kalshi=kalshi).src)
        self.assertNotIsInstance(caught.exception, scheduler.RateLimited)
        self.assertIn('parity collect: 1 of 9 leagues failed: nhl: URLError', str(caught.exception))
        self.assertEqual(scheduler.PARITY_BACKOFF['until'], None)
        self.assertEqual(len(pairs(self.desk)), 1)  # NBA's pair was committed before the job read failed


class Published(Base):
    def test_a_rate_limited_run_reads_failed_on_its_record_without_a_traceback(self):
        logged = []

        def limited():
            raise scheduler.RateLimited('RateLimited: kalshi answered 429; backing off')
        with patch.object(scheduler, 'parity_collect', limited), \
                patch.object(scheduler, 'log_failure', lambda name, error, exc=None: logged.append((name, error, exc))):
            scheduler.run_job('parity_collect', scheduler.parity_collect_job)
            deadline = time.time() + 5
            while scheduler.JOBS['parity_collect']['running'] and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(scheduler.JOBS['parity_collect']['error'], 'RateLimited: kalshi answered 429; backing off')
        self.assertEqual(logged, [('parity_collect', 'RateLimited: kalshi answered 429; backing off', None)])


if __name__ == '__main__':
    unittest.main()
