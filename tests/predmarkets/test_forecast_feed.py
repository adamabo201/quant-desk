"""#44: the forecast routine's commits reach the running bot at runtime, without a deploy (lab/predmarkets/forecast_feed.py).

No network: the refresh tests inject a fake fetcher, and the GitHub fetcher's own tests talk to a server on
127.0.0.1 (tests/netguard.py allows loopback only)."""
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import forecast_feed, forecast_review
from lab.analyst import documents as analyst
from lab.scanners import engine as scanners
from lab.core import activity

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 9, 28, 18, 30, tzinfo=timezone.utc)  # Monday 14:30 ET: outside every hold window


def iso(t):
    return t.isoformat(timespec='seconds').replace('+00:00', 'Z')


def row(i=1, p=0.4, status='active', **extra):
    return {'id': f'f{i}', 'market': f'KXTEST-26OCT-T{i}', 'question': 'q', 'probability': p, 'low': round(p - 0.1, 2),
            'high': round(p + 0.1, 2), 'thesis': 't', 'sources': [{'url': 'https://example.org/a'}], 'author': 'routine',
            'updated_at': '2026-09-28T12:00:00Z', 'review_by': '2026-10-05', 'status': status, **extra}


def pair(at, rows=None):
    """forecasts.json and last_review.json as the routine commits them (bytes)."""
    report = {'at': iso(at) if isinstance(at, datetime) else at, 'trigger': 'scheduled', 'summary': 's',
              'changes': [], 'notes': []}
    return json.dumps(rows if rows is not None else [row()]).encode(), json.dumps(report).encode()


class FakeMain:
    """main on GitHub, as ``refresh`` sees it through ``fetch(etag, known)``."""

    def __init__(self, commit='a' * 40, files=None, error=None):
        self.commit, self.files, self.error, self.calls = commit, files, error, []

    def push(self, commit, files):
        self.commit, self.files = commit, files

    @property
    def etag(self):
        return f'"{self.commit[:8]}"'

    def __call__(self, etag, known):
        self.calls.append((etag, known))
        if self.error:
            raise self.error
        if etag == self.etag:
            return None  # 304: main has not moved
        if known == self.commit:
            return {'commit': self.commit, 'etag': self.etag}
        forecasts, report = self.files
        return {'commit': self.commit, 'etag': self.etag, 'forecasts': forecasts, 'last_review': report}


