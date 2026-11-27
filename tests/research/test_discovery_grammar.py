"""The discovery grammar (lab/research/discovery/grammar.py, #615): determinism, unique ids, canonical forms and the manifest
refusals. Offline; nothing is written."""
import copy
import hashlib
import tomllib
import unittest
from collections import Counter

from lab.research import registry
from lab.research.discovery import grammar
from lab.research.discovery.grammar import Candidate, GrammarError, ManifestError
from lab.strategies.library import STRATEGIES

SPEC = tomllib.loads((registry.EXPERIMENTS / 'discovery-null-calibration.toml').read_text())['fixed']
EXAMPLE = ('rebalance(21,vol_target(0.10,direction(long_short,'
           'agree(2,3,[sma(150),tsmom(252),xsmom(126)]))))')


class Space(unittest.TestCase):
    def test_the_space_is_the_pre_registered_one(self):
        space = grammar.space()
        self.assertEqual(len(space), 7040)
        self.assertEqual(len(space), SPEC['grammar_space'])
        self.assertEqual(list(space), sorted(space))
        kinds = Counter(e.split('direction(')[1].split(',')[1].split('(')[0] for e in space)
        self.assertEqual(kinds, {'vote': 10 * 8, 'agree': 705 * 8, 'rank_avg': 165 * 8})
        self.assertEqual(sorted(grammar.PRIMITIVES), SPEC['primitives'])
        self.assertEqual(grammar.GRAMMAR_VERSION, SPEC['grammar'])

    def test_every_primitive_is_a_registered_strategy(self):
        for prim in grammar.PRIMITIVES.values():
            self.assertIn(prim.strategy, STRATEGIES)
            self.assertEqual(prim.kwargs()['rebalance'], 1)

    def test_ids_are_unique_sha256_of_the_canonical_string(self):
        space = grammar.space()
        ids = [grammar.candidate_id(e) for e in space]
        self.assertEqual(len(set(ids)), len(space))
        for e, i in zip(space[::701], ids[::701]):
            self.assertEqual(i, hashlib.sha256(e.encode('utf-8')).hexdigest())
            self.assertEqual(grammar.parse(e).id, i)

    def test_parse_round_trips_every_candidate(self):
        for e in grammar.space():
            self.assertEqual(grammar.parse(e).canonical, e)

    def test_one_set_of_primitives_has_one_canonical_form(self):
        a = Candidate.make('agree', ['xsmom(126)', 'tsmom(252)', 'sma(150)'], 2, 'long_short', 0.10, 21)
        b = Candidate.make('agree', ['sma(150)', 'xsmom(126)', 'tsmom(252)'], 2, 'long_short', 0.10, 21)
        self.assertEqual(a, b)
        self.assertEqual(a.canonical, EXAMPLE)
        self.assertIn(EXAMPLE, grammar.space())

    def test_non_canonical_or_unknown_expressions_are_refused(self):
        bad = [
            EXAMPLE.replace('[sma(150),tsmom(252),xsmom(126)]', '[tsmom(252),sma(150),xsmom(126)]'),  # order
            EXAMPLE.replace('0.10', '0.1'), EXAMPLE.replace(',', ', ', 1), EXAMPLE.replace('sma(150)', 'sma(120)'),
            EXAMPLE.replace('agree(2,3', 'agree(1,3'), EXAMPLE.replace('agree(2,3', 'agree(2,4'),
            EXAMPLE.replace('rebalance(21', 'rebalance(7'), EXAMPLE.replace('long_short', 'short_only'),
            'rebalance(5,vol_target(none,direction(long_only,vote(sma(100)))))x',
            'rebalance(5,vol_target(none,direction(long_only,rank_avg([sma(100),sma(150),sma(200),tsmom(63)]))))',
            'rebalance(5,vol_target(none,direction(long_only,vote(sma(100),sma(150)))))', '', None,
        ]
        for expr in bad:
            with self.subTest(expr=expr), self.assertRaises(GrammarError):
                grammar.parse(expr)
        with self.assertRaises(GrammarError):
            Candidate('agree', ('tsmom(252)', 'sma(150)'), 2, 'long_only', None, 5)  # unsorted


