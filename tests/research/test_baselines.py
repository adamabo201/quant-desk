"""Immutable baseline contracts on synthetic daily returns, never real holdouts."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.research import baselines, registry


class Baselines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.index = pd.date_range('2025-01-01', periods=5)
        self.returns = pd.Series([0, .012345678901234567, -.00987654321098765, 0, .003], self.index)
        self.inputs = {'hashes': {'prices/close': 'a' * 64}, 'normalization': 'synthetic fixture'}

    def build(self, returns=None, expected=None):
        return baselines.build(
            self.returns if returns is None else returns, self.index if expected is None else expected,
            experiment='fixture', config={'window': 20}, spec_bytes=b'fixture spec',
            evaluation={'at': '2025-01-06T00:00:00+00:00', 'looks': 1, 'data_version': 2,
                        'evaluated_at_commit': 'b' * 40, 'evaluation_provenance': 'pinned'},
            requested_bounds=('2025-01-01', '2025-01-05'),
            cost={'stress_bps_per_turnover': 6, 'execution': 'close', 'annual_borrow_rates': 0.01,
                  'funding': 'not_applicable'}, inputs=copy.deepcopy(self.inputs),
            calendar_kind='crypto_24_7_panel')

    def test_roundtrip_preserves_every_return_and_genuine_zero(self):
        payload = self.build()
        ref = baselines.publish(payload, self.directory)
        restored = baselines.read(ref, self.directory, source_hashes=self.inputs['hashes'])['payload']
        self.assertEqual([row[1] for row in restored['rows']], self.returns.tolist())
        self.assertEqual(restored['sample']['count'], 5)
        self.assertEqual(restored['eligibility']['status'], 'unavailable')
        self.assertEqual(ref['sha256'], hashlib.sha256(baselines.canonical(payload)).hexdigest())
        self.assertEqual(restored['config_sha256'], baselines.digest({'window': 20}))
        self.assertEqual(restored['experiment_spec_sha256'], hashlib.sha256(b'fixture spec').hexdigest())

    def test_identical_publish_reuses_but_corrupt_existing_address_is_rejected(self):
        payload = self.build()
        ref = baselines.publish(payload, self.directory)
        self.assertEqual(baselines.publish(payload, self.directory), ref)
        target = self.directory / f"{ref['sha256']}.json"
        target.write_bytes(b'corrupt')
        with self.assertRaises(baselines.BaselineError):
            baselines.publish(payload, self.directory)
        self.assertEqual(target.read_bytes(), b'corrupt')
        with self.assertRaises(baselines.BaselineError):
            baselines.read(ref, self.directory)
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_changed_returns_get_a_new_address_preserving_old_bytes(self):
        first = baselines.publish(self.build(), self.directory)
        changed = self.returns.copy()
        changed.iloc[1] += 1e-10
        second = baselines.publish(self.build(changed), self.directory)
        self.assertNotEqual(first['sha256'], second['sha256'])
        self.assertEqual(baselines.read(first, self.directory)['payload']['rows'][1][1], self.returns.iloc[1])

    def test_missing_duplicate_reversed_sessions_and_nonfinite_returns_fail(self):
        duplicate = self.returns.copy()
        duplicate.index = [self.index[0], self.index[0], *self.index[2:]]
        for value in [self.returns.drop(self.index[2]), self.returns.iloc[::-1], duplicate,
                      self.returns.mask(self.returns.index == self.index[1]),
                      self.returns.replace(self.returns.iloc[1], float('inf'))]:
            with self.subTest(index=list(value.index)), self.assertRaises(baselines.BaselineError):
                self.build(value)

    def test_intraday_or_timezone_labels_not_silently_converted(self):
        for idx in [self.index + pd.Timedelta(hours=1), self.index.tz_localize('UTC')]:
            values = self.returns.copy()
            values.index = idx
            with self.assertRaises(baselines.BaselineError):
                self.build(values, idx)

    def test_exchange_weekends_are_not_filled_and_missing_exchange_day_fails(self):
        idx = pd.to_datetime(['2025-01-03', '2025-01-06', '2025-01-07'])
        with self.assertRaises(baselines.BaselineError):
            self.build(pd.Series([0., .01], idx[[0, 2]]), idx)
        self.assertEqual(baselines.sessions(idx), ['2025-01-03', '2025-01-06', '2025-01-07'])

    def test_legacy_chart_cannot_be_read_or_exported_as_returns(self):
        self.assertEqual(baselines.read(None, self.directory),
                         {'status': 'unavailable', 'reason': 'legacy_missing_baseline'})
        with self.assertRaises(baselines.BaselineError):
            self.build([['2025-01-01', 1.0], ['2025-01-05', 1.01]])
        with self.assertRaises(baselines.BaselineError):
            self.build(self.returns.iloc[::2])  # chart-sampled dates are not daily observations

    def test_manifest_hashes_and_sample_alignment_verified(self):
        for key, value in [('config_sha256', '0' * 64), ('inputs_sha256', '0' * 64),
                           ('sample', {'first': '2025-01-01', 'last': '2025-01-05', 'count': 4})]:
            payload = self.build()
            payload[key] = value
            with self.subTest(key=key), self.assertRaises(baselines.BaselineError):
                baselines.validate(payload)
        payload = self.build()
        payload['calendar']['sessions_sha256'] = '0' * 64
        with self.assertRaises(baselines.BaselineError):
            baselines.validate(payload)
        ref = baselines.publish(self.build(), self.directory)
        with self.assertRaises(baselines.BaselineError):
            baselines.read(ref, self.directory, source_hashes={'prices/close': 'c' * 64})

    def test_input_hash_tracks_values_dates_and_missing_values(self):
        frame = pd.DataFrame({'SPY': [100., float('nan'), 101.]}, index=self.index[:3])
        original = baselines.frame_hash(frame)
        self.assertEqual(original, baselines.frame_hash(frame.copy()))
        changed = frame.fillna(0)
        self.assertNotEqual(original, baselines.frame_hash(changed))
        changed.index = changed.index + pd.Timedelta(days=1)
        self.assertNotEqual(baselines.frame_hash(frame.fillna(0)), baselines.frame_hash(changed))

    def test_provenance_capture_reuses_the_funding_frame_passed_to_backtest(self):
        frame = pd.DataFrame({'BTC/USD': [100., 101., 102., 103., 104.]}, index=self.index)
        prices = {key: frame.copy() for key in ('open', 'high', 'low', 'close', 'volume')}
        funding = frame * .000001
        exp = registry.Experiment('fixture', 'fixture', 'fixture', ['BTC/USD'], 'BTC/USD',
                                  ('2024-01-01', '2024-12-31'), ('2025-01-01', None), instrument='perp')
        capture = {}
        sentinel = object()
        with patch.dict(registry.STRATEGIES, fixture=lambda prices: prices['close'] * 0 + 1), \
             patch.dict(registry.EXECUTION, fixture='close'), \
             patch.object(exp, 'funding', return_value=funding) as get_funding, \
             patch.object(registry.backtest, 'run', return_value=sentinel) as run:
            self.assertIs(registry.simulate(exp, prices, {}, 6, baseline_inputs=capture), sentinel)
        get_funding.assert_called_once()
        self.assertIs(run.call_args.args[-1], funding)
        self.assertEqual(capture['hashes']['funding'], baselines.frame_hash(funding))
        self.assertEqual(capture['cost']['annual_borrow_rates'], 0.0)

    def test_readiness_reports_every_schema1_gap_and_preserves_zero_returns(self):
        ref = baselines.publish(self.build(), self.directory)
        target = self.directory / f"{ref['sha256']}.json"
        before = target.read_bytes()
        result = baselines.assess_readiness(ref, self.directory, source_hashes=self.inputs['hashes'])
        self.assertFalse(result['eligible_for_forward_bands'])
        self.assertEqual(result['artifact_status'], 'available')
        self.assertEqual({b['code'] for b in result['blockers']}, {
            'authoritative_calendar_not_certified', 'input_missingness_provenance_unavailable',
            'cost_compatibility_unknown', 'forward_basis_compatibility_unknown'})
        self.assertTrue(result['checks']['one_clean_look_recorded'])
        self.assertTrue(result['checks']['pinned_revision_recorded'])
        self.assertEqual(result['checks']['consumed_source_hashes'], 'matched')
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_readiness_evaluation_failures_do_not_hide_other_blockers(self):
        payload = self.build()
        payload['evaluation'] = {'looks': 2, 'evaluation_provenance': 'dirty'}
        payload['contaminated'] = True
        ref = baselines.publish(payload, self.directory)
        result = baselines.assess_readiness(ref, self.directory)
        codes = {b['code'] for b in result['blockers']}
        self.assertEqual(len(codes), 7)
        self.assertTrue({'evaluation_not_one_clean_look', 'evaluation_revision_not_pinned',
                         'evaluation_metadata_missing'} <= codes)
        self.assertEqual(result['checks']['consumed_source_hashes'], 'not_independently_checked')

    def test_readiness_rejects_boolean_look_count_and_unpinned_revision(self):
        for looks, contaminated, commit in [(True, False, 'b' * 40),
                                           (1, True, 'b' * 40), (1, False, 'short')]:
            payload = self.build()
            payload['evaluation']['looks'] = looks
            payload['evaluation']['evaluated_at_commit'] = commit
            payload['contaminated'] = contaminated
            result = baselines.assess_readiness(baselines.publish(payload, self.directory), self.directory)
            self.assertFalse(result['eligible_for_forward_bands'])
            self.assertEqual(len(result['blockers']), 5)

    def test_readiness_never_trusts_claimed_certification(self):
        payload = self.build()
        payload['forward_basis_compatible'] = True
        payload['inputs']['missingness_certified'] = True
        payload['inputs_sha256'] = baselines.digest(payload['inputs'])
        ref = baselines.publish(payload, self.directory)
        self.assertEqual(len(baselines.assess_readiness(ref, self.directory)['blockers']), 4)
        payload['calendar']['complete_market_calendar'] = True
        content = baselines.canonical(payload)
        sha = hashlib.sha256(content).hexdigest()
        (self.directory / f'{sha}.json').write_bytes(content)
        ref = {'status': 'available', 'sha256': sha, 'path': f'baselines/{sha}.json'}
        result = baselines.assess_readiness(ref, self.directory)
        self.assertEqual(result['artifact_status'], 'invalid')
        self.assertEqual(result['blockers'][0]['code'], 'artifact_validation_failed')

    def test_readiness_missing_legacy_and_corrupt_references_fail_closed(self):
        missing = baselines.assess_readiness(None, self.directory)
        self.assertEqual(missing['artifact_status'], 'unavailable')
        self.assertEqual(missing['blockers'][0]['detail'], 'legacy_missing_baseline')
        self.assertEqual(len(missing['unassessed']), 5)
        ref = baselines.publish(self.build(), self.directory)
        self.assertEqual(baselines.assess_readiness(
            ref, self.directory, source_hashes={'prices/close': 'c' * 64})['artifact_status'], 'invalid')
        (self.directory / f"{ref['sha256']}.json").write_bytes(b'corrupted')
        for invalid in [ref, {'status': 'available', 'sha256': '../bad'}, [], 'not a reference']:
            with self.subTest(reference=invalid):
                self.assertFalse(baselines.assess_readiness(invalid, self.directory)['eligible_for_forward_bands'])