class FeedCase(unittest.TestCase):
    """A private feed state dir, a baked copy reviewed five hours before NOW, and the activity log in a temp dir."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.baked = self.dir / 'baked' / 'forecasts.json'
        self.bake(NOW - timedelta(hours=5), [row(p=0.4)])
        self.log = self.dir / 'activity.jsonl'
        # The feed's own clock is pinned too: callers that pass no time (load_forecasts, forecast_view) read at NOW.
        for target, name, value in ((forecast_feed, 'STATE', self.dir / 'feed'), (scanners, 'FORECASTS', self.baked),
                                    (activity, 'LOG', self.log), (forecast_feed, '_now', lambda: NOW)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def bake(self, at, rows):
        self.baked.parent.mkdir(parents=True, exist_ok=True)
        forecasts, report = pair(at, rows)
        self.baked.write_bytes(forecasts)
        (self.baked.parent / 'last_review.json').write_bytes(report)

    def probabilities(self, now=NOW):
        return [f['probability'] for f in forecast_feed.rows(now)]

    def logged(self):
        return self.log.read_text() if self.log.exists() else ''


class Refresh(FeedCase):
    def test_a_valid_update_is_picked_up_at_the_next_refresh_and_recorded(self):
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        self.assertEqual(self.probabilities(), [0.4])  # before: the image's copy
        self.assertEqual(forecast_feed.refresh(NOW, fetch=main), {'applied': 'b' * 40, 'changed': True})
        self.assertEqual(self.probabilities(), [0.6])
        with patch.object(analyst, 'kalshi_forecasts', return_value=[]):
            self.assertEqual([f['probability'] for f in scanners.load_forecasts()], [0.6])  # what the scanner trades
        self.assertEqual(forecast_feed.last_review(NOW)['at'], iso(NOW - timedelta(minutes=10)))
        self.assertIn('Forecasts updated without a restart: 1 active from bbbbbbb', self.logged())
        prov = forecast_feed.provenance(NOW)
        self.assertEqual((prov['source'], prov['commit'], prov['fetched_at'], prov['review_at'], prov['stale']),
                         ('runtime', 'b' * 40, iso(NOW), iso(NOW - timedelta(minutes=10)), False))
        self.assertEqual(prov['blob'], forecast_feed.blob_id(main.files[0]))
        self.assertEqual((prov['curated_signals'], prov['feed']['checked_commit'], prov['feed']['last_error']),
                         ('on', 'b' * 40, None))
        # The next cycle asks conditionally and fetches nothing when main has not moved.
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main), {'unchanged': True})
        self.assertEqual(main.calls[-1], (main.etag, 'b' * 40))
        # A later routine commit replaces it at the cycle after that.
        main.push('c' * 40, pair(NOW + timedelta(hours=6), [row(p=0.3)]))
        forecast_feed.refresh(NOW + timedelta(hours=6, minutes=5), fetch=main)
        self.assertEqual(self.probabilities(NOW + timedelta(hours=6, minutes=5)), [0.3])

    def test_git_blob_id_matches_git_hash_object(self):
        self.assertEqual(forecast_feed.blob_id(b'hello\n'), 'ce013625030ba8dba906f756967f9e9ca394464a')

    def test_an_invalid_update_never_replaces_the_last_good_copy(self):
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=main)
        broken = row(p=0.7)
        broken['low'] = 0.8  # band does not contain the probability
        main.push('d' * 40, pair(NOW, [broken]))
        result = forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main)
        self.assertEqual(result['rejected'], 'd' * 40)
        self.assertTrue(any('low <= probability' in p for p in result['problems']))
        self.assertEqual(self.probabilities(), [0.6])
        prov = forecast_feed.provenance(NOW + timedelta(minutes=5))
        self.assertEqual((prov['source'], prov['commit'], prov['feed']['rejected']['commit']), ('runtime', 'b' * 40, 'd' * 40))
        self.assertIn('Forecast update ddddddd refused, still serving the runtime copy', self.logged())
        # The refused commit is not fetched again every cycle, and not logged again.
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=10), fetch=main), {'unchanged': True})
        self.assertEqual(self.logged().count('refused'), 1)

    def test_malformed_json_wrong_types_and_bad_reports_are_refused(self):
        forecasts, report = pair(NOW)
        cases = {'not json': (b'[{"id": ', report),
                 'not a list': (b'{"id": "x"}', report),
                 'string probability': (json.dumps([row(p=0.4) | {'probability': '0.4'}]).encode(), report),
                 'not utf-8': ('[{"id": "é"}]'.encode('utf-16'), report),
                 'report without at': (forecasts, json.dumps({'trigger': 'x'}).encode()),
                 'naive at': pair('2026-09-28T18:00:00')}
        for i, (name, files) in enumerate(cases.items()):
            with self.subTest(name):
                result = forecast_feed.refresh(NOW, fetch=FakeMain(str(i) * 40, files))
                self.assertIn('rejected', result, result)
                self.assertEqual(self.probabilities(), [0.4])  # still the baked copy

    def test_rows_the_scanners_cannot_use_are_refused(self):
        # #44 review: a market given as a list or a dict passed the check, then load_forecasts, scan_forecasts and
        # scanners.resolve raised TypeError (unhashable) at every full cycle. id and market must be strings (market a
        # Kalshi ticker), and probability, low and high numbers that are not booleans.
        cases = {'market list': ({'market': ['KXA-1', 'KXB-2']}, 'Kalshi ticker'),
                 'market dict': ({'market': {'ticker': 'KXA-1'}}, 'Kalshi ticker'),
                 'market number': ({'market': 7}, 'Kalshi ticker'),
                 'market empty': ({'market': ''}, 'Kalshi ticker'),
                 'market with a path': ({'market': 'KXA-1/../../portfolio'}, 'Kalshi ticker'),
                 'market lower case': ({'market': 'kxtest-26oct-t1'}, 'Kalshi ticker'),
                 'id number': ({'id': 7}, 'id must be a non-empty string'),
                 'id blank': ({'id': ' '}, 'id must be a non-empty string'),
                 'id list': ({'id': ['f1']}, 'id must be a non-empty string'),
                 'probability bool': ({'probability': True}, 'must be numbers'),
                 'low bool': ({'low': False}, 'must be numbers'),
                 'high string': ({'high': '0.5'}, 'must be numbers'),
                 'probability null': ({'probability': None}, 'must be numbers'),
                 # #44 review: a curated id 'analyst-*' is classed as the analyst's by ai_author and skipped the 7 h
                 # pause; a non-string version broke the forecast_marks INSERT and non-list keywords forecast_view.
                 'analyst id': ({'id': 'analyst-sneaky'}, "belong to the desk analyst"),
                 'version list': ({'version': ['v1']}, 'version, when given'),
                 'version dict': ({'version': {'v': 1}}, 'version, when given'),
                 'version huge int': ({'version': 10 ** 30}, 'version, when given'),
                 'version null': ({'version': None}, 'version, when given'),
                 'version 65 chars': ({'version': 'v' * 65}, 'version, when given'),
                 'keywords null': ({'keywords': None}, 'keywords, when given'),
                 'keywords int': ({'keywords': 3}, 'keywords, when given'),
                 'keywords bool': ({'keywords': True}, 'keywords, when given'),
                 'keywords float': ({'keywords': 1.5}, 'keywords, when given'),
                 'keywords numbers': ({'keywords': [1, 2]}, 'keywords, when given'),
                 'keywords string': ({'keywords': 'CPI'}, 'keywords, when given'),
                 'keywords 21': ({'keywords': [f'k{i}' for i in range(21)]}, 'keywords, when given'),
                 'keyword 65 chars': ({'keywords': ['k' * 65]}, 'keywords, when given')}
        for i, (name, (change, word)) in enumerate(cases.items(), 1):
            with self.subTest(name):
                result = forecast_feed.refresh(NOW, fetch=FakeMain(f'{i:02x}' * 20, pair(NOW, [row(p=0.6) | change])))
                self.assertIn('rejected', result, result)
                self.assertTrue(any(word in p for p in result['problems']), result['problems'])
                self.assertEqual(self.probabilities(), [0.4])  # still the baked copy
        with patch.object(analyst, 'kalshi_forecasts', return_value=[]):
            self.assertEqual([f['market'] for f in scanners.load_forecasts()], ['KXTEST-26OCT-T1'])
        self.assertEqual(forecast_review.MARKET.pattern, analyst.TICKER.pattern.strip('^$'))  # the analyst's rule
        # The bounds themselves pass, and such a copy serves the terminal's view.
        edge = row(p=0.6, version='v' * 64, keywords=['k' * 64] + [f'k{i}' for i in range(19)])
        self.assertIn('applied', forecast_feed.refresh(NOW, fetch=FakeMain('ab' * 20, pair(NOW, [edge]))))
        with patch.object(scanners, 'DB', self.dir / 's.sqlite'):
            self.assertEqual([f['version'] for f in scanners.forecast_view()], ['v' * 64])

    def test_oversized_and_overfull_files_are_refused(self):
        with patch.object(forecast_review, 'MAX_FORECAST_BYTES', 2_000):
            result = forecast_feed.refresh(NOW, fetch=FakeMain('1' * 40, pair(NOW, [row(i) for i in range(1, 20)])))
        self.assertIn('over the 2,000-byte bound', result['problems'][0])
        result = forecast_feed.refresh(NOW, fetch=FakeMain('2' * 40, pair(NOW, [row(i) for i in range(1, 42)])))
        self.assertIn('41 active forecasts, over the 40 bound', ' '.join(result['problems']))
        with patch.object(forecast_review, 'MAX_ROWS', 3):
            result = forecast_feed.refresh(NOW, fetch=FakeMain('3' * 40, pair(NOW, [row(i, status='settled') for i in range(1, 5)])))
        self.assertIn('4 rows, over the 3 bound', ' '.join(result['problems']))
        self.assertEqual(self.probabilities(), [0.4])

    def test_a_timeout_or_http_error_keeps_the_last_good_copy_and_is_recorded(self):
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=main)
        main.push('c' * 40, pair(NOW + timedelta(minutes=1), [row(p=0.8)]))
        main.error = TimeoutError('timed out')
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main), {'error': 'TimeoutError: timed out'})
        self.assertEqual(self.probabilities(), [0.6])
        feed = forecast_feed.provenance(NOW + timedelta(minutes=5))['feed']
        self.assertEqual((feed['last_error'], feed['last_error_at']), ('TimeoutError: timed out', iso(NOW + timedelta(minutes=5))))
        main.error = None  # the next cycle retries: the failed poll stored no ETag
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=10), fetch=main)['applied'], 'c' * 40)
        self.assertIsNone(forecast_feed.provenance(NOW + timedelta(minutes=10))['feed']['last_error'])

    def test_an_older_copy_never_replaces_a_newer_one(self):
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=main)
        main.push('c' * 40, pair(NOW - timedelta(hours=6), [row(p=0.2)]))  # e.g. a plain revert: the older `at` too
        result = forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main)
        self.assertIn('older than the serving copy', result['problems'][0])
        self.assertEqual(self.probabilities(), [0.6])
        # A rollback is a new commit with the earlier forecasts and a fresh review: it applies.
        main.push('e' * 40, pair(NOW + timedelta(minutes=8), [row(p=0.2)]))
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=10), fetch=main)['applied'], 'e' * 40)
        self.assertEqual(self.probabilities(), [0.2])

    def test_a_rollback_needs_an_at_later_than_the_serving_copys(self):
        # #44 review: the 18:10 update carried at 19:05 (rounded ahead, within the hour). The playbook's rollback, at
        # 18:25 with at 18:25, was refused for good as older, and the bad forecasts kept serving. The rule is now
        # stated in the refusal and the playbook: a rollback needs an at later than the serving copy's.
        t = NOW.replace(minute=10)
        main = FakeMain('b' * 40, pair(t.replace(hour=19, minute=5), [row(p=0.8)]))
        self.assertEqual(forecast_feed.refresh(t, fetch=main)['applied'], 'b' * 40)
        main.push('c' * 40, pair(t.replace(minute=25), [row(p=0.4)]))
        result = forecast_feed.refresh(t.replace(minute=25), fetch=main)
        self.assertEqual(result, {'rejected': 'c' * 40, 'retry': False, 'problems': [
            'last_review.json: at 2026-09-28T18:25:00Z is older than the serving copy (serving at 2026-09-28T19:05:00Z; '
            'a rollback needs at > 2026-09-28T19:05:00Z)']})
        self.assertEqual(self.probabilities(t.replace(minute=25)), [0.8])
        # The playbook's rollback: the later of now and the serving at plus a minute. It applies.
        main.push('d' * 40, pair(t.replace(hour=19, minute=6), [row(p=0.4)]))
        self.assertEqual(forecast_feed.refresh(t.replace(minute=30), fetch=main), {'applied': 'd' * 40, 'changed': True})
        self.assertEqual(self.probabilities(t.replace(minute=30)), [0.4])
        playbook = ' '.join((REPO / 'lab' / 'forecasts' / 'PLAYBOOK.md').read_text().split())
        self.assertIn('"older than the serving copy (serving at X; a rollback needs at > X)"', playbook)
        self.assertIn("later than the serving copy's `at`", playbook)

    def test_a_review_dated_in_the_future_is_refused(self):
        result = forecast_feed.refresh(NOW, fetch=FakeMain('b' * 40, pair(NOW + timedelta(hours=2), [row(p=0.6)])))
        self.assertIn('in the future', result['problems'][0])
        self.assertEqual(self.probabilities(), [0.4])
        # The routine's usual rounding (at a few minutes after the commit) is fine.
        self.assertIn('applied', forecast_feed.refresh(NOW, fetch=FakeMain('c' * 40, pair(NOW + timedelta(minutes=9)))))

    def test_a_review_refused_only_for_its_future_at_applies_once_the_clock_catches_up(self):
        # #44 review: b948c6d was committed at 18:08 with at 19:30. Refused at 18:10, it was pinned by commit id, the
        # next polls answered 304, and the update was lost until main moved. Time-only refusals are read again now.
        main = FakeMain('b' * 40, pair(NOW + timedelta(minutes=80), [row(p=0.6)]))
        first = forecast_feed.refresh(NOW, fetch=main)
        self.assertEqual((first['rejected'], first['retry']), ('b' * 40, True))
        self.assertIn('in the future', first['problems'][0])
        again = forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main)  # 75 min ahead: still refused
        self.assertEqual((again['rejected'], again['retry']), ('b' * 40, True))
        self.assertEqual(main.calls[-1], (None, None))  # read again, not a conditional poll
        self.assertEqual(self.logged().count('refused'), 1)  # recorded every time, logged once
        self.assertEqual(forecast_feed.provenance(NOW + timedelta(minutes=5))['feed']['rejected']['retry'], True)
        self.assertEqual(self.probabilities(NOW + timedelta(minutes=5)), [0.4])
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=30), fetch=main),
                         {'applied': 'b' * 40, 'changed': True})  # 50 min ahead: within the skew
        self.assertEqual(self.probabilities(NOW + timedelta(minutes=30)), [0.6])
        self.assertIsNone(forecast_feed.provenance(NOW + timedelta(minutes=30))['feed']['rejected'])
        # A refusal the clock cannot cure stays pinned (test_an_invalid_update_never_replaces_the_last_good_copy).
        main.push('c' * 40, pair(NOW - timedelta(hours=1), [row(p=0.2)]))  # older than the serving copy
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=35), fetch=main)['retry'], False)
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=40), fetch=main), {'unchanged': True})

    def test_deeply_nested_json_is_refused_and_recorded_not_raised(self):
        # #44 review: a last_review.json nested 49,000 deep (98 KB, under the 100 KB bound) raised RecursionError out
        # of check_texts, so refresh raised, nothing was recorded, and the commit was read again every cycle.
        forecasts, report = pair(NOW)
        deep = b'[' * 49_000 + b']' * 49_000
        self.assertTrue(any('RecursionError' in p for p in forecast_review.check_texts(forecasts, deep)))
        self.assertTrue(any('RecursionError' in p for p in forecast_review.check_texts(deep, report)))
        main = FakeMain('b' * 40, (forecasts, deep))
        result = forecast_feed.refresh(NOW, fetch=main)
        self.assertEqual((result['rejected'], result['retry']), ('b' * 40, False))
        self.assertTrue(any('RecursionError' in p for p in result['problems']), result['problems'])
        self.assertEqual(forecast_feed.provenance(NOW)['feed']['rejected']['commit'], 'b' * 40)
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=main), {'unchanged': True})
        self.assertEqual(self.probabilities(), [0.4])
        # A check that raises anything at all is a refusal, never an exception out of refresh.
        with patch.object(forecast_review, 'check_texts', side_effect=MemoryError('boom')):
            self.assertEqual(forecast_feed.check(forecasts, report, NOW), (['check failed: MemoryError: boom'], None))

    def test_nothing_is_fetched_inside_a_trading_window_or_without_a_token(self):
        crypto = datetime(2026, 9, 29, 0, 9, tzinfo=timezone.utc)  # the 00:00 routine commit lands about now
        main = FakeMain('b' * 40, pair(crypto - timedelta(minutes=5), [row(p=0.6)]))
        self.assertEqual(forecast_feed.refresh(crypto, fetch=main), {'held': 'crypto window (23:50-00:25 UTC)'})
        self.assertEqual(main.calls, [])
        self.assertIn('applied', forecast_feed.refresh(crypto.replace(minute=26), fetch=main))
        with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: ''}), \
                patch.object(forecast_feed, 'fetch_github', side_effect=AssertionError('no token, no request')):
            self.assertEqual(forecast_feed.refresh(NOW), {'off': 'FORECAST_FEED_TOKEN is not set'})
            self.assertEqual(forecast_feed.provenance(NOW)['feed']['status'], 'off: FORECAST_FEED_TOKEN is not set')
        with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: 'tok'}), \
                patch.object(forecast_feed, 'fetch_github', return_value=None) as gh:
            self.assertEqual(forecast_feed.refresh(NOW), {'unchanged': True})
        self.assertEqual(gh.call_args.args[0], 'tok')

    def test_the_hold_windows(self):
        # The feed's own table. It copied ops/release.sh in_window() minute for minute until that guard was removed
        # (user decision 2026-10-07: releases run at any time); the hold itself is unchanged.
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)  # noqa: E731
        held = {utc(2026, 9, 27, 23, 50): True, utc(2026, 9, 28, 0, 25): True, utc(2026, 9, 28, 0, 26): False,
                utc(2026, 9, 27, 23, 49): False,
                utc(2026, 9, 28, 13, 40): True, utc(2026, 9, 28, 14, 20): True, utc(2026, 9, 28, 14, 21): False,  # open
                utc(2026, 9, 28, 16, 15): True, utc(2026, 9, 28, 17, 5): True,                                      # early close
                utc(2026, 9, 28, 19, 15): True, utc(2026, 9, 28, 20, 5): True, utc(2026, 9, 28, 20, 6): False,     # close
                utc(2026, 9, 26, 13, 45): False}                                                                    # Saturday
        for at, expected in held.items():
            with self.subTest(at=at.isoformat()):
                self.assertEqual(forecast_feed.hold(at) is not None, expected)


class Provenance(FeedCase):
    def test_rows_and_the_review_pass_their_model_and_prompt_version_through_or_serve_null(self):
        """ADR 0014 rule 3 (#889): a forecast row's and last_review.json's ``model`` and ``prompt_version`` are served
        as the routine wrote them; a copy without them serves null (never a guess); a malformed value is null too and
        never a reason to refuse the copy (``check`` is additive about them)."""
        rows = [row(1, model='claude-opus-5-5', prompt_version='abc1234'), row(2), row(3, model=7, prompt_version='nothex')]
        forecasts, report = pair(NOW - timedelta(hours=1), rows)
        report = json.dumps({**json.loads(report), 'model': 'claude-opus-5-5', 'prompt_version': '0123456789ab'}).encode()
        self.assertEqual(forecast_feed.check(forecasts, report, NOW)[0], [])
        self.baked.write_bytes(forecasts)
        (self.baked.parent / 'last_review.json').write_bytes(report)
        served = [(f['id'], f['model'], f['prompt_version']) for f in forecast_feed.rows()]
        self.assertEqual(served, [('f1', 'claude-opus-5-5', 'abc1234'), ('f2', None, None), ('f3', None, None)])
        review = forecast_feed.last_review()
        self.assertEqual((review['model'], review['prompt_version'], review['trigger']), ('claude-opus-5-5', '0123456789ab', 'scheduled'))
        self.bake(NOW - timedelta(hours=1), [row()])  # the routine's files as committed today: no provenance fields
        self.assertEqual([(f['model'], f['prompt_version']) for f in forecast_feed.rows()], [(None, None)])
        self.assertEqual({k: forecast_feed.last_review()[k] for k in ('model', 'prompt_version')}, {'model': None, 'prompt_version': None})


class Fallback(FeedCase):
    def test_the_baked_copy_serves_until_a_runtime_copy_exists(self):
        prov = forecast_feed.provenance(NOW)
        self.assertEqual((prov['source'], prov['review_at'], prov['stale'], prov['invalid']),
                         ('baked', iso(NOW - timedelta(hours=5)), False, []))

    def test_a_damaged_runtime_copy_falls_back_to_the_baked_one(self):
        forecast_feed.refresh(NOW, fetch=FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)])))
        copy = forecast_feed.STATE / 'copy.json'
        doc = json.loads(copy.read_text())
        for damage in ('garbage{', json.dumps({**doc, 'forecasts': doc['forecasts'].replace('0.6', '0.65')})):
            with self.subTest(damage=damage[:20]):
                copy.write_text(damage)
                prov = forecast_feed.provenance(NOW)
                self.assertEqual(prov['source'], 'baked')
                self.assertEqual(prov['invalid'][0]['source'], 'runtime')
                self.assertEqual(self.probabilities(), [0.4])

    def test_a_newer_baked_copy_wins_over_an_older_runtime_copy(self):
        forecast_feed.refresh(NOW - timedelta(hours=3), fetch=FakeMain('b' * 40, pair(NOW - timedelta(hours=3), [row(p=0.6)])))
        self.assertEqual(self.probabilities(), [0.6])
        self.bake(NOW - timedelta(hours=1), [row(p=0.5)])  # a release since, while the feed was failing
        self.assertEqual((forecast_feed.serving(NOW)['source'], self.probabilities()), ('baked', [0.5]))

    def test_the_build_refuses_a_review_dated_in_the_future(self):
        # #44 review: 4630553 was committed at 00:08 with at 12:00. Baked by a release at 03:44, it was refused until
        # 11:00 and then outranked the newer copy fetched at 06:09. The build (--check) now judges `at` against its own
        # clock, as the feed judges a fetched copy against its fetch, so such a pair cannot be baked.
        build = datetime(2026, 9, 28, 3, 44, tzinfo=timezone.utc)
        self.bake(build.replace(hour=12, minute=0), [row(p=0.7)])
        problems = forecast_review.check_files(self.baked, now=build)
        self.assertEqual(len(problems), 1)
        self.assertIn('at 2026-09-28T12:00:00Z is in the future', problems[0])
        self.assertEqual(forecast_review.check_files(self.baked, now=datetime(2026, 9, 28, 11, 0, tzinfo=timezone.utc)), [])
        self.bake(build + timedelta(minutes=9), [row(p=0.7)])  # the routine's rounding still builds
        self.assertEqual(forecast_review.check_files(self.baked, now=build), [])
        self.bake(datetime.now(timezone.utc) + timedelta(hours=2), [row(p=0.7)])  # --check reads the real clock
        self.assertIn('in the future', ' '.join(forecast_review.check_files(self.baked)))
        # The runtime applies the same skew to the baked copy it reads.
        self.bake(NOW + timedelta(hours=2), [row(p=0.7)])
        self.assertEqual((forecast_feed.serving(NOW)['source'], forecast_feed.serving(NOW)['invalid'][0]['source']),
                         ('none', 'baked'))

    def test_no_valid_copy_means_no_curated_forecasts(self):
        self.baked.write_text('[{"id": ')  # corrupt image copy, no runtime copy
        with patch.object(analyst, 'kalshi_forecasts', return_value=[]):
            self.assertEqual(scanners.load_forecasts(), [])
        prov = forecast_feed.provenance(NOW)
        self.assertEqual((prov['source'], prov['curated_signals']), ('none', 'paused: no valid forecast copy'))
        self.assertFalse(forecast_feed.curated_signals_ok(NOW))
        (self.baked.parent / 'last_review.json').unlink()
        self.assertEqual(forecast_feed.rows(NOW), [])

    def test_staleness_is_flagged(self):
        # The baked review is Monday 13:30 UTC; the next scheduled run is 18:45, so the copy is stale from 20:15.
        self.assertTrue(forecast_feed.curated_signals_ok(NOW))
        later = NOW + timedelta(hours=2, minutes=1)  # Monday 20:31
        prov = forecast_feed.provenance(later)
        self.assertEqual((prov['stale'], prov['age_hours'], prov['stale_at'], prov['stale_after_hours'], prov['curated_signals']),
                         (True, 7.0, '2026-09-28T20:15:00Z', 6.8, 'paused: the Mon 18:45 UTC run has not posted'))
        self.assertFalse(forecast_feed.curated_signals_ok(later))
        self.assertEqual(forecast_feed.provenance(NOW)['curated_signals'], 'on')

    def test_the_stale_rule_follows_the_routines_weekday_schedule(self):
        utc = timezone.utc
        run = forecast_feed.next_run
        # Weekdays at 06:45, 12:45 and 18:45 UTC (docs/routines/forecaster.md); the night has no run.
        self.assertEqual(run(datetime(2026, 9, 28, 18, 50, tzinfo=utc)), datetime(2026, 9, 29, 6, 45, tzinfo=utc))
        self.assertEqual(run(datetime(2026, 9, 29, 6, 45, tzinfo=utc)), datetime(2026, 9, 29, 12, 45, tzinfo=utc))
        # A Friday evening review's next run is Monday's: the weekend never pauses the curated signals.
        self.assertEqual(run(datetime(2026, 10, 2, 18, 50, tzinfo=utc)), datetime(2026, 10, 5, 6, 45, tzinfo=utc))
        self.assertFalse(forecast_feed.is_stale({'review_at': datetime(2026, 10, 2, 18, 50, tzinfo=utc)},
                                                datetime(2026, 10, 4, 23, 0, tzinfo=utc)))
        # On US standard time the slots are an hour later; 2027's daylight time starts Mar 14, so Mar 8 is still EST.
        self.assertEqual(run(datetime(2026, 11, 2, 0, 0, tzinfo=utc)), datetime(2026, 11, 2, 7, 45, tzinfo=utc))
        self.assertEqual(run(datetime(2027, 3, 8, 0, 0, tzinfo=utc)), datetime(2027, 3, 8, 7, 45, tzinfo=utc))
        self.assertEqual(run(datetime(2027, 3, 15, 0, 0, tzinfo=utc)), datetime(2027, 3, 15, 6, 45, tzinfo=utc))
        # Stale GRACE (90 minutes) after the missed run, not before.
        review = datetime(2026, 9, 29, 6, 50, tzinfo=utc)
        self.assertEqual(forecast_feed.stale_deadline(review), datetime(2026, 9, 29, 14, 15, tzinfo=utc))
        self.assertFalse(forecast_feed.is_stale({'review_at': review}, datetime(2026, 9, 29, 14, 15, tzinfo=utc)))
        self.assertTrue(forecast_feed.is_stale({'review_at': review}, datetime(2026, 9, 29, 14, 16, tzinfo=utc)))
        self.assertTrue(forecast_feed.is_stale({'review_at': None}, review))


class Observability(FeedCase):
    def test_public_provenance_omits_diagnostics_and_allowlists_nested_state(self):
        token, raw = 'ghp_observability_fixture_only', 'PRIVATE_RESPONSE_BODY'
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=main)
        state = forecast_feed._state()
        state.update(last_error=f'{raw} {token}', last_http_status=403, auth_failed=True,
                     checked_commit='c' * 40, checked_at=iso(NOW),
                     applied={'commit': 'b' * 40, 'at': iso(NOW), 'token': token},
                     rejected={'commit': 'c' * 40, 'at': iso(NOW), 'retry': False,
                               'problems': [raw, token], token: raw}, token=token)
        forecast_feed._write('feed.json', state)
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: token}):
            view = forecast_feed.provenance(NOW, public=True)
        text = json.dumps(view)
        self.assertNotIn(token, text)
        self.assertNotIn(raw, text)
        self.assertNotIn('problems', text)
        self.assertEqual(set(view), {'as_of', 'source', 'commit', 'blob', 'fetched_at', 'review_at', 'age_hours',
                                     'stale', 'stale_at', 'stale_after_hours', 'curated_signals', 'paused', 'validation', 'invalid', 'feed'})
        self.assertEqual(set(view['feed']), {'status', 'held', 'checked_at', 'checked_commit', 'applied', 'last_error',
                                            'last_error_at', 'last_http_status', 'auth_failed', 'rejected'})
        self.assertEqual(view['commit'], 'b' * 40)  # serving copy != the last attempt
        self.assertEqual(view['feed']['checked_commit'], 'c' * 40)
        self.assertEqual(view['feed']['applied'], {'commit': 'b' * 40, 'at': iso(NOW)})
        self.assertEqual(view['feed']['rejected'], {'commit': 'c' * 40, 'at': iso(NOW), 'retry': False})
        self.assertEqual(view['feed']['last_error'], 'authentication_failed')
        # Metadata is not trusted merely because its key is allowlisted.
        state.update(checked_at=raw, checked_commit=token, last_http_status=token,
                     applied={'commit': token, 'at': raw}, rejected={'commit': token, 'at': raw, 'retry': raw})
        forecast_feed._write('feed.json', state)
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: token}):
            view = forecast_feed.provenance(NOW, public=True)
        self.assertNotIn(token, json.dumps(view))
        self.assertNotIn(raw, json.dumps(view))
        self.assertIsNone(view['feed']['checked_at'])
        self.assertIsNone(view['feed']['checked_commit'])

    def test_public_states_preserve_off_held_fallback_paused_invalid_and_error(self):
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: ''}):
            view = forecast_feed.provenance(NOW, public=True)
        self.assertEqual((view['source'], view['validation'], view['paused']), ('baked', 'valid', False))
        self.assertEqual(view['feed']['status'], 'off: FORECAST_FEED_TOKEN is not set')
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: 'invalid token'}):
            self.assertEqual(forecast_feed.provenance(NOW, public=True)['feed']['status'],
                             'off: FORECAST_FEED_TOKEN is malformed')
        held = NOW.replace(hour=23, minute=55)
        self.assertIsNotNone(forecast_feed.provenance(held, public=True)['feed']['held'])
        self.assertTrue(forecast_feed.provenance(NOW + timedelta(hours=3), public=True)['paused'])
        forecast_feed.refresh(NOW, fetch=FakeMain(error=TimeoutError('PRIVATE_RESPONSE_BODY')))
        view = forecast_feed.provenance(NOW, public=True)
        self.assertEqual(view['feed']['last_error'], 'fetch_failed')
        self.assertEqual(view['source'], 'baked')
        self.baked.write_text('invalid')
        view = forecast_feed.provenance(NOW, public=True)
        self.assertEqual((view['source'], view['validation'], view['paused']), ('none', 'invalid', True))
        self.assertEqual(view['invalid'], [{'source': 'baked'}])

    def test_provenance_keeps_one_serving_copy_when_a_refresh_lands_during_the_read(self):
        first_at, next_at = NOW - timedelta(minutes=10), NOW - timedelta(minutes=5)
        first = FakeMain('b' * 40, pair(first_at, [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=first)
        forecasts, report = pair(next_at, [row(p=0.7)])

        def publish_after_serving_was_read():
            forecast_feed._write('copy.json', {'forecasts': forecasts.decode(), 'last_review': report.decode(),
                                             'commit': 'c' * 40, 'blob': forecast_feed.blob_id(forecasts), 'fetched_at': iso(NOW)})
            return {'checked_commit': 'c' * 40, 'applied': {'commit': 'c' * 40, 'at': iso(NOW)}}

        with patch.object(forecast_feed, '_state', side_effect=publish_after_serving_was_read):
            view = forecast_feed.provenance(NOW, public=True)
        self.assertEqual((view['commit'], view['review_at'], view['blob']),
                         ('b' * 40, iso(first_at), forecast_feed.blob_id(first.files[0])))
        self.assertEqual(view['feed']['applied']['commit'], 'c' * 40)
        self.assertEqual(forecast_feed.provenance(NOW, public=True)['commit'], 'c' * 40)

    def auth_fetch(self, code):
        # Exercise the real HTTP exception conversion; neither the reason nor the URL may reach a new alert.
        def fetch(etag, known):
            error = urllib.error.HTTPError('https://example.org/private', code, 'PRIVATE_RESPONSE_BODY', {}, None)
            with patch.object(forecast_feed._OPENER, 'open', side_effect=error):
                return forecast_feed.fetch_github('ghp_observability_fixture_only')
        return fetch

    def errors(self):
        return [e for e in activity.recent(100) if e['kind'] == 'error']

    def test_auth_errors_are_throttled_across_codes_timeouts_and_recovery(self):
        main = FakeMain('b' * 40, pair(NOW - timedelta(minutes=10), [row(p=0.6)]))
        forecast_feed.refresh(NOW, fetch=main)
        for minute, code in ((0, 401), (5, 401), (10, 403)):
            forecast_feed.refresh(NOW + timedelta(minutes=minute), fetch=self.auth_fetch(code))
        self.assertEqual(len(self.errors()), 1)
        self.assertEqual(self.errors()[0]['message'], 'Forecast feed failed: authentication rejected by GitHub')
        self.assertEqual(self.errors()[0]['data'], {'forecast_feed': {'status': 'authentication_failed', 'http_status': 401}})
        forecast_feed.refresh(NOW + timedelta(minutes=15), fetch=FakeMain(error=TimeoutError('private timeout')))
        forecast_feed.refresh(NOW + timedelta(minutes=20), fetch=self.auth_fetch(403))
        self.assertEqual(len(self.errors()), 1)
        # Reloaded feed.json carries suppression across calls/restarts, and neither off nor held counts as recovery.
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: ''}):
            forecast_feed.refresh(NOW + timedelta(minutes=25))
        forecast_feed.refresh(NOW.replace(hour=19, minute=30), fetch=main)  # US close window
        self.assertTrue(forecast_feed._state()['auth_failed'])
        forecast_feed.refresh(NOW.replace(hour=20, minute=10), fetch=self.auth_fetch(403))
        self.assertEqual(len(self.errors()), 2)  # bounded reminder keeps the existing hourly alert informed
        forecast_feed.refresh(NOW.replace(hour=20, minute=15), fetch=main)  # 304 is auth recovery
        self.assertFalse(forecast_feed._state()['auth_failed'])
        forecast_feed.refresh(NOW.replace(hour=20, minute=20), fetch=self.auth_fetch(401))
        self.assertEqual(len(self.errors()), 3)
        self.assertEqual(self.probabilities(), [0.6])
        self.assertNotIn('PRIVATE_RESPONSE_BODY', self.logged())
        self.assertNotIn('ghp_observability_fixture_only', self.logged())

    def test_auth_recovery_does_not_mean_invalid_content_applied_and_logging_cannot_break_refresh(self):
        with patch.object(activity, 'log', side_effect=RuntimeError('private logger failure')):
            result = forecast_feed.refresh(NOW, fetch=self.auth_fetch(403))
        self.assertIn('error', result)
        self.assertEqual(self.probabilities(), [0.4])
        forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=self.auth_fetch(403))
        self.assertEqual(len(self.errors()), 1)  # a failed log did not suppress the retry
        invalid = FakeMain('c' * 40, pair(NOW, [row() | {'probability': 'bad'}]))
        with patch.object(activity, 'log', side_effect=OSError('offline')):
            self.assertIn('rejected', forecast_feed.refresh(NOW + timedelta(minutes=10), fetch=invalid))
        view = forecast_feed.provenance(NOW, public=True)
        self.assertFalse(view['feed']['auth_failed'])
        self.assertIsNone(view['feed']['last_error'])
        self.assertEqual((view['source'], view['feed']['rejected']['commit']), ('baked', 'c' * 40))

    def test_non_auth_failures_do_not_create_auth_alerts(self):
        for code in (404, 429, 500):
            forecast_feed.refresh(NOW, fetch=self.auth_fetch(code))
        forecast_feed.refresh(NOW, fetch=FakeMain(error=RuntimeError('HTTP 401 in arbitrary text')))
        self.assertEqual(self.errors(), [])

    def test_auth_reminder_uses_persisted_non_sliding_hour_boundary(self):
        start = NOW.replace(hour=21, minute=0)  # an uninterrupted hour outside all trading windows
        forecast_feed.refresh(start, fetch=self.auth_fetch(401))
        for elapsed in (5, 30, 59):
            forecast_feed.refresh(start + timedelta(minutes=elapsed), fetch=self.auth_fetch(403))
        self.assertEqual(forecast_feed._state()['auth_alert_at'], iso(start))
        self.assertEqual(len(self.errors()), 1)
        forecast_feed.refresh(start + timedelta(hours=1), fetch=self.auth_fetch(403))
        self.assertEqual(len(self.errors()), 2)
        self.assertEqual(forecast_feed._state()['auth_alert_at'], iso(start + timedelta(hours=1)))

    def test_partial_fetch_does_not_clear_auth_failure(self):
        forecast_feed.refresh(NOW, fetch=self.auth_fetch(401))
        error = forecast_feed.FeedError('PRIVATE_RESPONSE_BODY', http_status=403)
        forecasts, _ = pair(NOW)
        with patch.dict(os.environ, {forecast_feed.TOKEN_ENV: 'ghp_fixture_only'}), \
                patch.object(forecast_feed, '_get', side_effect=[(b'b' * 40, None), (forecasts, None), error]):
            forecast_feed.refresh(NOW + timedelta(minutes=5))
        self.assertTrue(forecast_feed._state()['auth_failed'])
        self.assertEqual(len(self.errors()), 1)
        self.assertNotIn('recovered', self.logged())
        self.assertNotIn('PRIVATE_RESPONSE_BODY', self.logged())


class Deadline(FeedCase):
    """#44 review: TIMEOUT bounds each socket operation, not a DNS lookup nor a server that drips bytes, and the poll
    runs on the scheduler thread the trader shares. A whole poll now gets DEADLINE seconds."""

    def hang(self):
        """An Event the test releases, and a cleanup that releases it and joins the abandoned poll."""
        gate = threading.Event()

        def release():
            gate.set()
            if forecast_feed._poll is not None:
                forecast_feed._poll.join(5)
        self.addCleanup(release)
        return gate

    def test_a_hung_poll_is_abandoned_at_the_deadline_and_its_late_answer_dropped(self):
        gate, calls = self.hang(), []
        late = pair(NOW - timedelta(minutes=10), [row(p=0.8)])

        def slow(etag, known):
            calls.append((etag, known))
            gate.wait(10)
            return {'commit': 'b' * 40, 'etag': '"b"', 'forecasts': late[0], 'last_review': late[1]}

        with patch.object(forecast_feed, 'DEADLINE', 0.2):
            started = time.monotonic()
            result = forecast_feed.refresh(NOW, fetch=slow)
            self.assertLess(time.monotonic() - started, 2)
            self.assertRegex(result['error'], r'^TimeoutError: no answer within the 0.2 s poll deadline')
            self.assertEqual(forecast_feed.provenance(NOW)['feed']['last_error'], result['error'])
            # The next cycle starts no second poll while the first still hangs.
            result = forecast_feed.refresh(NOW + timedelta(minutes=5), fetch=slow)
            self.assertIn('still running', result['error'])
            self.assertEqual(len(calls), 1)
            gate.set()
            forecast_feed._poll.join(5)
            self.assertEqual(self.probabilities(), [0.4])  # its answer came too late and was dropped
            main = FakeMain('b' * 40, late)
            self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=10), fetch=main)['applied'], 'b' * 40)
        self.assertEqual(self.probabilities(), [0.8])

    def test_a_hanging_dns_lookup_is_cut_at_the_deadline(self):
        gate, looked_up = self.hang(), []

        def resolver(host, *args, **kwargs):  # a lookup that hangs: no socket timeout covers it
            looked_up.append(host)
            gate.wait(10)
            raise socket.gaierror('released by the test')

        with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: 'tok'}), \
                patch.object(socket, 'getaddrinfo', resolver), patch.object(forecast_feed, 'DEADLINE', 0.3):
            started = time.monotonic()
            result = forecast_feed.refresh(NOW)
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2)
        self.assertIn('poll deadline', result['error'])
        self.assertTrue(looked_up)  # the real fetcher got as far as the lookup
        self.assertEqual(self.probabilities(), [0.4])


class StaleSignals(FeedCase):
    """A stale curated copy is marked and scored but opens no new ai_forecast signal; analyst forecasts are not
    affected (they expire on their own)."""

    def setUp(self):
        super().setUp()
        p = patch.object(scanners, 'DB', self.dir / 's.sqlite')
        p.start()
        self.addCleanup(p.stop)
        self.con = scanners._db()
        self.addCleanup(self.con.close)
        from lab.predmarkets import paper_book
        paper_book.schema(self.con)

    def scan(self, now, forecasts):
        # The market asks 0.20 for a forecast whose band starts at 0.30: a YES signal when trading is allowed.
        market = {'yes_bid_dollars': '0.18', 'yes_ask_dollars': '0.20', 'last_price_dollars': '0.19', 'status': 'active',
                  'close_time': '2099-01-01T00:00:00Z', 'ticker': 'KXTEST-26OCT-T1'}
        with patch.object(scanners, '_now', return_value=now), \
                patch.object(scanners, 'load_forecasts', return_value=forecasts), \
                patch.object(scanners, '_get', return_value={'market': market}), \
                patch.object(scanners, 'external_probability', return_value=None):
            return scanners.scan_forecasts(self.con)

    def signals(self):
        return [r['meta'] for r in self.con.execute("SELECT meta FROM signals WHERE scanner='ai_forecast'")]

    def test_a_refused_row_does_not_stop_settlement(self):
        # #44 review: with a list market applied, scanners.resolve raised before settling anything; refused now.
        main = FakeMain('e' * 40, pair(NOW, [row(p=0.6) | {'market': ['KXA-1', 'KXB-2']}]))
        self.assertIn('rejected', forecast_feed.refresh(NOW, fetch=main))
        with patch.object(analyst, 'kalshi_forecasts', return_value=[]), \
                patch.object(scanners, '_now', return_value=NOW), \
                patch.object(scanners, '_market_result', return_value=None):
            self.assertEqual(scanners.resolve(self.con), 0)
            forecasts = scanners.load_forecasts()
        self.assertEqual(self.scan(NOW, forecasts), {'forecasts': 1, 'signals': 1})  # the baked copy still trades

    def test_a_curated_row_cannot_pose_as_the_analyst_to_skip_the_pause(self):
        # #44 review: a copy reviewed 8 h ago with rows f1 and 'analyst-sneaky' withheld f1 but opened a signal for
        # 'analyst-sneaky' (ai_author classed it as the analyst's). Such a copy is refused, baked or fetched.
        self.bake(NOW - timedelta(hours=8), [row(1), row(2, id='analyst-sneaky')])
        serving = forecast_feed.serving(NOW)
        self.assertEqual((serving['source'], serving['invalid'][0]['source']), ('none', 'baked'))
        self.assertIn('analyst-sneaky: ids starting with', ' '.join(serving['invalid'][0]['problems']))
        with patch.object(analyst, 'kalshi_forecasts', return_value=[]):
            forecasts = scanners.load_forecasts()
        self.assertEqual(self.scan(NOW, forecasts), {'forecasts': 0, 'signals': 0})
        self.assertEqual(self.signals(), [])
        result = forecast_feed.refresh(NOW, fetch=FakeMain('b' * 40, pair(NOW, [row(1, id='analyst-KXTEST-26OCT-T1')])))
        self.assertIn('belong to the desk analyst', ' '.join(result['problems']))

    def test_fresh_copy_signals_and_stale_copy_withholds(self):
        curated = row(p=0.4)
        stale = NOW + timedelta(hours=3)
        self.assertEqual(self.scan(stale, [curated]), {'forecasts': 1, 'signals': 0, 'withheld_stale': 1})
        self.assertEqual(self.signals(), [])
        marks = self.con.execute("SELECT COUNT(*) FROM forecast_marks WHERE forecast_id='f1'").fetchone()[0]
        self.assertEqual(marks, 1)  # still marked, so it is still scored at settlement
        self.assertEqual(self.scan(stale, [{**curated, 'id': 'analyst-KXTEST-26OCT-T1'}]),
                         {'forecasts': 1, 'signals': 1})
        self.assertEqual(self.scan(NOW, [curated]), {'forecasts': 1, 'signals': 1})  # fresh again: the signal opens
        self.assertEqual(len(self.signals()), 2)


class TokenSafety(FeedCase):
    """#44 review (blocking): a FORECAST_FEED_TOKEN with a line break reached http.client, whose ValueError ("Invalid
    header value b'Bearer <token>'") refresh stored as last_error in feed.json and returned, and run_all logged in its
    scan event (tests/scanners/test_scanners.py covers that path). A malformed token is now refused before any request and
    reported without any part of it, and every error text is scrubbed of the token before it is kept anywhere."""

    HALVES = ('ghp_FIRSTHALF0123456789', 'ghp_SECONDHALF')
    VALID = 'ghp_VALIDTOKEN0123456789abcdef'
    MALFORMED = {'embedded LF': '\n'.join(HALVES), 'embedded CR': '\r'.join(HALVES), 'embedded CRLF': '\r\n'.join(HALVES),
                 'embedded space': ' '.join(HALVES), 'embedded tab': '\t'.join(HALVES),
                 'non-ASCII, latin-1': '\u00e9'.join(HALVES),  # http.client would have sent this one
                 'non-latin-1': '\u20ac'.join(HALVES), 'quote': '"'.join(HALVES), 'Bearer prefix': 'Bearer ' + HALVES[0]}

    def setUp(self):
        super().setUp()
        self.auth = []
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.auth.append(self.headers.get('Authorization'))
                sha = 'f' * 40
                forecasts, report = pair(NOW - timedelta(minutes=10), [row(p=0.6)])
                body = {f'/repos/{forecast_feed.REPO}/commits/{forecast_feed.BRANCH}': sha.encode(),
                        f'/repos/{forecast_feed.REPO}/contents/lab/forecasts/forecasts.json?ref={sha}': forecasts,
                        f'/repos/{forecast_feed.REPO}/contents/lab/forecasts/last_review.json?ref={sha}': report}.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.send_header('Content-Length', str(len(body or b'')))
                self.end_headers()
                self.wfile.write(body or b'')

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        p = patch.object(forecast_feed, 'API', f'http://127.0.0.1:{server.server_port}')
        p.start()
        self.addCleanup(p.stop)

    def kept(self, *returned):
        """Everything the feed returned, stored, serves to the terminal and logged, as one text."""
        state = forecast_feed.STATE / 'feed.json'
        return '\n'.join([json.dumps(r, ensure_ascii=False) for r in returned]
                         + [json.dumps(forecast_feed.provenance(NOW), ensure_ascii=False),
                            state.read_text() if state.exists() else '', self.logged()])

    def assertNotKept(self, parts, text):
        for part in parts:
            self.assertNotIn(part, text)

    def test_a_malformed_token_is_refused_before_any_request_and_never_echoed(self):
        for name, token in self.MALFORMED.items():
            with self.subTest(name), patch.dict('os.environ', {forecast_feed.TOKEN_ENV: token}):
                result = forecast_feed.refresh(NOW)  # the real fetcher, against the loopback stand-in
                self.assertEqual(result, {'off': 'FORECAST_FEED_TOKEN is malformed'})
                self.assertEqual(forecast_feed.provenance(NOW)['feed']['status'], 'off: FORECAST_FEED_TOKEN is malformed')
                self.assertNotKept(self.HALVES, self.kept(result))
        self.assertEqual(self.auth, [])  # not one request
        self.assertEqual(self.probabilities(), [0.4])

    def test_a_valid_token_is_stripped_of_surrounding_whitespace_and_used(self):
        for token in (f'{self.VALID}\n', f'  {self.VALID}\r\n', f'\t{self.VALID} ', self.VALID):
            with self.subTest(token=token), patch.dict('os.environ', {forecast_feed.TOKEN_ENV: token}):
                shutil.rmtree(forecast_feed.STATE, ignore_errors=True)  # no stored copy: every refresh reads main
                result = forecast_feed.refresh(NOW)
                self.assertEqual(result, {'applied': 'f' * 40, 'changed': True})
                self.assertEqual(forecast_feed.provenance(NOW)['feed']['status'], 'on')
                self.assertNotKept([self.VALID], self.kept(result))
        self.assertEqual(set(self.auth), {f'Bearer {self.VALID}'})
        self.assertEqual(len(self.auth), 12)  # three requests per refresh
        self.assertEqual(self.probabilities(), [0.6])

    def test_every_error_is_scrubbed_of_the_token_before_it_is_kept(self):
        # Defence in depth: whatever raises with the token in its text (as http.client did), and wherever it would be
        # cut to 200 characters, no part of the token is recorded, returned, served or logged.
        token = f'{self.VALID}\n'  # a paste artefact: the raw value and the stripped one
        echoes = {'header check': lambda t: ValueError(f"Invalid header value {('Bearer ' + t).encode('latin-1')!r}"),
                  'raw value': lambda t: RuntimeError(f'token {token!r}'),
                  'cut at 200': lambda t: RuntimeError('x' * 176 + t)}  # unscrubbed, the cut kept 'ghp_VALIDT'
        errors = {}
        for name, echo in echoes.items():
            def fetch_github(t, *args, echo=echo, **kwargs):
                raise echo(t)
            with self.subTest(name), patch.dict('os.environ', {forecast_feed.TOKEN_ENV: token}), \
                    patch.object(forecast_feed, 'fetch_github', fetch_github):
                result = forecast_feed.refresh(NOW)
                errors[name] = result['error']
                self.assertNotKept([self.VALID, self.VALID[:8]], self.kept(result))
                self.assertEqual(forecast_feed.provenance(NOW)['feed']['last_error'], result['error'])
        self.assertEqual(errors['header check'], "ValueError: Invalid header value b'Bearer [token redacted]'")
        self.assertEqual(errors['raw value'], "RuntimeError: token '[token redacted]'")
        self.assertEqual(len(errors['cut at 200']), 200)
        # A refusal that quotes the token (a row whose id is the token) is scrubbed on the way to the log too.
        with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: token}):
            bad = row(p=0.6, id=self.VALID, updated_at='not a time')
            result = forecast_feed.refresh(NOW, fetch=FakeMain('b' * 40, pair(NOW, [bad])))
            self.assertIn('[token redacted]: bad updated_at', result['problems'])
            self.assertIn('refused', self.logged())
            self.assertNotKept([self.VALID], self.kept(result))
            # Malformed values are scrubbed by their parts, as http.client printed them.
            with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: self.MALFORMED['embedded LF']}):
                text = f"ValueError: Invalid header value {('Bearer ' + self.MALFORMED['embedded LF']).encode()!r}"
                self.assertEqual(forecast_feed.scrub(text), "ValueError: Invalid header value b'Bearer [token redacted]'")
            with patch.dict('os.environ', {forecast_feed.TOKEN_ENV: self.MALFORMED['non-ASCII, latin-1']}):
                text = f"{self.MALFORMED['non-ASCII, latin-1'].encode('latin-1')!r} / {self.MALFORMED['non-ASCII, latin-1']}"
                self.assertNotKept(self.HALVES, forecast_feed.scrub(text))


FORECAST_FILES = ('lab/forecasts/forecasts.json', 'lab/forecasts/last_review.json', 'lab/forecasts/PLAYBOOK.md',
                  'lab/forecasts/archive/old.json')
CODE_FILES = ('lab/scanners/engine.py', 'lab/predmarkets/forecast_feed.py', 'lab/predmarkets/forecast_review.py', 'lab/marketdata/board.py',
              'lab/research/studies/kalshi_nowcast.py', 'terminal/service.py', 'terminal/RELEASE', 'Dockerfile',
              'requirements.txt', 'AGENTS.md', 'docs/decisions/LEDGER.md')


class WatchPatterns(unittest.TestCase):
    """#44: the forecaster's commits to lab/forecasts/ must not redeploy production (the bot reads them at runtime
    through this feed), while code under lab/ still does. Production deploys on deploy.yml's on.push.paths, read by
    ops/release_notes.py exactly as release.sh's "nothing deployable" gate reads them (#1605)."""

    def setUp(self):
        from ops import release_notes
        self.rn = release_notes
        self.patterns = release_notes.load_patterns(str(REPO / '.github' / 'workflows' / 'deploy.yml'))

    def test_forecast_commits_do_not_deploy_and_code_still_does(self):
        for path in FORECAST_FILES + ('docs/reviews/x.md', 'docs/decisions/0001.md'):
            self.assertFalse(self.rn.watched(path, self.patterns), path)
        for path in CODE_FILES:
            self.assertTrue(self.rn.watched(path, self.patterns), path)
        self.assertLess(self.patterns.index('lab/**'), self.patterns.index('!lab/forecasts/**'))  # the last match decides