class Draws(unittest.TestCase):
    def test_draws_are_deterministic_distinct_and_seed_dependent(self):
        a, b = grammar.draw(200, 7), grammar.draw(200, 7)
        self.assertEqual(a, b)
        self.assertEqual(len(set(a)), 200)
        self.assertTrue(set(a) <= set(grammar.space()))
        self.assertNotEqual(a, grammar.draw(200, 8))
        for bad in (0, 7041, True, 2.5):
            with self.subTest(n=bad), self.assertRaises(GrammarError):
                grammar.draw(bad, 7)
        for bad in (-1, True, 1.5, '3'):
            with self.subTest(seed=bad), self.assertRaises(GrammarError):
                grammar.draw(10, bad)

    def test_manifests_are_deterministic(self):
        m1, m2 = grammar.manifest(50, 11), grammar.manifest(50, 11)
        self.assertEqual(m1, m2)
        self.assertEqual(len(m1['sha256']), 64)
        self.assertNotEqual(m1['sha256'], grammar.manifest(50, 12)['sha256'])
        self.assertEqual([c['expr'] for c in m1['candidates']], grammar.draw(50, 11))


class ManifestRefusal(unittest.TestCase):
    def setUp(self):
        self.m = grammar.manifest(20, 5)

    def resign(self, m):
        m['sha256'] = grammar._digest(m)
        return m

    def test_a_valid_manifest_verifies(self):
        cands = grammar.verify_manifest(copy.deepcopy(self.m), expected_sha256=self.m['sha256'])
        self.assertEqual([c.canonical for c in cands], grammar.draw(20, 5))

    def test_refusal_on_a_hash_mismatch(self):
        tampered = copy.deepcopy(self.m)
        other = next(e for e in grammar.space() if e not in {c['expr'] for c in tampered['candidates']})
        tampered['candidates'][3] = {'id': grammar.candidate_id(other), 'expr': other}
        with self.assertRaisesRegex(ManifestError, 'hash mismatch'):
            grammar.verify_manifest(tampered)
        with self.assertRaisesRegex(ManifestError, 'hash mismatch'):
            grammar.verify_manifest(copy.deepcopy(self.m), expected_sha256='0' * 64)
        tampered = copy.deepcopy(self.m)
        tampered['seed'] = 6
        with self.assertRaisesRegex(ManifestError, 'hash mismatch'):
            grammar.verify_manifest(tampered)

    def test_refusals_after_a_resigned_edit(self):
        cases = {}
        m = copy.deepcopy(self.m)
        m['candidates'][0]['id'] = '0' * 64
        cases['is not the sha256'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['candidates'][1] = dict(m['candidates'][0])
        cases['repeats'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['seed'] = 6
        cases['no longer reproduces'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['grammar'] = 'discovery-grammar-v0'
        cases['grammar'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['space_size'] = 7000
        cases['space changed'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['candidates'] = m['candidates'][:-1]
        cases['candidates, n = 20'] = self.resign(m)
        m = copy.deepcopy(self.m)
        m['candidates'][2]['expr'] = m['candidates'][2]['expr'].replace('rebalance(', 'rebalance( ')
        m['candidates'][2]['id'] = grammar.candidate_id(m['candidates'][2]['expr'])
        cases['bad candidate'] = self.resign(m)
        for message, manifest in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ManifestError, message):
                grammar.verify_manifest(manifest)
        with self.assertRaisesRegex(ManifestError, 'lacks'):
            grammar.verify_manifest({k: v for k, v in self.m.items() if k != 'seed'})


if __name__ == '__main__':
    unittest.main()
