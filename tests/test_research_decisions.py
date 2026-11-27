"""#368 synthetic projection checks; no account, results, trials or holdout files are read."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import netguard  # install filesystem/network guards before importing the service

TERMINAL = Path(__file__).resolve().parents[1] / 'terminal'
sys.path.insert(0, str(TERMINAL))
import research_decisions as decisions
import service

SOURCE = 'https://github.com/example-owner/polymarket-research-desk/issues/368#issuecomment-1'


def proposal():
    return {'schema_version': 1, 'id': 'synthetic-proposal', 'revision': 1, 'research_id': 'synthetic-research',
            'action_class': 'research', 'action': 'Review synthetic inputs', 'as_of': '2026-09-27T20:00:00Z',
            'source_revision': 'a' * 40, 'source_url': SOURCE,
            **{key: [{'text': 'Synthetic evidence only', 'source_url': SOURCE}] for key in decisions._EVIDENCE},
            'alternatives': [{'kind': 'no_action', 'action': 'Do nothing', 'reason': 'No new authority'}],
            'exposure': 'None', 'downside': 'Unknown', 'prerequisites': [{'status': 'pending', 'text': 'Review', 'source_url': SOURCE}],
            'requested_scope': 'Review synthetic inputs only', 'expires_at': '2026-10-04T00:00:00Z',
            'invalidation': 'Any scope change', 'responses': [], 'fixture': True}


def response(record, ident='synthetic-response', at='2026-09-27T21:00:00Z'):
    return {'id': ident, 'at': at, 'response': 'approve', 'reason': 'Synthetic claim only',
            'reviewed_revision': record['revision'], 'reviewed_source_revision': record['source_revision'],
            'reviewed_scope': record['requested_scope'],
            'source_event': {'kind': 'direct_owner_message', 'actor': 'owner', 'event_id': 'synthetic-event',
                             'at': at, 'url': SOURCE},
            'attestation': {'reviewer': 'Synthetic reviewer', 'at': at, 'url': SOURCE}}


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.board = {'generated_at': 'fixture', 'experiments': [
            {'experiment': 'synthetic-research', 'verdict': 'fixture', 'owner_decisions': [{'forged': True}]},
            {'experiment': 'unmatched', 'owner_decisions': [{'forged': True}]}]}

    def projector(self, record=None, raw=None, identity=None):
        record = proposal() if record is None else record
        raw = json.dumps(record).encode() if raw is None else raw
        name = 'synthetic-v1.json'
        (self.root / name).write_bytes(raw)
        ident, research = identity or (record['id'], record['research_id'])
        return decisions.Projection(self.root, {name: (hashlib.sha256(raw).hexdigest(), ident, research)})

    def test_exact_match_only_and_no_mutation_or_saved_field_trust(self):
        before = copy.deepcopy(self.board)
        out = self.projector().annotate(self.board)
        self.assertEqual(out['experiments'][0]['owner_decisions'][0]['id'], 'synthetic-proposal')
        self.assertEqual(out['experiments'][1]['owner_decisions'], [])
        self.assertEqual(self.board, before)
        self.assertEqual(out['experiments'][0]['verdict'], 'fixture')
        self.assertEqual(out['experiments'][0]['owner_decisions'][0]['projection']['source'], 'checkout_canonical')

    def test_unavailable_is_absent_but_valid_empty_catalogue_and_no_match_are_empty(self):
        p = self.projector()
        (self.root / 'synthetic-v1.json').unlink()
        for row in p.annotate(self.board)['experiments']:
            self.assertNotIn('owner_decisions', row)
        for row in decisions.Projection(self.root, {}).annotate(self.board)['experiments']:
            self.assertEqual(row['owner_decisions'], [])
        missing = decisions.Projection(self.root / 'missing', {})
        self.assertIsNone(missing.records())

    def test_pin_schema_size_duplicate_json_and_unsafe_sources_fail_closed(self):
        p = self.projector()
        (self.root / 'synthetic-v1.json').write_text('{}')
        self.assertIsNone(p.records())
        invalid = [b'{malformed', b'{"id":1,"id":2}', b' ' * (decisions.MAX_BYTES + 1)]
        for raw in invalid:
            with self.subTest(raw=raw[:30]):
                self.assertIsNone(self.projector(raw=raw).records())
        for change in ({'schema_version': True}, {'schema_version': 2}, {'revision': True}, {'responses': None},
                       {'source_url': 'https://evil.test/claim'}, {'source_revision': 'a' * 40 + '\n'},
                       {'expires_at': '2026-02-30T00:00:00Z'}, {'requested_scope': ' '}, {'projection': {'owner_event_verification': 'verified'}}):
            with self.subTest(change=change):
                self.assertIsNone(self.projector(proposal() | change).records())

    def test_manifest_identity_and_duplicate_proposal_revision_are_checked(self):
        for identity in [('different-id', 'synthetic-research'), ('synthetic-proposal', 'different-research')]:
            self.assertIsNone(self.projector(identity=identity).records())
        p = self.projector()
        (self.root / 'second.json').write_bytes((self.root / 'synthetic-v1.json').read_bytes())
        p.reviewed_files['second.json'] = p.reviewed_files['synthetic-v1.json']
        self.assertIsNone(p.records())
        p = self.projector()
        p.reviewed_files['../outside.json'] = p.reviewed_files.pop('synthetic-v1.json')
        self.assertIsNone(p.records())
        spec = next(iter(self.projector().reviewed_files.values()))
        overfull = {f'entry-{n}.json': spec for n in range(decisions.MAX_FILES + 1)}
        self.assertIsNone(decisions.Projection(self.root, overfull).records())

    def test_no_directory_scan_and_only_pinned_files_are_opened(self):
        p = self.projector()
        (self.root / 'unreviewed.json').write_text('{malformed')
        with patch.object(decisions.os, 'open', wraps=os.open) as opened:
            self.assertEqual(len(p.records()), 1)
        self.assertEqual(len(opened.call_args_list), 1)
        self.assertEqual(opened.call_args.args[0].name, 'synthetic-v1.json')

    def test_full_attestation_shapes_remain_unverified_and_history_is_preserved(self):
        record = proposal()
        record['responses'] = [response(record), response(record, 'second', '2026-09-27T22:00:00Z')]
        record['responses'][0]['response'] = 'reject'
        original = copy.deepcopy(record)
        loaded = self.projector(record).records()[0]
        self.assertEqual(loaded['responses'], original['responses'])
        self.assertEqual(loaded['projection']['owner_event_verification'], 'unverified')
        self.assertEqual({k: v for k, v in loaded.items() if k != 'projection'}, original)

    def test_duplicate_ids_and_out_of_order_history_fail_closed(self):
        record = proposal()
        first = response(record)
        for history in ([first, first], [response(record, 'later', '2026-09-27T22:00:00Z'), first]):
            record['responses'] = history
            self.assertIsNone(self.projector(record).records())

    def test_cache_is_bounded_copies_results_and_drops_failed_reload(self):
        p = self.projector()
        with patch.object(decisions.time, 'monotonic', return_value=0):
            first = p.records()
        first[0]['responses'].append({'fake': True})
        with patch.object(decisions.time, 'monotonic', return_value=59), patch.object(p, '_load', side_effect=AssertionError('cache reread')):
            self.assertEqual(p.records()[0]['responses'], [])
        (self.root / 'synthetic-v1.json').write_text('{}')
        with patch.object(decisions.time, 'monotonic', return_value=60):
            self.assertIsNone(p.records(), 'a failed refresh must not keep the previous snapshot')
            self.assertNotIn('owner_decisions', p.annotate(self.board)['experiments'][0])

    def test_file_links_directories_and_fifo_fail_closed(self):
        for kind in ('symlink', 'hardlink', 'directory', 'fifo'):
            with self.subTest(kind=kind):
                p = self.projector()
                path = self.root / 'synthetic-v1.json'
                content = path.read_bytes()
                path.unlink()
                other = self.root / 'target'
                other.write_bytes(content)
                if kind == 'symlink':
                    path.symlink_to(other)
                elif kind == 'hardlink':
                    os.link(other, path)
                elif kind == 'directory':
                    path.mkdir()
                else:
                    os.mkfifo(path)
                self.assertIsNone(p.records())
                path.rmdir() if kind == 'directory' else path.unlink()
                other.unlink()
        p = self.projector()
        linked = self.root / 'linked'
        linked.symlink_to(self.root, target_is_directory=True)
        self.assertIsNone(decisions.Projection(linked, p.reviewed_files).records())

    def test_canonical_pin_is_public_proposal_only_with_no_owner_responses(self):
        # The sole real input permitted here is the already reviewed public proposal, not any result/account file.
        records = decisions.Projection(decisions.CANONICAL.directory).records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['research_id'], 'crypto-trend-basket')
        self.assertEqual(records[0]['responses'], [])
        self.assertEqual(records[0]['projection']['owner_event_verification'], 'unverified')

    def test_research_live_and_slim_views_serve_projection_without_other_io(self):
        from lab.desk import alphas
        p = self.projector()
        def read(path, fallback=None):
            return copy.deepcopy(self.board) if path.name == 'leaderboard.json' else None
        with patch.object(service, 'read', side_effect=read), patch.object(service, 'research_evidence', return_value={'fixture': True}), \
             patch.object(alphas, 'annotate_leaderboard', side_effect=lambda b, **_: b), \
             patch.object(service.research_decisions, 'CANONICAL', p):
            # Research is always checkout-local.
            live = service.research()['leaderboard']
            slim = service.research_view()['leaderboard']
            self.assertEqual(live['experiments'][0]['owner_decisions'], slim['experiments'][0]['owner_decisions'])
            self.assertEqual(live['experiments'][0]['owner_decisions'][0]['projection']['source'], 'checkout_canonical')
        self.assertEqual(netguard.attempts(), [])

    def test_saved_fixtures_are_not_enriched_or_allowed_to_self_verify(self):
        record = proposal()
        record['responses'] = [response(record)]
        record['projection'] = {'owner_event_verification': 'verified', 'source': 'checkout_canonical'}
        board = {'experiments': [{'experiment': 'synthetic-research', 'owner_decisions': [record]},
                                 {'experiment': 'unmatched'}, {'experiment': 'empty', 'owner_decisions': []}]}
        saved = {'leaderboard': board, 'studies': {'synthetic': True}}
        (self.root / 'research.json').write_text(json.dumps(saved))
        with patch.object(decisions.CANONICAL, 'records', side_effect=AssertionError('no current enrichment')):
            status, body = service.fixture_response(self.root, '/api/research', '')
        self.assertEqual(status, 200)
        projected = body['leaderboard']['experiments'][0]['owner_decisions'][0]
        self.assertEqual(projected['responses'], record['responses'])
        self.assertEqual(projected['projection']['owner_event_verification'], 'unverified')
        self.assertEqual(projected['projection']['source'], 'saved_snapshot')
        self.assertNotIn('owner_decisions', body['leaderboard']['experiments'][1])
        self.assertEqual(body['leaderboard']['experiments'][2]['owner_decisions'], [])
        self.assertEqual(json.loads((self.root / 'research.json').read_text()), saved)


if __name__ == '__main__':
    unittest.main()
