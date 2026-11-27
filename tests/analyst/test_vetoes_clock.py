"""Synthetic #436 clock regression and bounded equivalence checks; no research/account data.

The reference scorer below freezes the pre-change clock/arithmetic at develop 0aa5328.
Equivalence means the same supplied path, not an audit of historical provider bars.
"""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from hypothesis import HealthCheck, assume, given, settings, strategies as st

from lab.analyst import vetoes
from lab.calendars.nyse import EARLY_CLOSES, HOLIDAYS

NY = ZoneInfo('America/New_York')
DAY = timedelta(days=1)
COMMIT = 'synthetic-clock96'
OLD_CRYPTO_BAR_CLOCK = {'calendar': 'utc', 'stamp': "bar open, 00:00:00Z of the bar's UTC date",
                        'completes_at': 'the next 00:00:00Z', 'forming_bar': 'never scored',
                        'sources': 'Binance 1d klines (open time), Alpaca v1beta3 crypto 1Day (t); lab.data indexes by that date'}
BOUNDED = settings(max_examples=100, derandomize=True, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])


def record(vid='synthetic-clock', at='2026-09-28T10:00:00-04:00', side='long', horizon=5, symbol='AAPL'):
    return {'schema': 1, 'type': 'veto', 'veto_id': vid, 'symbol': symbol, 'side': side,
            'decided_at': at, 'recorded_at': at, 'post_at': at, 'reason_code': 'analyst_veto',
            'reference': {'price': 100.0, 'as_of': at}, 'horizon_sessions': horizon,
            'stop_pct': None, 'target_pct': None,
            'cost_model': {'class': 'stock', 'per_side_bps': 25.0, 'borrow_annual': 0.03}}


def old_score(rec, closes, now, cal='nyse'):
    """Frozen pre-#436 algorithm for generated, finite, positive synthetic inputs."""
    def completes(day):
        return datetime.combine(day + DAY, time(), timezone.utc) if cal == 'utc' else datetime.combine(day, time(16), NY)
    entry = rec['reference']['price']
    start = datetime.fromisoformat(rec['reference']['as_of'])
    sign = 1 if rec['side'] == 'long' else -1
    horizon = rec['horizon_sessions']
    path = [(d, float(c)) for d, c in closes if start < completes(d) <= now]
    for n, (day, price) in enumerate(path[:horizon], 1):
        move = sign * (price / entry - 1) * 100
        if rec['stop_pct'] is not None and move <= -rec['stop_pct']:
            reason = 'stop'
        elif rec['target_pct'] is not None and move >= rec['target_pct']:
            reason = 'target'
        elif n == horizon:
            reason = 'horizon'
        else:
            continue
        end = completes(day)
        cm = rec['cost_model']
        gross = sign * (price / entry - 1)
        costs = (entry + price) * cm['per_side_bps'] / 1e4 / entry
        if sign < 0:
            costs += cm['borrow_annual'] * max(0.0, (end - start).total_seconds() / 86400) / 365
        net = gross - costs
        ex = {'reason': reason, 'date': day.isoformat(), 'price': round(price, 4), 'sessions': n}
        version = {}
        if cal == 'utc':
            ex['closed_at'] = end.isoformat()
            version = {'scorer_version': 'veto-score-2', 'bar_clock': dict(OLD_CRYPTO_BAR_CLOCK)}
        return {'schema': 1, 'type': 'score', 'veto_id': rec['veto_id'], 'scored_at': now.isoformat(timespec='seconds'),
                'code_commit': COMMIT, 'basis': vetoes.BASIS, **version, 'status': 'scored', 'exit': ex,
                'gross_return_pct': round(gross * 100, 3), 'costs_pct': round(costs * 100, 3),
                'return_pct': round(net * 100, 3), 'would_have_lost': net < 0, 'path_source': vetoes.PATH_SOURCE}
    return None


def without_nyse_metadata(score):
    result = deepcopy(score)
    if result is not None:
        result.pop('scorer_version')
        result.pop('bar_clock')
        result['exit'].pop('closed_at')
    return result


def next_session(day):
    day += DAY
    while day.weekday() >= 5 or day.isoformat() in HOLIDAYS:
        day += DAY
    return day


