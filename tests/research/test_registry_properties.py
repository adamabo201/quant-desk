"""Bounded synthetic trial-count properties (#297), not research evaluations.

Run only this module with ``python -m unittest tests.research.test_registry_properties -q``.
Install requirements.txt and requirements-test.txt in the test environment first;
a missing Hypothesis dependency is an error, never a skipped property.

No real trials, receipts, results or holdouts are read. Every distinct_trials call
gets fresh temporary RESULTS/TRIALS paths and a synthetic-only receipt allowlist.
The registry import itself checks Git provenance, but does not read trial rows.

Prospective grouping uses exact finite recorded values (#394), including tiny
numerical differences as trials. Count and retained-statistic multiset invariance
require an unchanged historical receipt skip mask: receipt batches intentionally
remain order-bound, and completing a batch can change its exclusions. More trials
alone do not imply a stricter DSR; #297's other invariant work remains open.
"""
from copy import deepcopy
from collections import Counter
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.research import registry


# No wall-clock limits: a per-example deadline or the too_slow health check fails a correct property on a loaded
# machine or a shared CI runner (345 ms > 200 ms deadline; 2 inputs in 1.26 s). derandomize + max_examples bound the work.
BOUNDED = settings(derandomize=True, max_examples=200, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
# experiment, config, window start, window end, data hash, code hash
IDENTITY = st.tuples(*(st.integers(0, 3) for _ in range(6)))
PROVENANCE = ('at', 'run', 'numpy', 'python', 'pandas', 'note')
LABEL = 'synthetic_control'
ALLOWLIST = {LABEL: {
    'receipt': 'synthetic-receipt.json', 'section': 'synthetic_rows',
    'reproduction_sha256': 'reproduction_hash', 'original_sha256': 'original_hash',
    'provenance': PROVENANCE,
}}
FINITE_NUMBER = st.one_of(
    st.integers(-(10 ** 20), 10 ** 20),
    st.floats(allow_nan=False, allow_infinity=False),
    st.sampled_from([0, -0.0, 1, 1.0, .75e-9, 1.5e-9, 1e-12]),
)
EXACT_STATISTICS = st.fixed_dictionaries(
    {'sharpe': st.one_of(FINITE_NUMBER, st.booleans(), st.none()),
     'sr_per_period': FINITE_NUMBER},
    optional={'calmar': st.one_of(FINITE_NUMBER, st.booleans(), st.none())},
)
COMBINATION = st.tuples(IDENTITY, EXACT_STATISTICS)


def synthetic_row(identity, ordinal=0):
    experiment, config, start, end, data_hash, code_hash = identity
    return {
        'experiment': f'synthetic-exp-{experiment}',
        'config': {'lookback': 8 + config, 'band': config / 128},
        'start': f'2020-{1 + start:02d}-01', 'end': f'2020-{9 + end:02d}-28',
        'data_fingerprint': f'sha256:{data_hash:064x}', 'code_commit': f'{code_hash:040x}',
        'at': f'2026-01-01T00:00:{ordinal:02d}Z',
        'days': 128, 'sharpe': 0.5, 'max_dd': -0.25, 'sr_per_period': 0.0625,
        'sortino': None, 'synthetic_flag': False,
    }


@st.composite
def histories(draw, min_size=0):
    identities = draw(st.lists(IDENTITY, min_size=min_size, max_size=8, unique=True))
    if not identities:
        return [], []
    indices = list(range(len(identities))) + draw(st.lists(
        st.integers(0, len(identities) - 1), max_size=8))
    indices = draw(st.permutations(indices))
    keys = [identities[i] for i in indices]
    return [synthetic_row(key, i) for i, key in enumerate(keys)], keys


def first_rows(rows, keys):
    """Independent oracle: generated exact identity labels, not registry helpers."""
    first = {}
    for key, row in zip(keys, rows):
        first.setdefault(key, row)
    return list(first.values())


def exact_key(identity, statistics):
    """Independent oracle: tagged rationals, not production equality/helpers."""
    def token(value):
        if value is None:
            return ('null',)
        if isinstance(value, bool):
            return ('bool', value)
        return ('number', Fraction(value))
    return identity, tuple((key, token(value)) for key, value in sorted(statistics.items()))


@st.composite
def statistic_histories(draw):
    combinations = draw(st.lists(COMBINATION, min_size=1, max_size=6))
    indices = list(range(len(combinations))) + draw(st.lists(
        st.integers(0, len(combinations) - 1), max_size=6))
    indices = draw(st.permutations(indices))
    rows, keys = [], []
    for i, index in enumerate(indices):
        identity, statistics = combinations[index]
        rows.append(dict(synthetic_row(identity, i), **statistics))
        keys.append(exact_key(identity, statistics))
    return rows, keys


def receipt_hash(rows):
    """Independently encode the documented receipt wire format, preserving order."""
    payload = [{key: value for key, value in row.items() if key not in PROVENANCE}
               for row in rows]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def receipt_for(twins, controls):
    return {'synthetic_rows': {twins[0]['experiment']: {
        'configs': len(controls), 'original_hash': receipt_hash(twins),
        'reproduction_hash': receipt_hash(controls),
    }}}


@st.composite
def receipt_batches(draw):
    identity = draw(IDENTITY)
    # Unique configs keep reversed batches observably different after provenance removal.
    configs = draw(st.lists(st.integers(0, 31), min_size=2, max_size=8, unique=True))
    originals = []
    for i, config in enumerate(configs):
        key = (identity[0], config, *identity[2:])
        row = synthetic_row(key, i)
        del row['data_fingerprint'], row['code_commit']
        originals.append(row)
    order = draw(st.permutations(range(len(originals))))
    twins = [originals[i] for i in order]
    controls = [dict(deepcopy(row), at=f'2026-01-02T00:00:{i:02d}Z', run=LABEL,
                     numpy='synthetic-numpy', python='synthetic-python',
                     pandas='synthetic-pandas', note='synthetic receipt control')
                for i, row in enumerate(twins)]
    return originals, controls, receipt_for(twins, controls)


class RegistryProperties(unittest.TestCase):
    def counted(self, rows, receipt=None):
        """Reset isolation on EVERY call, including each generated example and fault."""
        before = deepcopy(rows)
        with tempfile.TemporaryDirectory(prefix='registry-properties-') as directory:
            results = Path(directory)
            trials = results / 'never-created-trials.jsonl'
            if receipt is not None:
                (results / 'synthetic-receipt.json').write_text(
                    json.dumps(receipt), encoding='utf-8')
            with (patch.object(registry, 'RESULTS', results),
                  patch.object(registry, 'TRIALS', trials),
                  patch.object(registry, 'EVIDENCED_REPRODUCTIONS', deepcopy(ALLOWLIST))):
                actual = registry.distinct_trials(rows)
            self.assertFalse(trials.exists())
        self.assertEqual(rows, before, 'Counting must not mutate the input history')
        return actual

    @BOUNDED
    @given(history=histories(), data=st.data())
    def test_exact_identity_shuffle_and_duplicates_preserve_first_rows(self, history, data):
        rows, keys = history
        expected = first_rows(rows, keys)
        self.assertEqual(self.counted(rows), expected)
        order = data.draw(st.permutations(range(len(rows))))
        shuffled, shuffled_keys = [rows[i] for i in order], [keys[i] for i in order]
        actual = self.counted(shuffled)
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(actual, first_rows(shuffled, shuffled_keys))

    @BOUNDED
    @given(history=histories(min_size=1), copies=st.integers(1, 3), data=st.data(),
           missing=st.sampled_from([('data_fingerprint',), ('code_commit',),
                                   ('data_fingerprint', 'code_commit')]))
    def test_fingerprinted_and_fingerprintless_appends(self, history, copies, data, missing):
        rows, keys = history
        duplicate = deepcopy(data.draw(st.sampled_from(rows)))
        duplicate['at'] = '2026-01-03T00:00:00Z'
        duplicate['config'] = dict(reversed(list(duplicate['config'].items())))
        self.assertEqual(self.counted(rows + [duplicate]), first_rows(rows, keys))

        legacy = deepcopy(data.draw(st.sampled_from(rows)))
        for field in missing:
            del legacy[field]
        additions = [dict(deepcopy(legacy), at=f'2026-01-03T00:00:{i:02d}Z')
                     for i in range(copies)]
        self.assertEqual(self.counted(rows + additions), first_rows(rows, keys) + additions)

    @BOUNDED
    @given(history=histories(min_size=1), dimension=st.integers(0, 5),
           step=st.integers(1, 3), data=st.data())
    def test_changed_input_counts_only_when_identity_is_new(self, history, dimension, step, data):
        rows, keys = history
        changed = list(data.draw(st.sampled_from(keys)))
        changed[dimension] = (changed[dimension] + step) % 4
        changed = tuple(changed)
        addition = synthetic_row(changed, 30)
        expected = first_rows(rows, keys)
        if changed not in keys:
            expected.append(addition)
        self.assertEqual(self.counted(rows + [addition]), expected)
        repeated = dict(deepcopy(addition), at='2026-01-03T00:00:00Z')
        self.assertEqual(self.counted(rows + [addition, repeated]), expected)

    @BOUNDED
    @given(identity=IDENTITY, values=st.lists(st.integers(-8, 8), min_size=1,
                                            max_size=8, unique=True), data=st.data(),
           field=st.sampled_from(['sharpe', 'max_dd', 'sr_per_period']))
    def test_separated_finite_statistics_are_permutation_invariant(self, identity, values, data, field):
        # Exact binary fractions remain a known-label control for the broader oracle below.
        labels = values + data.draw(st.lists(st.sampled_from(values), max_size=8))
        labels = data.draw(st.permutations(labels))
        rows = [dict(synthetic_row(identity, i), **{field: value / 8})
                for i, value in enumerate(labels)]
        actual = self.counted(rows)
        self.assertEqual(len(actual), len(values))
        self.assertEqual(actual, first_rows(rows, labels))

    @BOUNDED
    @given(history=statistic_histories(), addition=COMBINATION, data=st.data())
    def test_exact_statistics_match_rational_oracle_and_append_monotonically(self, history, addition, data):
        rows, keys = history
        expected = first_rows(rows, keys)
        self.assertEqual(self.counted(rows), expected)
        order = data.draw(st.permutations(range(len(rows))))
        shuffled, shuffled_keys = [rows[i] for i in order], [keys[i] for i in order]
        actual = self.counted(shuffled)
        self.assertEqual(actual, first_rows(shuffled, shuffled_keys))
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(Counter(row['sr_per_period'] for row in actual),
                         Counter(row['sr_per_period'] for row in expected))

        identity, statistics = addition
        new_row = dict(synthetic_row(identity, 30), **statistics)
        new_key = exact_key(identity, statistics)
        extended = self.counted(rows + [new_row])
        self.assertEqual(extended, first_rows(rows + [new_row], keys + [new_key]))
        self.assertEqual(len(extended), len(expected) + int(new_key not in keys))
        duplicate = dict(reversed(list(deepcopy(data.draw(st.sampled_from(extended))).items())))
        duplicate['at'] = '2026-01-03T00:00:00Z'
        self.assertEqual(self.counted(rows + [new_row, duplicate]), extended)

    @BOUNDED
    @given(batch=receipt_batches())
    def test_receipt_skip_requires_all_bindings(self, batch):
        originals, controls, receipt = batch
        rows = originals + controls
        self.assertEqual(self.counted(rows, receipt), originals)
        self.assertEqual(self.counted(rows), rows, 'Missing receipt must count every row')
        for field in ('configs', 'original_hash', 'reproduction_hash'):
            invalid = deepcopy(receipt)
            entry = invalid['synthetic_rows'][originals[0]['experiment']]
            if field == 'configs':
                entry[field] += 1
            else:
                value = entry[field]
                entry[field] = ('1' if value[0] != '1' else '0') + value[1:]
            self.assertEqual(self.counted(rows, invalid), rows, field)

        unlisted = [dict(row, run='synthetic_unlisted') for row in controls]
        self.assertEqual(self.counted(originals + unlisted, receipt), originals + unlisted)
        labelled_twins = [dict(row, run='synthetic_not_an_original') for row in originals]
        self.assertEqual(self.counted(labelled_twins + controls, receipt), labelled_twins + controls)

        changed = deepcopy(controls)
        changed[0]['sharpe'] += 1
        invalid = deepcopy(receipt)
        invalid['synthetic_rows'][originals[0]['experiment']]['reproduction_hash'] = receipt_hash(changed)
        self.assertEqual(self.counted(originals + changed, invalid), originals + changed,
                         'Matching receipt hashes do not replace an exact earlier twin')
        self.assertEqual(self.counted(controls + originals, receipt), controls + originals,
                         'A later original is not evidence of an earlier trial')
        reordered = [controls[1], controls[0], *controls[2:]]
        self.assertEqual(self.counted(originals + reordered, receipt), originals + reordered,
                         'A receipt binds batch order as well as row membership')
        partial = originals + controls[:-1]
        self.assertEqual(self.counted(partial, receipt), partial,
                         'An incomplete batch must not activate any receipt exclusions')
        completed = self.counted(partial + [controls[-1]], receipt)
        self.assertEqual(completed, originals)
        self.assertLess(len(completed), len(partial),
                        'Completing an ordered receipt can lower counts; prospective monotonicity is scoped')


if __name__ == '__main__':
    unittest.main()
