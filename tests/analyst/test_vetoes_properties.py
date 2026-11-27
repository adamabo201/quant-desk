"""Bounded synthetic veto calendar/inference properties for #297.

Run ``python -m unittest tests.analyst.test_vetoes_properties -q``. The tests package
installs the existing network and filesystem guards. No data loader, account,
recorded result, trial or holdout is used; a missing Hypothesis is an error.

NYSE counting uses the published HOLIDAYS table with an independent enumeration,
not vetoes' calendar helpers. Early-close dates still count as sessions. Noon
references deliberately avoid asserting the scorer's disputed intraday close
time on those dates; these properties do not certify early-close scoring.
"""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from itertools import combinations
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from hypothesis import HealthCheck, example, given, settings, strategies as st

from lab.analyst import vetoes
from lab.calendars.nyse import FIRST_YEAR, HOLIDAYS, LAST_YEAR


BOUNDED = settings(derandomize=True, max_examples=100, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
NY = ZoneInfo('America/New_York')
DAY = timedelta(days=1)
FIRST = date(FIRST_YEAR, 1, 1)
LAST = date(LAST_YEAR, 12, 31)
# Independent ordinal calendar: holidays remove sessions; early closes do not.
NYSE_SESSIONS = tuple(FIRST + k * DAY for k in range((LAST - FIRST).days + 1)
                      if (FIRST + k * DAY).weekday() < 5
                      and (FIRST + k * DAY).isoformat() not in HOLIDAYS)
NYSE_ORDINAL = {d: i for i, d in enumerate(NYSE_SESSIONS)}
DATES = st.dates(min_value=date(2025, 1, 1), max_value=date(2027, 12, 1))


def maximum_disjoint(starts, horizon):
    """Exhaust every subset (at most 2**8), independently of a greedy choice."""
    unique = sorted(set(starts))
    for size in range(len(unique), -1, -1):
        for chosen in combinations(unique, size):
            windows = [set(range(s, s + horizon)) for s in chosen]
            if all(a.isdisjoint(b) for a, b in combinations(windows, 2)):
                return size
    raise AssertionError('the empty collection always fits')


def crypto_record(vid, day):
    stamp = datetime.combine(day, time(12), timezone.utc).isoformat()
    return {'schema': 1, 'type': 'veto', 'veto_id': vid, 'symbol': 'BTC/USD', 'side': 'long',
            'reference': {'price': 100.0, 'as_of': stamp}, 'recorded_at': stamp,
            'reason_code': 'analyst_veto', 'stop_pct': None, 'target_pct': None,
            'horizon_sessions': 5,
            'cost_model': {'class': 'crypto', 'per_side_bps': 25.0, 'borrow_annual': 0.0}}


def crypto_score(vid, value, version=vetoes.SCORER_VERSION):
    score = {'schema': 1, 'type': 'score', 'veto_id': vid, 'status': 'scored',
             'return_pct': value, 'would_have_lost': value < 0}
    if version is not None:
        score['scorer_version'] = version
    return score


def current_evidence(stats):
    """Only the explicitly separate legacy counters may change on injection."""
    out = deepcopy(stats)
    out.pop('legacy')
    out['clustered'].pop('legacy_excluded')
    return out


@st.composite
def window_inputs(draw):
    starts = draw(st.lists(st.integers(-30, 30), max_size=8, unique=True))
    horizon = draw(st.integers(1, 8))
    copies = starts + draw(st.lists(st.sampled_from(starts), max_size=8)) if starts else []
    shuffled = draw(st.permutations(copies))
    return starts, shuffled, horizon, draw(st.integers(-1000, 1000))


class VetoCalendarProperties(unittest.TestCase):
    @BOUNDED
    @given(window_inputs())
    @example(([0, 4, 5], [5, 0, 4, 5], 5, -17))
    def test_maximum_windows_matches_exhaustive_subsets(self, inputs):
        starts, shuffled, horizon, shift = inputs
        expected = maximum_disjoint(starts, horizon)
        self.assertLessEqual(expected, len(set(starts)))
        self.assertEqual(vetoes.non_overlapping_windows(starts, horizon), expected)
        self.assertEqual(vetoes.non_overlapping_windows(shuffled, horizon), expected)
        self.assertEqual(vetoes.non_overlapping_windows([s + shift for s in shuffled], horizon), expected)

    @BOUNDED
    @given(st.lists(st.integers(0, 40), max_size=8, unique=True), st.integers(1, 8), st.integers(1, 4))
    @example([0, 1, 2, 3, 4, 5], 5, 3)
    def test_utc_cluster_windows_count_dates_not_duplicate_ideas(self, offsets, horizon, copies):
        # Every UTC date, including weekends and NYSE holidays, is a session.
        first = date(2026, 1, 16)
        rows = [(('utc', first + n * DAY), float(n % 3 - 1), bool(n % 2)) for n in offsets]
        original = deepcopy(rows)
        result = vetoes.clustered(rows, horizon)
        repeated = vetoes.clustered(list(reversed(rows)) * copies, horizon)
        expected = maximum_disjoint(offsets, horizon)
        for got in (result, repeated):
            self.assertEqual(got['n_dates'], len(offsets))
            self.assertEqual(got['non_overlapping_windows'], expected)
            self.assertEqual(got['n_independent_windows'], expected)
            self.assertLessEqual(got['non_overlapping_windows'], got['n_dates'])
            self.assertLessEqual(got['n_dates'], got['n_ideas'])
        self.assertEqual(repeated['n_ideas'], len(offsets) * copies)
        self.assertEqual(rows, original)

    @BOUNDED
    @given(DATES, st.integers(0, 25))
    @example(date(2026, 1, 16), 7)  # MLK closure: seven calendar days are four sessions.
    @example(date(2025, 7, 2), 6)   # July 3 early close is a session; July 4 is not.
    @example(date(2027, 11, 24), 5)  # Thanksgiving followed by an early close.
    @example(date(2026, 3, 6), 7)   # Spring DST weekend adds no session.
    @example(date(2026, 10, 30), 7)  # Autumn DST weekend adds no session.
    def test_nyse_gaps_match_enumerated_exchange_sessions(self, first, span):
        last = first + span * DAY
        dates = [d for d in NYSE_SESSIONS if first <= d <= last]
        # Check closed endpoints too: an unknown/non-session index is not zero.
        for endpoint in (first, last):
            self.assertEqual(vetoes.session_index('nyse', endpoint), NYSE_ORDINAL.get(endpoint))
        if not dates:
            return
        indexes = [NYSE_ORDINAL[d] for d in dates]
        # A contiguous run of N real sessions has ceil(N / 5) disjoint five-session windows.
        expected = (len(dates) + 4) // 5
        rows = [(('nyse', d), 1.0, False) for d in dates]
        result = vetoes.clustered(rows)
        self.assertEqual(result['non_overlapping_windows'], expected)
        self.assertLessEqual(result['non_overlapping_windows'], result['n_dates'])
        self.assertEqual(vetoes.session_index('nyse', dates[-1]) - vetoes.session_index('nyse', dates[0]),
                         indexes[-1] - indexes[0])

    @BOUNDED
    @given(DATES)
    @example(date(2026, 1, 19))
    @example(date(2025, 1, 9))   # Carter closure, not a regular annual holiday.
    @example(date(2025, 7, 3))  # Noon is before this early close.
    @example(date(2026, 11, 27))
    @example(date(2026, 3, 8))
    @example(date(2026, 11, 1))
    def test_nyse_noon_reference_maps_to_first_open_session(self, day):
        expected = next(d for d in NYSE_SESSIONS if d >= day)
        stamp = datetime.combine(day, time(12), NY).astimezone(timezone.utc).isoformat()
        record = {'symbol': 'AAPL', 'reference': {'as_of': stamp}}
        before = deepcopy(record)
        # Routing is not under test; prevent calendar_of from importing lab.data.loaders.
        with patch.object(vetoes, 'calendar_of', return_value='nyse'):
            self.assertEqual(vetoes.effective_session(record), ('nyse', expected))
        self.assertEqual(record, before)

    @BOUNDED
    @given(DATES, st.integers(1, 8), st.integers(1, 999999), st.integers(0, 86399))
    @example(date(2026, 3, 8), 1, 1, 0)
    @example(date(2026, 11, 1), 5, 1, 86399)
    @example(date(2026, 1, 17), 1, 999999, 43200)
    def test_crypto_horizon_enters_only_at_utc_bar_completion(self, first, horizon, micros, reference_seconds):
        record = crypto_record('synthetic-boundary', first)
        reference = datetime.combine(first, time(), timezone.utc) + timedelta(seconds=reference_seconds)
        record['reference']['as_of'] = reference.isoformat()
        record['recorded_at'] = reference.isoformat()
        record['horizon_sessions'] = horizon
        final = first + (horizon - 1) * DAY
        completes = datetime.combine(final + DAY, time(), timezone.utc)
        # The previous bar completed at/before the reference and must not count.
        # Future bars are also present; neither call may consume them.
        bars = [(first - DAY, 50.0)] + [
            (first + k * DAY, 100.0 if k < horizon else 1.0) for k in range(horizon + 2)]
        original = deepcopy((record, bars))
        with patch.object(vetoes, '_commit', return_value='synthetic-property'):
            self.assertIsNone(vetoes.score(record, bars, completes - timedelta(microseconds=micros)))
            result = vetoes.score(record, bars, completes)
        self.assertEqual(result['status'], 'scored')
        self.assertEqual(result['exit'], {'reason': 'horizon', 'date': final.isoformat(), 'price': 100.0,
                                          'sessions': horizon, 'closed_at': completes.isoformat()})
        self.assertEqual(result['scorer_version'], vetoes.SCORER_VERSION)
        self.assertEqual((record, bars), original)

    @BOUNDED
    @given(st.lists(st.tuples(st.integers(0, 40), st.integers(-80, 80)), min_size=1, max_size=8),
           st.lists(st.tuples(st.integers(0, 40), st.integers(-800, 800),
                             st.sampled_from([None, 'veto-score-1', 'unrecognized-future'])),
                    min_size=1, max_size=8))
    def test_legacy_injection_cannot_change_versioned_evidence(self, current, legacy):
        records, scores, old_scores = {}, [], []
        first = date(2026, 1, 1)
        for i, (offset, value) in enumerate(current):
            vid = f'current-{i}'
            records[vid] = crypto_record(vid, first + offset * DAY)
            scores.append(crypto_score(vid, value / 8))
        for i, (offset, value, version) in enumerate(legacy):
            vid = f'legacy-{i}'
            records[vid] = crypto_record(vid, first + offset * DAY)
            old_scores.append(crypto_score(vid, value / 8, version))
        original = deepcopy((records, scores, old_scores))
        baseline = vetoes.stats(scores, records)
        mixed = vetoes.stats(old_scores + scores, records)
        self.assertEqual(current_evidence(mixed), current_evidence(baseline))
        self.assertEqual(mixed['legacy']['n'], len(old_scores))
        self.assertEqual(mixed['clustered']['legacy_excluded'], len(old_scores))
        self.assertFalse(mixed['legacy']['included'])
        old_only = vetoes.stats(old_scores, records)
        self.assertEqual(old_only['n'], 0)
        self.assertEqual(old_only['clustered']['status'], 'unavailable')
        self.assertEqual(old_only['clustered']['reason'], vetoes.CRYPTO_LEGACY)
        self.assertIsNone(old_only['clustered']['n_dates'])
        self.assertIsNone(old_only['clustered']['non_overlapping_windows'])
        self.assertIsNone(old_only['clustered']['mean_return_ci95'])
        self.assertEqual(old_only['clustered_by_calendar'], {})
        self.assertEqual((records, scores, old_scores), original)

    @BOUNDED
    @given(st.sampled_from(['mixed', 'before', 'after']), st.integers(1, 8), st.integers(-100, 100))
    def test_unknown_session_counts_stay_unavailable(self, kind, copies, value):
        if kind == 'mixed':
            day = date(2026, 1, 20)
            rows = [(('nyse', day), float(value), value < 0), (('utc', day), 2.0, False)] * copies
        else:
            day = date(FIRST_YEAR - 1 if kind == 'before' else LAST_YEAR + 1, 6, 1)
            rows = [(('nyse', day + k * DAY), float(value), value < 0) for k in range(copies)]
        original = deepcopy(rows)
        result = vetoes.clustered(rows)
        self.assertEqual(result['status'], 'unavailable')
        self.assertTrue(result['reason'])
        for field in ('non_overlapping_windows', 'n_independent_windows', 'mean_return_ci95',
                      'hit_rate_ci95', 'mean_return_se', 'hit_rate_se', 't_crit'):
            self.assertIsNone(result[field], field)
        if kind == 'mixed':
            self.assertEqual(result['reason'], vetoes.MIXED_CALENDARS)
            self.assertIsNone(result['n_dates'])
            self.assertIsNone(result['mean_return_pct'])
            self.assertIsNone(result['hit_rate'])
        else:
            self.assertEqual(result['n_dates'], copies)
        self.assertEqual(rows, original)


if __name__ == '__main__':
    unittest.main()
