import json
import unittest

from lab.predmarkets import forecast_review
from lab.scanners.engine import FORECASTS


class ForecastFile(unittest.TestCase):
    def test_committed_forecasts_are_valid(self):
        # A malformed edit by the research session must fail the build, not reach production.
        self.assertEqual(forecast_review.validate(json.loads(FORECASTS.read_text())), [])

    def test_routine_report_is_valid(self):
        # The terminal shows the routine's last review; a malformed report must fail the build.
        report = json.loads((FORECASTS.parent / 'last_review.json').read_text())
        self.assertTrue({'at', 'trigger', 'summary', 'changes', 'notes'} <= set(report))
        self.assertTrue(all(isinstance(x, str) for x in report['changes'] + report['notes']))

    def test_validation_catches_bad_bands_and_sources(self):
        bad = [{'id': 'x', 'market': 'M', 'question': 'q', 'probability': 0.5, 'low': 0.6, 'high': 0.7, 'thesis': 't',
                'sources': [{'url': 'http://insecure'}], 'author': 'a', 'updated_at': '2026-09-25T00:00:00Z',
                'review_by': '2026-10-01', 'status': 'active'}]
        problems = forecast_review.validate(bad)
        self.assertTrue(any('low <= probability' in p for p in problems))
        self.assertTrue(any('https' in p for p in problems))

    def test_external_mapping_must_be_polymarket_slugs(self):
        base = json.loads(FORECASTS.read_text())[0]
        bad = [dict(base, external=[{'source': 'polymarket', 'markets': []}])]
        self.assertTrue(any('external' in p for p in forecast_review.validate(bad)))

    def test_curated_ids_optional_fields_are_checked(self):
        # #44 review: an 'analyst-' id skipped the 7 h staleness pause (scanners.ai_author), a list, dict or huge-int
        # version broke the forecast_marks INSERT every cycle, and non-list keywords broke forecast_view.
        base = json.loads(FORECASTS.read_text())[0]
        refused = {'id': ['analyst-x', 'analyst-KXCPI-26SEP-T0.5'],
                   'version': [['v1'], {'v': 1}, 10 ** 30, 7, None, 1.5, True, 'v' * 65],
                   'keywords': [None, 3, True, 1.5, [1, 2], 'CPI', [None], ['k' * 65], [f'k{i}' for i in range(21)]]}
        for field, values in refused.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    problems = forecast_review.validate([dict(base, **{field: value})])
                    self.assertTrue(problems, value)
                    self.assertTrue(all(field in p or 'analyst' in p for p in problems), problems)
        for change in ({'id': 'Analyst-x'}, {'id': 'x-analyst-y'}, {'version': 'v' * 64}, {'version': ''},
                       {'keywords': []}, {'keywords': ['k' * 64] * 20}):
            with self.subTest(change=change):
                self.assertEqual(forecast_review.validate([dict(base, **change)]), [])

    def test_triage_names_only_forecasts_that_need_research(self):
        f = {'id': 'x', 'low': 0.3, 'high': 0.5, 'market_at_forecast': 0.40}
        calm = {'id': 'x', 'status': 'active', 'ai': 0.4, 'bid': 0.39, 'ask': 0.41, 'polymarket': 0.42, 'review_due': False}
        self.assertEqual(forecast_review.triage([calm], [f]), {})
        moved = dict(calm, bid=0.54, ask=0.56, polymarket=0.55)
        reasons = forecast_review.triage([moved], [f])['x']
        self.assertEqual(len(reasons), 3)  # moved, outside the band, both venues agree against the AI
        self.assertIn('review date', forecast_review.triage([dict(calm, review_due=True)], [f])['x'][0])

    def test_track_record_compares_with_market(self):
        rows = [{'outcome': 1.0, 'brier_ai': 0.04, 'brier_market': 0.09}, {'outcome': 0.0, 'brier_ai': 0.25, 'brier_market': 0.16}]
        rec = forecast_review.track_record(rows)
        self.assertEqual((rec['settled'], rec['ai_beats_market']), (2, 1))



class ImageCheck(unittest.TestCase):
    """`python -m lab.predmarkets.forecast_review --check` runs in the production image build (the suites no longer do), so a
    malformed routine commit to main fails the build and production keeps the running image (#78)."""

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path
        self.dir = Path(tempfile.mkdtemp(prefix='forecast-check-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.forecasts = self.dir / 'forecasts.json'
        self.forecasts.write_text(FORECASTS.read_text())
        (self.dir / 'last_review.json').write_text((FORECASTS.parent / 'last_review.json').read_text())

    def test_the_committed_files_pass(self):
        self.assertEqual(forecast_review.check_files(), [])
        self.assertEqual(forecast_review.check_files(self.forecasts), [])

    def test_malformed_files_are_named(self):
        report = self.dir / 'last_review.json'
        for path, text, word in ((self.forecasts, '[{"id": ', 'forecasts.json'),
                                 (self.forecasts, '[{"id": "x"}]', 'missing'),
                                 (report, '{"at": "x"}', 'last_review.json'),
                                 (report, '{"at": "", "trigger": "", "summary": "", "changes": [1], "notes": []}',
                                  'lists of strings'),
                                 (report, 'not json', 'last_review.json')):
            good = path.read_text()
            path.write_text(text)
            problems = forecast_review.check_files(self.forecasts)
            self.assertTrue(any(word in p for p in problems), (text, problems))
            path.write_text(good)
        (self.dir / 'last_review.json').unlink()
        self.assertTrue(forecast_review.check_files(self.forecasts))

    def test_the_cli_exits_by_the_result_without_the_network(self):
        import contextlib
        import io
        from unittest import mock
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(forecast_review, 'review', side_effect=AssertionError('no network in --check')):
            with self.assertRaises(SystemExit) as ok:
                forecast_review.main(['--check'])
            with mock.patch.object(forecast_review, 'check_files', return_value=['forecasts.json: bad']):
                with self.assertRaises(SystemExit) as bad:
                    forecast_review.main(['--check'])
        self.assertEqual((ok.exception.code, bad.exception.code), (0, 1))
        self.assertIn('forecast files ok', out.getvalue())


if __name__ == '__main__':
    unittest.main()