class Checks(unittest.TestCase):
    def test_the_build_and_the_feed_apply_the_same_rules(self):
        forecasts = (REPO / 'lab' / 'forecasts' / 'forecasts.json').read_bytes()
        report = (REPO / 'lab' / 'forecasts' / 'last_review.json').read_bytes()
        self.assertEqual(forecast_review.check_texts(forecasts, report), [])
        with patch.object(forecast_review, 'check_texts', return_value=['forecasts.json: nope']) as rules:
            self.assertEqual(forecast_review.check_files(), ['forecasts.json: nope'])
            self.assertEqual(forecast_feed.check(forecasts, report, NOW), (['forecasts.json: nope'], None))
        self.assertEqual(rules.call_count, 2)

    def test_settle_writes_the_file_as_the_routine_does_and_only_when_a_forecast_settled(self):
        # The forecaster's --settle step turned "±" into "\\u00b1" and rewrote an unchanged file (coordinator, 2026-10-15).
        forecasts, _ = pair(NOW)
        rows = json.loads(forecasts)
        rows[0]['thesis'] = 'about 50% ± 5'
        text = json.dumps(rows, indent=2, ensure_ascii=False) + '\n'
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'forecasts.json'
            path.write_text(text, encoding='utf-8')
            with patch.object(forecast_review, 'FORECASTS', path), \
                    patch.object(forecast_review, '_market', return_value={'status': 'active', 'result': '', 'yes_bid_dollars': '0.4',
                                                                            'yes_ask_dollars': '0.5'}), \
                    patch.object(forecast_review, 'external_probability', return_value=None):
                forecast_review.review(settle=True)
                self.assertEqual(path.read_text(encoding='utf-8'), text)  # nothing settled: not rewritten
            with patch.object(forecast_review, 'FORECASTS', path), \
                    patch.object(forecast_review, '_market', return_value={'status': 'settled', 'result': 'yes', 'yes_bid_dollars': '0.99',
                                                                            'yes_ask_dollars': '1'}), \
                    patch.object(forecast_review, 'external_probability', return_value=None):
                forecast_review.review(settle=True)
            written = path.read_text(encoding='utf-8')
            self.assertIn('± 5', written)
            self.assertNotIn('\\u00b1', written)
            self.assertEqual(json.loads(written)[0]['status'], 'settled')

    def test_report_fields_are_checked(self):
        forecasts, _ = pair(NOW)
        for report, word in (({'at': 'x', 'trigger': '', 'summary': '', 'changes': [], 'notes': []}, 'bad at'),
                             ({'at': iso(NOW), 'trigger': '', 'summary': '', 'changes': 'abc', 'notes': []}, 'lists of strings'),
                             ({'at': 5, 'trigger': '', 'summary': '', 'changes': [], 'notes': []}, 'bad at')):
            problems = forecast_review.check_texts(forecasts, json.dumps(report))
            self.assertTrue(any(word in p for p in problems), (report, problems))


