"""#538 slice B4: /api/research serves what readers use, activity rows carry their venue, /api/system?view=sources.

* ``/api/research`` stops serving ``studies``, ``kalshi`` and ``kalshiWeather`` (nothing in terminal/static, qa/staging, ops/,
  the workflows or the playbooks reads them) and stops reading the study files to build them. ``forecast_feed`` stays: both
  forecast playbooks verify the pickup there.
* Every activity row served (the desk's, ``/api/list?kind=activity``, saved fixtures) gains a top-level ``venue``, copied
  from ``data.venue`` (null when absent); ``data.venue`` is unchanged.
* ``GET /api/system?view=sources`` is ``{at, sources}``: the full body's ``sources`` and ``at`` without the journal build,
  the resource read and the market-data health. Same auth as ``/api/system``. An unknown ``view`` is 400 ``bad_view``
  (not the full body: that costs what the view exists to skip).

No network: netguard refuses it."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import service  # noqa: E402  terminal/service.py
from tests import netguard  # noqa: E402
from tests.test_api_trims import T0, _Service  # noqa: E402  the B3 fixtures: jobs, a temporary volume, restored after each test

netguard.install()

RESEARCH_GONE = ('studies', 'kalshi', 'kalshiWeather')
STUDY_FILES = ('exit_overlay.json', 'kalshi_nowcast.json', 'kalshi_polymarket.json', 'kalshi_longshot.json', 'kalshi_weather.json',
               'ibs_timing.json', 'long_short.json')
PLAYBOOKS = ('docs/product/analyst-playbook.md', 'lab/forecasts/PLAYBOOK.md', 'docs/process/deploy-review-playbook.md')


class ResearchTrims(_Service):
    def board(self, path, fallback=None):
        """``service.read`` over a one-experiment leaderboard; every other file is a recognisable stub."""
        self.read_names.append(path.name)
        return {'experiments': [{'experiment': 'x', 'verdict': 'PASS'}]} if path.name == 'leaderboard.json' else {'verdict': 'stub', 'rows': [1] * 9}

    def setUp(self):
        super().setUp()
        self.read_names = []
        self.stack.enter_context(patch.object(service, 'read', side_effect=self.board))
        self.stack.enter_context(patch.object(service, 'research_evidence', return_value={'status': 'ok'}))
        # the fixture's checkout: one experiment file beside its one-row board (#2360 lists the files from the same place)
        self.stack.enter_context(patch.object(service, 'experiment_files', return_value=['x']))

    def test_research_serves_the_leaderboard_the_forecast_feed_and_the_calendar_only(self):
        for body in (service.research(), service.research_view()):
            self.assertEqual([k for k in RESEARCH_GONE if k in body], [])  # develop: all three were served
            self.assertEqual(set(body), {'leaderboard', 'forecast_feed', 'whats_next'})  # #3612: the dated research calendar
        self.assertEqual([e['experiment'] for e in service.research_view()['leaderboard']['experiments']], ['x'])

    def test_the_study_files_are_not_read_to_build_it(self):
        service.research_view()
        self.assertEqual(self.read_names, ['leaderboard.json', 'cash_hurdle.json'])  # develop: the seven study files and kalshi_longshot/weather again
        self.assertEqual(set(STUDY_FILES) & set(self.read_names), set())

    def test_a_saved_snapshot_is_served_in_todays_shape(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        saved = {'leaderboard': {'experiments': [{'experiment': 'x', 'equity': [[1, 1]]}]}, 'forecast_feed': {'source': 'runtime'},
                 'kalshi': {'verdict': 'v', 'summary': {'a': 1}}, 'kalshiWeather': {'verdict': 'w'}, 'studies': {'exit_overlay': {}}}
        (root / 'research.json').write_text(json.dumps(saved))
        code, body = service.fixture_response(root, '/api/research', '')
        self.assertEqual(code, 200)
        self.assertEqual(set(body), {'leaderboard', 'forecast_feed'})
        self.assertEqual((body['forecast_feed'], body['leaderboard']['experiments'][0]['curves']), ({'source': 'runtime'}, True))
        self.assertEqual(json.loads((root / 'research.json').read_text()), saved)  # the snapshot itself is untouched

    def test_slim_research_drops_only_what_it_lists(self):
        out = service.slim_research({'leaderboard': {'experiments': []}, 'forecast_feed': {'a': 1}, 'future_field': 3, **{k: {} for k in RESEARCH_GONE}})
        self.assertEqual(set(out), {'leaderboard', 'forecast_feed', 'future_field'})
        self.assertEqual(service.slim_research(None), {'leaderboard': {'experiments': []}})
        self.assertEqual(set(service.RESEARCH_UNSERVED), set(RESEARCH_GONE))

    def test_forecast_feed_is_named_by_the_forecast_playbooks_and_served(self):
        text = {name: (ROOT / name).read_text() for name in PLAYBOOKS}
        self.assertEqual([name for name, t in text.items() if 'forecast_feed' in t], ['docs/product/analyst-playbook.md', 'lab/forecasts/PLAYBOOK.md'])
        self.assertIn('forecast_feed', service.research_view())
        for name, t in text.items():  # no playbook names a field this slice stopped serving
            self.assertEqual([w for w in ('studies', 'kalshiWeather', '`kalshi`') if w in t], [], name)


class ActivityVenue(_Service):
    def log(self):
        from lab.core import activity
        activity.log('trade', 'open session: submitted 2 orders', venue='alpaca', symbols=['SPY'])
        activity.log('trade', 'Kalshi demo fill: 3 YES', venue='kalshi_demo')
        activity.log('learning', 'Forecast f1 settled', source='desk analyst')  # data without a venue
        activity.log('system', 'Bot started (source abc1234)')  # no data at all

    def check(self, rows):
        by = {r['message']: r for r in rows}
        self.assertEqual(len(rows), 4)
        self.assertTrue(all('venue' in r for r in rows))  # develop: none
        self.assertEqual({m: r['venue'] for m, r in by.items()},
                         {'open session: submitted 2 orders': 'alpaca', 'Kalshi demo fill: 3 YES': 'kalshi_demo',
                          'Forecast f1 settled': None, 'Bot started (source abc1234)': None})
        self.assertEqual(by['open session: submitted 2 orders']['data'], {'venue': 'alpaca', 'symbols': ['SPY']})  # data.venue is kept
        self.assertEqual(by['Kalshi demo fill: 3 YES']['data'], {'venue': 'kalshi_demo'})
        self.assertEqual(by['Forecast f1 settled']['data'], {'source': 'desk analyst'})
        self.assertNotIn('data', by['Bot started (source abc1234)'])
        self.assertTrue(all({'id', 'at', 'kind', 'message'} <= set(r) for r in rows))

    def test_the_desks_activity_rows_carry_a_top_level_venue(self):
        self.log()
        self.check(service.desk()['activity'])

    def test_the_activity_list_rows_carry_a_top_level_venue(self):
        self.log()
        code, body = service.api_list('kind=activity&limit=10')
        self.assertEqual((code, body['kind'], body['total']), (200, 'activity', None))
        self.check(body['items'])

    def test_a_page_past_the_first_carries_it_too(self):
        self.log()
        code, body = service.api_list('kind=activity&offset=2&limit=2')
        self.assertEqual([(r['message'], r['venue']) for r in body['items']],
                         [('Kalshi demo fill: 3 YES', 'kalshi_demo'), ('open session: submitted 2 orders', 'alpaca')])

    def test_other_lists_gain_no_venue(self):
        code, body = service.api_list('kind=positions')
        self.assertEqual([p['symbol'] for p in body['items']], ['SPY'])
        self.assertNotIn('venue', body['items'][0])

    def test_saved_fixtures_are_served_with_it_and_are_not_changed(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        rows = [{'id': 'a', 'at': T0, 'kind': 'trade', 'message': 'm', 'data': {'venue': 'okx'}},
                {'id': 'b', 'at': T0, 'kind': 'system', 'message': 'n'},
                {'id': 'c', 'at': T0, 'kind': 'trade', 'message': 'o', 'data': 'not a dict'}]
        saved = {'accounts': {}, 'activity': rows}
        (root / 'desk.json').write_text(json.dumps(saved))
        code, desk = service.fixture_response(root, '/api/desk', '')
        self.assertEqual([r['venue'] for r in desk['activity']], ['okx', None, None])
        code, body = service.fixture_response(root, '/api/list', 'kind=activity')
        self.assertEqual([r['venue'] for r in body['items']], ['okx', None, None])
        self.assertEqual(body['items'][0]['data'], {'venue': 'okx'})
        self.assertEqual(json.loads((root / 'desk.json').read_text()), saved)

    def test_with_venue_copies_the_row(self):
        row = {'id': 'a', 'data': {'venue': 'bybit', 'n': 1}}
        out = service.with_venue(row)
        self.assertEqual(out, {'id': 'a', 'data': {'venue': 'bybit', 'n': 1}, 'venue': 'bybit'})
        self.assertNotIn('venue', row)  # the input row is not changed
        self.assertEqual(service.with_venue('not a row'), 'not a row')


class Http(_Service):
    """/api/system over HTTP with the analyst token (the cloud routines' credential, accepted on every /api/ route)."""

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': 'fixture-password-with-32-characters',
                                                         'DESK_ANALYST_TOKEN': self.TOKEN}))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, token=None):
        """``token``: None sends the analyst token, '' sends no Authorization header, anything else is sent as the bearer."""
        headers = {} if token == '' else {'Authorization': 'Bearer ' + (self.TOKEN if token is None else token)}
        request = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}', headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'null')

    def test_the_sources_view_is_at_and_sources_equal_to_the_full_views(self):
        code, view = self.get('/api/system?view=sources')
        self.assertEqual(code, 200)
        self.assertEqual(set(view), {'at', 'sources', 'reconciliation'})  # #1436: the clean-week streak for the Desk
        self.assertRegex(view['at'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}')
        code, full = self.get('/api/system')
        self.assertEqual(code, 200)
        self.assertEqual(view['sources'], full['sources'])
        self.assertTrue(view['sources'] and all({'name', 'status', 'updatedAt', 'staleAt', 'error'} <= set(s) for s in view['sources']))

    def test_the_full_view_is_unchanged(self):
        code, full = self.get('/api/system')
        self.assertEqual(code, 200)
        # #372 items 1 and 2 add `reconciliation` (docs/operations/reconciliation.md); the view keeps serving only `at` and `sources`
        self.assertEqual(set(full), {'at', 'sources', 'resources', 'marketdata', 'journal', 'reconciliation', 'reconciliation_day', 'reconciliation_record', 'notes', 'venues',
                                     'crypto_session'})  # #2261: venues; #3039: crypto_session
        self.assertEqual(self.get('/api/system?')[0], 200)  # an empty query is no query

    def test_the_view_skips_the_journal_the_resources_and_the_market_data_health(self):
        from lab.desk import journal
        guards = {name: MagicMock(side_effect=AssertionError(f'{name} ran for ?view=sources'))
                  for name in ('decision_journal', 'resources', 'marketdata_health', 'system')}
        with patch.multiple(service, **guards), patch.object(journal, 'build', side_effect=AssertionError('journal.build ran')) as build:
            code, view = self.get('/api/system?view=sources')
            self.assertEqual(code, 200, view)
            self.assertEqual(set(view), {'at', 'sources', 'reconciliation'})
            self.assertEqual(service.system_sources()['sources'], view['sources'])
        for name, mock in guards.items():
            mock.assert_not_called()
        build.assert_not_called()

    def test_the_full_view_does_call_them(self):
        """The guard above would notice: the full body builds the journal, reads the resources and the market-data health."""
        from lab.desk import journal
        with patch.object(journal, 'build', wraps=journal.build) as build, \
                patch.object(service, 'resources', wraps=service.resources) as resources, \
                patch.object(service, 'marketdata_health', wraps=service.marketdata_health) as health:
            self.assertEqual(self.get('/api/system')[0], 200)
        self.assertEqual((build.call_count, resources.call_count, health.call_count), (1, 1, 1))

    def test_the_view_has_the_same_auth_as_the_full_view(self):
        paths = ('/api/system', '/api/system?view=sources', '/api/system?view=nope')
        with patch.object(service, 'system_sources', create=True, side_effect=AssertionError('built before the auth check')) as built:
            for token in ('', 'wrong-token-with-at-least-32-characters'):
                for path in paths:  # every refusal is the full view's, the bad view's included: the gate comes first
                    self.assertEqual(self.get(path, token), (401, {'error': 'authentication_required'}), (path, token))
            built.assert_not_called()
        self.assertEqual([self.get(p)[0] for p in paths], [200, 200, 400])  # past the gate, a bad view is the route's own 400

    def test_an_unknown_view_is_a_400_not_the_full_body(self):
        for query, error in (('view=nope', 'bad_view'), ('view=', 'bad_view'), ('view=Sources', 'bad_view'), ('view=full', 'bad_view'),
                             ('view', 'bad_query'), ('view=sources&view=sources', 'bad_query'), ('view=sources&x=1', 'bad_query'),
                             ('x=1', 'bad_query')):
            self.assertEqual(self.get('/api/system?' + query), (400, {'error': error}), query)

    def test_no_other_route_takes_the_view_parameter(self):
        for path in ('/api/pulse?view=sources', '/api/research?view=sources', '/api/market_read?view=sources'):
            self.assertEqual(self.get(path), (404, {'error': 'not_found'}), path)  # unchanged: a query is refused outside the list routes
        # critique round 3, R3-BB-15: /api/desk takes ?view=core only; any other view is its own 400, never the full body
        self.assertEqual(self.get('/api/desk?view=sources'), (400, {'error': 'bad_view'}))

    def test_a_saved_system_body_serves_the_view_in_dev(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        saved = {'at': T0, 'sources': [{'name': 'n', 'status': 'fresh'}], 'journal': {'entries': [1] * 9}, 'resources': {'rss_mb': 1}}
        (root / 'system.json').write_text(json.dumps(saved))
        self.assertEqual(service.fixture_response(root, '/api/system', 'view=sources'), (200, {'at': T0, 'sources': saved['sources']}))
        (root / 'system.json').write_text(json.dumps({'sources': []}))  # a snapshot that predates `at`
        self.assertEqual(service.fixture_response(root, '/api/system', 'view=sources'), (200, {'at': None, 'sources': []}))
        self.assertEqual(service.fixture_response(root, '/api/system', 'view=nope'), (400, {'error': 'bad_view'}))
        self.assertEqual(service.fixture_response(root, '/api/system', '')[1], (root / 'system.json').read_bytes())  # the full body: as before


if __name__ == '__main__':
    unittest.main()
