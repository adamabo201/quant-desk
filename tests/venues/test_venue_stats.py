"""#2261: per-venue read outcomes for /api/system ``venues`` (lab/venues/stats.py): the 1 h and 24 h windows, the
latency percentiles, timeout classification and the never-raising recorder. No network."""
import json
import unittest
from unittest import mock

from lab.venues import stats as vs

NOW = 1_800_000_000.0


class VenueStats(unittest.TestCase):
    def setUp(self):
        vs.SAMPLES.clear()
        vs.BASIS.clear()
        self.addCleanup(vs.SAMPLES.clear)
        self.addCleanup(vs.BASIS.clear)

    def test_counts_split_into_the_last_hour_and_the_last_day(self):
        vs.note('okx', 0.2, at=NOW - 2 * 3600, basis='job')  # outside the hour, inside the day
        vs.note('okx', 0.1, at=NOW - 60, basis='job')
        vs.note('okx', 9.0, 'TimeoutError', 'TimeoutError: timed out', at=NOW - 30, basis='job')
        vs.note('okx', 0.3, 'HTTPError', 'HTTPError: 502', at=NOW - 20, basis='job')
        vs.note('okx', 0.1, at=NOW - 25 * 3600)  # past the day: dropped as newer samples arrive
        row = vs.snapshot(NOW)['okx']
        self.assertEqual((row['requests_1h'], row['errors_1h'], row['timeouts_1h']), (3, 2, 1))
        self.assertEqual((row['requests_24h'], row['errors_24h'], row['timeouts_24h']), (4, 2, 1))
        self.assertEqual((row['last_error_class'], row['basis']), ('HTTPError', 'request'))
        self.assertEqual(row['last_ok_at'], '2027-01-15T07:59:00+00:00')
        self.assertEqual(row['as_of'], '2027-01-15T08:00:00+00:00')

    def test_percentiles_are_nearest_rank_over_the_hour(self):
        for i, s in enumerate([0.1, 0.2, 0.3, 0.4, 2.0]):
            vs.note('kalshi', s, at=NOW - 100 + i)
        row = vs.snapshot(NOW)['kalshi']
        self.assertEqual((row['p50_ms'], row['p95_ms']), (300, 2000))
        vs.SAMPLES.clear()
        vs.note('kalshi', 0.1, at=NOW - 7200)
        self.assertEqual((vs.snapshot(NOW)['kalshi']['p50_ms'], vs.snapshot(NOW)['kalshi']['p95_ms']), (None, None))

    def test_timeouts_by_class_or_by_text(self):
        for cls, text in (('TimeoutError', ''), ('socket.timeout', ''), ('ReadTimeout', ''), ('RequestTimeout', ''),
                          ('URLError', 'URLError: <urlopen error timed out>'), ('ReadFailed', 'kalshi read timed out')):
            self.assertTrue(vs.is_timeout(cls, text), cls)
        self.assertFalse(vs.is_timeout('HTTPError', 'HTTPError: 502 Bad Gateway'))
        self.assertFalse(vs.is_timeout(None, 'timed out'))

    def test_a_job_failure_text_names_its_class(self):
        self.assertEqual(vs.error_class_of('TimeoutError: The read operation timed out'), 'TimeoutError')
        self.assertEqual(vs.error_class_of('not_configured: no keys'), 'error')
        self.assertEqual(vs.error_class_of('bybit read failed: 10002'), 'error')
        self.assertIsNone(vs.error_class_of(None))

    def test_the_recorder_never_raises(self):
        with mock.patch.object(vs, 'is_timeout', side_effect=RuntimeError('boom')):
            vs.note('alpaca', 0.1, 'TimeoutError')
        vs.note('alpaca', 'not a number')
        self.assertNotIn('alpaca', vs.snapshot(NOW))

    def test_the_web_process_serves_the_trader_snapshot(self):
        self.addCleanup(vs._PUBLISHED.clear)
        vs.note('bybit', 0.5, 'TimeoutError', basis='job')
        payload = vs.export()
        vs.SAMPLES.clear()
        self.assertEqual(vs.view(), {})  # nothing recorded here, nothing published yet
        vs.load(payload)
        self.assertEqual(vs.view()['bybit']['timeouts_1h'], 1)
        self.assertEqual(vs.view()['bybit']['basis'], 'job')

    def test_the_snapshot_and_timeout_answers_are_pinned(self):
        """#2412: the strict-mypy rewrite of ``is_timeout`` and ``_pct`` changes no output: these bytes are what the
        module served before it (whole-ms rounding half to even, a falsy class never a timeout)."""
        vs.note('okx', 0.1234, at=NOW - 60, basis='job')
        vs.note('okx', 0.5, at=NOW - 50, basis='job')
        vs.note('okx', 9.0, 'TimeoutError', 'TimeoutError: timed out', at=NOW - 30, basis='job')
        vs.note('kalshi', 0.0005, at=NOW - 10)
        vs.note('kalshi', 0.0015, 'HTTPError', at=NOW - 5)
        vs.note('alpaca', 0.2, at=NOW - 7200, basis='job')
        common = '"as_of": "2027-01-15T08:00:00+00:00", "basis": '
        self.assertEqual(json.dumps(vs.snapshot(NOW), sort_keys=True), (
            '{"alpaca": {' + common + '"job", "errors_1h": 0, "errors_24h": 0, "last_error_class": null, '
            '"last_ok_at": "2027-01-15T06:00:00+00:00", "p50_ms": null, "p95_ms": null, "requests_1h": 0, '
            '"requests_24h": 1, "timeouts_1h": 0, "timeouts_24h": 0}, '
            '"kalshi": {' + common + '"request", "errors_1h": 1, "errors_24h": 1, "last_error_class": "HTTPError", '
            '"last_ok_at": "2027-01-15T07:59:50+00:00", "p50_ms": 0, "p95_ms": 2, "requests_1h": 2, '
            '"requests_24h": 2, "timeouts_1h": 0, "timeouts_24h": 0}, '
            '"okx": {' + common + '"job", "errors_1h": 1, "errors_24h": 1, "last_error_class": "TimeoutError", '
            '"last_ok_at": "2027-01-15T07:59:10+00:00", "p50_ms": 500, "p95_ms": 9000, "requests_1h": 3, '
            '"requests_24h": 3, "timeouts_1h": 1, "timeouts_24h": 1}}'))
        answers = [vs.is_timeout(c, t) for c, t in ((None, 'timed out'), ('', 'timed out'), ('TimeoutError', ''),
                                                     ('X', 'timeout'), ('X', ''))]
        self.assertEqual(answers, [False, False, True, True, False])
        self.assertTrue(all(type(a) is bool for a in answers))

if __name__ == '__main__':
    unittest.main()