class GitHubFetch(unittest.TestCase):
    """``fetch_github`` against a loopback stand-in for api.github.com."""

    def setUp(self):
        self.requests, self.routes = [], {}
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.requests.append((self.path, self.headers))  # case-insensitive lookups, as HTTP headers are
                status, headers, body, delay, drip = (*test.routes.get(self.path, (404, {}, b'', 0)), 0)[:5]
                if delay:
                    time.sleep(delay)
                if status == 200 and headers.get('ETag') and self.headers.get('If-None-Match') == headers['ETag']:
                    status, body = 304, b''
                try:
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    for chunk in [body[i:i + 1] for i in range(len(body))] if drip else [body]:  # drip: bytewise
                        self.wfile.write(chunk)
                        time.sleep(drip)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the timeout test's client has already given up

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        p = patch.object(forecast_feed, 'API', f'http://127.0.0.1:{self.server.server_port}')
        p.start()
        self.addCleanup(p.stop)
        self.base = f'/repos/{forecast_feed.REPO}'
        self.sha = 'f' * 40
        self.forecasts, self.report = pair(NOW)
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (200, {'ETag': '"h1"'}, self.sha.encode(), 0)
        self.routes[f'{self.base}/contents/lab/forecasts/forecasts.json?ref={self.sha}'] = (200, {}, self.forecasts, 0)
        self.routes[f'{self.base}/contents/lab/forecasts/last_review.json?ref={self.sha}'] = (200, {}, self.report, 0)

    def test_reads_both_files_at_the_data_branch_head_with_the_token_then_polls_conditionally(self):
        self.assertEqual(forecast_feed.BRANCH, 'data')  # the routines' output branch, not main (cost review rank 1)
        got = forecast_feed.fetch_github('tok')
        self.assertEqual(got, {'commit': self.sha, 'etag': '"h1"', 'forecasts': self.forecasts, 'last_review': self.report})
        self.assertEqual([p for p, _ in self.requests],
                         [f'{self.base}/commits/{forecast_feed.BRANCH}', f'{self.base}/contents/lab/forecasts/forecasts.json?ref={self.sha}',
                          f'{self.base}/contents/lab/forecasts/last_review.json?ref={self.sha}'])
        self.assertTrue(all(h['Authorization'] == 'Bearer tok' for _, h in self.requests))
        self.assertEqual(self.requests[0][1]['Accept'], 'application/vnd.github.sha')
        self.assertEqual(self.requests[1][1]['Accept'], 'application/vnd.github.raw+json')
        self.assertIsNone(forecast_feed.fetch_github('tok', etag='"h1"'))  # 304: main has not moved
        self.assertEqual(self.requests[-1][1]['If-None-Match'], '"h1"')
        self.assertEqual(forecast_feed.fetch_github('tok', known=self.sha), {'commit': self.sha, 'etag': '"h1"'})
        self.assertEqual(len(self.requests), 5)  # the last poll read no file

    def test_redirects_errors_and_oversize(self):
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (302, {'Location': 'http://127.0.0.1:9/elsewhere'}, b'', 0)
        with self.assertRaisesRegex(forecast_feed.FeedError, 'HTTP 302'):
            forecast_feed.fetch_github('tok')  # never followed, so the token goes nowhere else
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (404, {}, b'{"message": "Not Found"}', 0)
        with self.assertRaisesRegex(forecast_feed.FeedError, 'HTTP 404'):
            forecast_feed.fetch_github('tok')
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (200, {}, b'<html>', 0)
        with self.assertRaisesRegex(forecast_feed.FeedError, 'commit id'):
            forecast_feed.fetch_github('tok')
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (200, {}, self.sha.encode(), 0)
        with patch.object(forecast_review, 'MAX_FORECAST_BYTES', 10):
            got = forecast_feed.fetch_github('tok')
            self.assertEqual(len(got['forecasts']), 11)  # read cut at the bound + 1, so check() refuses it by size
            self.assertIn('over the 10-byte bound', forecast_feed.check(got['forecasts'], got['last_review'], NOW)[0][0])

    def test_a_slow_answer_times_out(self):
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (200, {}, self.sha.encode(), 1.0)
        with patch.object(forecast_feed, 'TIMEOUT', 0.2), self.assertRaises(OSError):  # TimeoutError is an OSError
            forecast_feed.fetch_github('tok')

    def test_a_dripping_answer_stops_at_the_deadline(self):
        # #44 review: a server sending a byte every 0.05 s never trips a 1 s per-read timeout (4.1 s in the probe).
        self.routes[f'{self.base}/commits/{forecast_feed.BRANCH}'] = (200, {}, self.sha.encode(), 0, 0.05)  # 40 bytes: 2 s
        started = time.monotonic()
        with patch.object(forecast_feed, 'TIMEOUT', 1), self.assertRaisesRegex(TimeoutError, 'poll deadline'):
            forecast_feed.fetch_github('tok', deadline=time.monotonic() + 0.3)
        self.assertLess(time.monotonic() - started, 1.2)
        with self.assertRaisesRegex(TimeoutError, 'poll deadline passed before'):
            forecast_feed.fetch_github('tok', deadline=time.monotonic() - 1)


if __name__ == '__main__':
    unittest.main()
