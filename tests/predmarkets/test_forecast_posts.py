"""ADR 0028 step 3: the forecaster posts its copy to the API (desk database) instead of committing it to git."""
import json
import os
import sqlite3
from datetime import timedelta
from unittest.mock import patch

from lab.predmarkets import forecast_feed
from tests.predmarkets.test_forecast_feed import NOW, FakeMain, FeedCase, iso, pair, row


def body(at, rows=None):
    forecasts, report = pair(at, rows)
    return {'forecasts': json.loads(forecasts), 'last_review': json.loads(report)}


class Posts(FeedCase):
    def setUp(self):
        super().setUp()
        p = patch.dict(os.environ, {'FORECAST_FEED_TOKEN': ''})  # the data branch feed is off: only posts apply
        p.start()
        self.addCleanup(p.stop)

    def test_a_post_applies_at_the_next_cycle_and_once(self):
        got = forecast_feed.post(body(NOW - timedelta(hours=1), [row(p=0.55)]), NOW)
        self.assertEqual((got['id'], got['items'], got['active'], got['review_at']), (1, 1, 1, iso(NOW - timedelta(hours=1))))
        self.assertEqual(forecast_feed.serving(NOW)['source'], 'baked')  # stored, not serving yet
        self.assertEqual(forecast_feed.refresh(NOW), {'applied': 'post:1', 'changed': True})
        c = forecast_feed.serving(NOW)
        self.assertEqual((c['source'], c['commit'], c['rows'][0]['probability']), ('runtime', 'post:1', 0.55))
        self.assertEqual(c['blob'], got['blob'])
        self.assertIn('off', forecast_feed.refresh(NOW))  # nothing new posted: the data branch path, off here
        self.assertIn('Forecasts updated without a restart', self.log.read_text())

    def test_refused_posts_are_not_stored(self):
        for bad in ({'forecasts': []}, {'forecasts': [], 'last_review': {}, 'x': 1}, 'text',
                    body(NOW - timedelta(hours=1), [row(p=1.5)]),  # breaks the build's rules
                    body(NOW - timedelta(hours=6))):               # older than the baked copy (5 h before NOW)
            with self.assertRaises(ValueError, msg=str(bad)[:60]):
                forecast_feed.post(bad, NOW)
        self.assertFalse((self.dir / 'desk.sqlite').exists() and sqlite3.connect(self.dir / 'desk.sqlite').execute(
            'SELECT COUNT(*) FROM forecast_posts').fetchone()[0])

    def test_a_post_waits_out_a_trading_window(self):
        forecast_feed.post(body(NOW - timedelta(hours=1)), NOW)
        window = NOW.replace(hour=13, minute=50)  # 09:50 ET: the US open window
        self.assertIn('held', forecast_feed.refresh(window))
        self.assertEqual(forecast_feed.serving(NOW)['source'], 'baked')
        self.assertEqual(forecast_feed.refresh(NOW)['applied'], 'post:1')

    def test_an_at_ahead_of_the_clock_is_retried_until_it_applies(self):
        ahead = NOW + timedelta(minutes=80)  # past the 1 h skew at NOW; within it 25 minutes later (14:55 ET, no window)
        forecast_feed.post(body(ahead), NOW)  # stored: the routine rounds `at` up
        r = forecast_feed.refresh(NOW)
        self.assertEqual((r['rejected'], r['retry']), ('post:1', True))
        self.assertEqual(forecast_feed.refresh(NOW + timedelta(minutes=25))['applied'], 'post:1')

    def test_the_newest_post_wins_and_the_data_branch_checkpoint_is_kept(self):
        state = forecast_feed.STATE
        state.mkdir(parents=True, exist_ok=True)
        (state / 'feed.json').write_text(json.dumps({'checked_commit': 'b' * 40, 'etag': '"bbbbbbbb"'}))
        forecast_feed.post(body(NOW - timedelta(hours=2), [row(p=0.5)]), NOW)
        forecast_feed.post(body(NOW - timedelta(hours=1), [row(p=0.6)]), NOW)
        self.assertEqual(forecast_feed.refresh(NOW)['applied'], 'post:2')
        saved = json.loads((state / 'feed.json').read_text())
        self.assertEqual((saved['checked_commit'], saved['etag'], saved['posted_id']), ('b' * 40, '"bbbbbbbb"', 2))

    def test_a_test_fetch_still_bypasses_posts(self):
        forecast_feed.post(body(NOW - timedelta(hours=1)), NOW)
        main = FakeMain(files=pair(NOW - timedelta(minutes=30)))
        self.assertEqual(forecast_feed.refresh(NOW, fetch=main)['applied'], 'a' * 40)

    def test_posts_are_append_only(self):
        forecast_feed.post(body(NOW - timedelta(hours=1)), NOW)
        con = sqlite3.connect(self.dir / 'desk.sqlite')
        for sql in ('UPDATE forecast_posts SET blob = blob', 'DELETE FROM forecast_posts'):
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'append-only'):
                con.execute(sql)
        con.close()

    def test_current_copy_is_what_serves_as_stored(self):
        c = forecast_feed.current_copy(NOW)
        self.assertEqual((c['source'], c['forecasts'][0]['probability'], c['last_review']['at']),
                         ('baked', 0.4, iso(NOW - timedelta(hours=5))))
        forecast_feed.post(body(NOW - timedelta(hours=1), [row(p=0.7)]), NOW)
        forecast_feed.refresh(NOW)
        c = forecast_feed.current_copy(NOW)
        self.assertEqual((c['source'], c['commit'], c['forecasts'][0]['probability']), ('runtime', 'post:1', 0.7))
        self.assertEqual(forecast_feed.post({'forecasts': c['forecasts'], 'last_review': {**c['last_review'], 'at': iso(NOW)}},
                                            NOW)['id'], 2)  # read, edit, post back