class ClockRepair(unittest.TestCase):
    def setUp(self):
        # Calendar routing and git provenance are not part of these tests; never import lab.data.loaders.
        for p in (patch.object(vetoes, 'calendar_of', side_effect=lambda r: 'utc' if '/' in r.get('symbol', '') else 'nyse'),
                  patch.object(vetoes, '_commit', return_value=COMMIT)):
            p.start()
            self.addCleanup(p.stop)

    def test_every_early_close_has_one_strict_reference_and_completion_boundary(self):
        for label in EARLY_CLOSES:
            with self.subTest(day=label):
                day = date.fromisoformat(label)
                close = datetime.combine(day, time(13), NY)
                following = next_session(day)
                rec = record(at=(close - timedelta(microseconds=1)).isoformat(), horizon=1)
                self.assertEqual(vetoes.bar_close_time('nyse', day), close)
                self.assertEqual(vetoes.effective_session(rec), ('nyse', day))
                self.assertIsNone(vetoes.score(rec, [(day, 100.0)], close - timedelta(microseconds=1)))
                scored = vetoes.score(rec, [(day, 100.0)], close)
                self.assertEqual(scored['exit']['closed_at'], close.isoformat())
                self.assertEqual(scored['scorer_version'], vetoes.NYSE_SCORER_VERSION)
                for at in (close, close + timedelta(hours=1)):
                    after = record(at=at.isoformat(), horizon=1)
                    self.assertEqual(vetoes.effective_session(after), ('nyse', following))
                    self.assertIsNone(vetoes.score(after, [(day, 50.0)], close + timedelta(hours=4)))
                    out = vetoes.score(after, [(day, 50.0), (following, 100.0)],
                                       datetime.combine(following, time(16), NY))
                    self.assertEqual((out['exit']['date'], out['exit']['sessions']), (following.isoformat(), 1))

    def test_half_day_reference_removes_the_false_second_nonoverlapping_window(self):
        a = record('after-half-day', '2026-11-27T14:00:00-05:00')
        b = record('next-week', '2026-12-04T11:00:00-05:00')
        old = vetoes.clustered([(('nyse', date(2026, 11, 27)), -1.0, True),
                                (('nyse', date(2026, 12, 4)), 1.0, False)])
        corrected = vetoes.clustered([(vetoes.effective_session(a), -1.0, True),
                                      (vetoes.effective_session(b), 1.0, False)])
        self.assertEqual((old['non_overlapping_windows'], old['status']), (2, 'ok'))
        self.assertEqual((corrected['non_overlapping_windows'], corrected['status']), (1, 'insufficient'))
        self.assertIsNone(corrected['mean_return_ci95'])

    def test_regular_closes_keep_dst_and_exact_close_rules(self):
        for day, utc_hour in ((date(2026, 3, 6), 21), (date(2026, 3, 9), 20),
                              (date(2026, 10, 30), 20), (date(2026, 11, 2), 21)):
            close = datetime.combine(day, time(utc_hour), timezone.utc)
            self.assertEqual(vetoes.bar_close_time('nyse', day), close)
            self.assertEqual(vetoes.effective_session(record(at=close.isoformat())), ('nyse', next_session(day)))

    def test_unknown_needed_calendar_stays_pending_and_does_not_append(self):
        from lab.desk import evidence
        rec = record(at='2027-12-31T10:00:00-05:00')
        bars = [(date(2027, 12, 31), 100.0), (date(2028, 1, 3), 100.0)]
        now = datetime(2028, 1, 10, tzinfo=timezone.utc)
        self.assertIsNone(vetoes.score(rec, bars, now))
        self.assertIsNone(vetoes.bar_close_time('nyse', date(2028, 1, 3)))
        self.assertIsNone(vetoes.effective_session(record(at='2027-12-31T16:00:00-05:00')))
        self.assertIsNone(vetoes.effective_session(record(at='2028-01-03T10:00:00-05:00')))
        class Bars:
            index = [d for d, _ in bars]
            def __getitem__(self, key):
                return [v for _, v in bars]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vetoes._append(root / vetoes.FILE, [rec])
            (root / vetoes.SCORES).write_bytes(b'')
            original = (root / vetoes.SCORES).read_bytes()
            out = vetoes.score_due(root, None, lambda symbol: Bars(), now)
            self.assertEqual((out['scored'], out['pending']), (0, 1))
            state, src = evidence.veto_state(root)
            answer = evidence.veto(rec['veto_id'], state=state, src=src, now=now)
            fact = next(f for f in answer['facts'] if f['label'] == 'Hypothetical net return %')
            self.assertEqual(answer['score_status'], 'pending')
            self.assertEqual(fact['meta']['reason'],
                             'awaiting supported completed closes, a required reference timestamp, or calendar availability')
            self.assertEqual((root / vetoes.SCORES).read_bytes(), original)

    def test_completed_exit_ignores_irrelevant_future_unknown_dates(self):
        for reason in ('horizon', 'stop', 'target'):
            rec = record(at='2027-12-31T10:00:00-05:00', horizon=1 if reason == 'horizon' else 5)
            rec['stop_pct'], rec['target_pct'] = 5, 5
            price = {'horizon': 100.0, 'stop': 90.0, 'target': 110.0}[reason]
            out = vetoes.score(rec, [(date(2027, 12, 31), price), (date(2028, 1, 3), 1.0)],
                               datetime(2028, 1, 10, tzinfo=timezone.utc))
            self.assertEqual((out['exit']['reason'], out['exit']['date']), (reason, '2027-12-31'))

    def test_unknown_contributor_cannot_be_discarded_for_known_subset_inference(self):
        rows = [(('nyse', date(2026, 9, 1)), -1.0, True),
                (('nyse', date(2026, 9, 9)), -2.0, True), (None, -3.0, True)]
        out = vetoes.clustered(rows)
        self.assertEqual((out['status'], out['n_ideas']), ('unavailable', 3))
        for key in ('n_dates', 'non_overlapping_windows', 'mean_return_pct', 'mean_return_ci95', 'hit_rate_ci95'):
            self.assertIsNone(out[key], key)
        recs = {str(i): record(str(i), f'2026-09-{1 + i * 8:02d}T10:00:00-04:00') for i in range(3)}
        recs['2']['reference'].pop('as_of')
        recs['2'].pop('recorded_at')  # decided_at must not substitute for the scoring reference.
        scores = [{'status': 'scored', 'veto_id': str(i), 'scorer_version': vetoes.NYSE_SCORER_VERSION,
                   'return_pct': -1.0, 'would_have_lost': True} for i in range(3)]
        stats = vetoes.stats(scores, recs)
        self.assertEqual(stats['clustered']['status'], 'unavailable')
        self.assertEqual(stats['clustered_by_calendar']['nyse']['status'], 'unavailable')

    @BOUNDED
    @given(st.dates(min_value=date(2025, 1, 3), max_value=date(2027, 12, 1)),
           st.sampled_from(['long', 'short']), st.integers(0, 86399), st.integers(1, 6),
           st.lists(st.integers(70, 130), min_size=3, max_size=12),
           st.sampled_from([None, 3.0, 12.0]), st.sampled_from([None, 4.0, 15.0]),
           st.integers(0, 80), st.integers(0, 10))
    def test_same_path_old_and_new_nyse_scores_match_without_early_closes(
            self, first, side, seconds, horizon, prices, stop, target, bps, borrow):
        start = datetime.combine(first, time(), NY) + timedelta(seconds=seconds)
        path = [(first + (i - 2) * DAY, float(p)) for i, p in enumerate(prices)]
        assume(not any((first + i * DAY).isoformat() in EARLY_CLOSES for i in range(-2, len(prices))))
        now = datetime.combine(path[-1][0] + DAY, time(17), NY)
        rec = record(at=start.isoformat(), side=side, horizon=horizon)
        rec['stop_pct'], rec['target_pct'] = stop, target
        rec['cost_model'].update(per_side_bps=float(bps), borrow_annual=borrow / 100)
        expected = old_score(rec, path, now)
        self.assertEqual(without_nyse_metadata(vetoes.score(rec, path, now)), expected)
        if expected is not None:
            provenance = vetoes.score_provenance(rec, expected)
            self.assertEqual(provenance['status'], 'carried')
            self.assertEqual(provenance['carry']['compatible_scorer_version'], vetoes.NYSE_SCORER_VERSION)

    @BOUNDED
    @given(st.dates(min_value=date(2025, 1, 3), max_value=date(2027, 12, 1)),
           st.sampled_from(['long', 'short']), st.integers(0, 86399), st.integers(1, 6),
           st.lists(st.integers(70, 130), min_size=3, max_size=12))
    def test_crypto_scored_bytes_are_unchanged(self, first, side, seconds, horizon, prices):
        start = datetime.combine(first, time(), timezone.utc) + timedelta(seconds=seconds)
        rec = record(at=start.isoformat(), side=side, horizon=horizon, symbol='BTC/USD')
        rec['stop_pct'], rec['target_pct'] = 5.0, 9.0
        path = [(first + (i - 2) * DAY, float(p)) for i, p in enumerate(prices)]
        now = datetime.combine(path[-1][0] + DAY, time(), timezone.utc)
        self.assertEqual(json.dumps(vetoes.score(rec, path, now), separators=(',', ':')),
                         json.dumps(old_score(rec, path, now, 'utc'), separators=(',', ':')))

    def test_only_proven_nyse_interval_is_carried(self):
        rec = record()
        path = [(date(2026, 9, 28) + i * DAY, 100.0) for i in range(5)]
        old = old_score(rec, path, datetime(2026, 10, 6, tzinfo=timezone.utc))
        original = deepcopy((rec, old))
        got = vetoes.score_provenance(rec, old)
        self.assertEqual((got['status'], got['included'], got['carried_from']),
                         ('carried', True, vetoes.NYSE_CARRIED_FROM))
        self.assertEqual(got['carry']['reference_at'], datetime.fromisoformat(rec['reference']['as_of']).isoformat())
        fallback = deepcopy(rec)
        fallback['reference'].pop('as_of')
        self.assertEqual(vetoes.score_provenance(fallback, old)['status'], 'carried')
        cases = []
        for field, value in (('scorer_version', 'unknown'), ('scorer_version', None),
                             ('scored_at', 'broken'), ('scored_at', '2026-09-28T00:00:00Z')):
            cases.append((rec, {**old, field: value}))
        for field, value in (('sessions', 0), ('sessions', True), ('sessions', 1.5), ('sessions', 6),
                             ('sessions', 4), ('price', 0), ('price', float('inf')), ('reason', 'unknown'), ('date', 'bad')):
            cases.append((rec, {**old, 'exit': {**old['exit'], field: value}}))
        for field, value in (('side', 'broken'), ('horizon_sessions', 0), ('horizon_sessions', True)):
            cases.append(({**rec, field: value}, old))
        cases += [({**rec, 'reference': {'price': 100}, 'recorded_at': None}, old),
                  ({**rec, 'reference': {**rec['reference'], 'price': 0}}, old),
                  ({**rec, 'reference': {**rec['reference'], 'as_of': '2024-09-28T10:00:00-04:00'}}, old),
                  ({**rec, 'reference': {**rec['reference'], 'as_of': '2025-07-02T10:00:00-04:00'}}, old)]
        for bad_rec, bad_score in cases:
            with self.subTest(record=bad_rec, score=bad_score):
                p = vetoes.score_provenance(bad_rec, bad_score)
                self.assertEqual((p['status'], p['included'], p['carried_from']), ('legacy', False, None))
        self.assertEqual((rec, old), original)

    def test_projection_and_retros_mark_carries_without_rewriting_raw_scores(self):
        from lab.analyst import retros
        from lab.desk import evidence
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        carried = record('carry')
        legacy = record('legacy', '2026-11-27T14:00:00-05:00')
        current = record('current', '2026-12-07T10:00:00-05:00')
        old_carry = old_score(carried, [(date(2026, 9, 28) + i * DAY, 100.0) for i in range(5)], now)
        old_legacy = old_score(legacy, [(date(2026, 11, 27) + i * DAY, 100.0) for i in range(5)], now)
        new = vetoes.score(current, [(date(2026, 12, 7) + i * DAY, 100.0) for i in range(5)], now)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vetoes._append(root / vetoes.FILE, [carried, legacy, current])
            vetoes._append(root / vetoes.SCORES, [old_carry, old_legacy, new])
            raw = (root / vetoes.SCORES).read_bytes()
            def no_fetch(symbol):
                self.fail('a historical score must never be rescored')
            self.assertEqual(vetoes.score_due(root, None, no_fetch, now)['scored'], 0)
            state, src = evidence.veto_state(root)
            for rec, expected in ((carried, 'carried'), (legacy, 'legacy'), (current, 'current')):
                answer = evidence.veto(rec['veto_id'], state=state, src=src, now=now)
                self.assertEqual(answer['score_provenance']['status'], expected)
                self.assertEqual(answer['score'], state['scores'][rec['veto_id']])
                self.assertEqual(answer['score_legacy'], expected == 'legacy')
            period, start, end = retros.period_of(now - DAY)
            retro = retros.build(state, None, period, start, end, now)
            self.assertEqual((retro['sample']['n'], retro['sample']['current'], retro['sample']['carried'],
                              retro['sample']['legacy_excluded']), (2, 1, 1, 1))
            self.assertEqual({e['score_provenance']['status'] for e in retro['evidence']}, {'carried', 'current'})
            self.assertEqual((root / vetoes.SCORES).read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
