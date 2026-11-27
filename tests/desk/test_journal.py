"""The decision journal (lab/desk/journal.py, `journal` in /api/system, epic #160): built only from served records."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk import journal
from lab.core import desk_db

AGENTS = """# Rules
- User decision (2026-09-26): etf-tsmom-ls is capped at 10% of equity (PASS, but CPCV PBO 0.89). The freed weight
  goes to the ETF trend sleeve.
- User decision (2026-09-25): the desk analyst's AI ideas trade a labelled 5% sleeve.
  User decision (2026-09-26, "Kalshi: keep scoring, stop building"): `asset_fair` follows the same rule.
  User decision (2026-09-26), Kalshi "keep scoring, stop building": scanners keep scoring in shadow.

Other text.
"""
CAPS = {'etf-tsmom-ls': {'max': 0.10, 'decided': '2026-09-26', 'by': 'user', 'reason': 'PBO 0.89', 'kill': -0.25}}
KILLS = {'etf-sma-trend': {'kill': -0.20, 'decided': '2026-09-26', 'by': 'user', 'reason': '2.3x its worst holdout drawdown'}}
NOW = datetime(2026, 9, 26, 16, 0, tzinfo=timezone.utc)


def _ledger(root: Path) -> Path:
    path = root / journal.LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class Decisions(unittest.TestCase):
    def test_each_user_decision_is_a_dated_entry_with_its_line(self):
        out = journal.decisions(AGENTS, journal.LEDGER, CAPS, KILLS)
        decisions = [e for e in out if e['kind'] == 'decision']
        self.assertEqual([e['meta']['as_of'] for e in decisions], ['2026-09-26', '2026-09-25', '2026-09-26', '2026-09-26'])
        self.assertEqual([e['meta']['link'].rsplit('#', 1)[1] for e in decisions], ['L2', 'L4', 'L5', 'L6'])
        self.assertTrue(decisions[0]['text'].startswith('etf-tsmom-ls is capped at 10% of equity'))
        self.assertIn('The freed weight goes to the ETF trend sleeve.', decisions[0]['detail'])
        # The quoted label before the colon is skipped; the words after it are the decision.
        self.assertEqual(decisions[2]['text'], '`asset_fair` follows the same rule.')
        self.assertEqual(decisions[3]['text'], 'scanners keep scoring in shadow.')
        self.assertTrue(all(e['meta']['basis'] == 'observed' and e['meta']['status'] == 'ok' and 'env' not in e['meta'] for e in decisions))

    def test_a_code_rule_folds_into_its_decision_and_an_orphan_rule_stands_alone(self):
        out = journal.decisions(AGENTS, journal.LEDGER, CAPS, KILLS)
        cap = out[0]
        self.assertEqual(cap['related'], {'kind': 'alpha', 'id': 'etf-tsmom-ls'})
        self.assertIn('Applied in lab/trading/live.py: etf-tsmom-ls capped at 10% of equity, kill at -25% drawdown.', cap['detail'])
        # No ledger sentence names etf-sma-trend in this text: its kill rule is its own entry, dated by the code.
        rules = [e for e in out if e['kind'] == 'rule']
        self.assertEqual([(r['related']['id'], r['meta']['as_of'], r['text']) for r in rules],
                         [('etf-sma-trend', '2026-09-26', 'etf-sma-trend killed automatically at -20% sleeve drawdown')])

    def test_a_rule_without_a_date_is_missing_not_dated_today(self):
        out = journal.decisions('', journal.LEDGER, {'x': {'max': 0.1}}, {})
        self.assertEqual((out[0]['meta']['as_of'], out[0]['meta']['status']), (None, 'missing'))


class Kills(unittest.TestCase):
    def test_sleeve_ai_and_scanner_kills(self):
        k = journal.sleeve_kills({'crypto-trend': {'at': '2026-09-26T00:10:00+00:00', 'drawdown': -0.26, 'kill_drawdown': -0.25}, 'bad': 'x'})
        self.assertEqual([(e['text'], e['meta']['env'], e['flat']) for e in k],
                         [('crypto-trend kill latched: model NAV -26% from peak (rule -25%); flatten unknown: no fill record since the kill', 'paper', 'unknown')])
        self.assertNotIn('flattened', k[0]['detail'].split('Flat only')[0])  # the latch requests liquidation; it proves nothing
        self.assertEqual(journal.sleeve_kills({'a': {'drawdown': -0.3}})[0]['meta']['status'], 'missing')
        self.assertEqual(journal.ai_kill({'killed': False}, -0.15), [])
        ai = journal.ai_kill({'killed': '2026-09-26T09:00:00+00:00'}, -0.15)[0]
        self.assertEqual((ai['text'], ai['related']['id']), ('AI ideas sleeve kill latched at its -15% rule', 'ai-ideas'))
        st = journal.scanner_stops([('asset_fair:KXWTI', '2026-09-26T10:00:00Z', 'lost')])[0]
        self.assertEqual((st['text'], st['related']['id'], st['meta']['as_of']), ('asset_fair:KXWTI stop latched: lost', 'asset_fair', '2026-09-26T10:00:00Z'))

    def test_flattened_only_when_a_reconciled_valuation_after_the_kill_holds_nothing(self):
        kill = {'crypto-trend': {'at': '2026-09-26T00:10:00+00:00', 'drawdown': -0.26, 'kill_drawdown': -0.25}}
        rec = lambda at, holdings, status='reconciled', sleeve='crypto-trend', reason=None: {
            'sleeve': sleeve, 'at': at, 'holdings': holdings, 'status': status, 'reason': reason}
        before = [rec('2026-09-25T00:10:00+00:00', {})]  # flat before the kill proves nothing about after it
        self.assertEqual(journal.sleeve_kills(kill, before)[0]['flat'], 'unknown')
        pending = journal.sleeve_kills(kill, before + [rec('2026-09-26T00:10:05Z', {'BTC/USD': 0.05, 'ETH/USD': 0.0})])[0]
        self.assertEqual(pending['flat'], 'pending')
        self.assertTrue(pending['text'].endswith('flatten pending: still holds BTC/USD at 2026-09-26T00:10:05Z'))
        flat = journal.sleeve_kills(kill, before + [rec('2026-09-26T00:10:05Z', {'BTC/USD': 0.05}), rec('2026-09-27T00:10:00Z', {'BTC/USD': 1e-12}),
                                                    rec('2026-09-28T00:10:00Z', {'BTC/USD': 2.0}, sleeve='other')])[0]
        self.assertEqual(flat['flat'], 'flattened')
        self.assertIn('flattened (reconciled with no fill-attributed holdings at 2026-09-27T00:10:00Z)', flat['text'])

    def test_an_unavailable_valuation_with_empty_holdings_is_unknown_not_flattened(self):
        # #162 review (5847996840): an unavailable day's holdings may still move with the orders it waits on, so empty
        # holdings there are not a confirmed closure; nor are non-empty ones a confirmed "pending".
        kill = {'crypto-trend': {'at': '2026-09-26T00:10:00+00:00', 'drawdown': -0.26}}
        for holdings in ({}, {'BTC/USD': 0.05}):
            k = journal.sleeve_kills(kill, [{'sleeve': 'crypto-trend', 'at': '2026-09-26T00:10:05Z', 'holdings': holdings,
                                             'status': 'unavailable', 'reason': 'order c1 still new'}])[0]
            self.assertEqual(k['flat'], 'unknown', holdings)
            self.assertTrue(k['text'].endswith('flatten unknown: latest valuation unavailable: order c1 still new'), k['text'])
            self.assertNotIn('flattened', k['text'])
        # A later reconciled valuation then confirms it.
        closed = journal.sleeve_kills(kill, [{'sleeve': 'crypto-trend', 'at': '2026-09-26T00:10:05Z', 'holdings': {}, 'status': 'unavailable'},
                                             {'sleeve': 'crypto-trend', 'at': '2026-09-27T00:10:05Z', 'holdings': {}, 'status': 'reconciled'}])[0]
        self.assertEqual(closed['flat'], 'flattened')


class Releases(unittest.TestCase):
    def test_release_notes_newest_first_with_their_prs(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / '2026-09-26-1551.md').write_text('# Release 2026-09-26 15:51\n\nFrom 50ca0f6.\n\n## Pull requests in this release\n\n'
                                                  '- #156 Reject unverified backups (`backend/backup-integrity`; backend-engineer)\n'
                                                  '- #152 Show the evidence (`codex/research`; )\n')
            (p / '2026-09-25-1840-122f71a.md').write_text('# Release 2026-09-25 18:40\n')
            out = journal.releases(p)
        self.assertEqual([e['meta']['as_of'] for e in out], ['2026-09-26T15:51:00Z', '2026-09-25T18:40:00Z'])
        self.assertEqual((out[0]['text'], out[0]['prs']), ('Release 2026-09-26 15:51: 2 PRs', [156, 152]))
        self.assertEqual(out[0]['detail'], '#156 Reject unverified backups; #152 Show the evidence')
        self.assertTrue(out[0]['meta']['link'].endswith('/blob/main/docs/releases/2026-09-26-1551.md'))
        self.assertEqual(out[1]['text'], 'Release 2026-09-25 18:40')


class Build(unittest.TestCase):
    def test_the_served_journal_clips_details_and_leaves_pr_numbers_in_the_database(self):
        # #2822: at its cap the journal was ~85 kB of /api/system, most of it 600-character tooltips and unread PR lists
        with tempfile.TemporaryDirectory() as d:
            notes = Path(d) / 'docs' / 'releases'
            notes.mkdir(parents=True)
            (notes / '2099-02-01-1200.md').write_text('# Release 2099-02-01 12:00\n\n' + ''.join(
                f'- #{9000 + k} feat(x): a release note line long enough to fill the detail\n' for k in range(25)))
            self.assertEqual(len(journal.releases(notes)[0]['prs']), 25)  # what the desk database stores
            rel = next(e for e in journal.build(Path(d))['entries'] if e['kind'] == 'release')
        self.assertNotIn('prs', rel)
        self.assertEqual(rel['text'], 'Release 2099-02-01 12:00: 25 PRs')
        self.assertLessEqual(len(rel['detail']), 280)

    def test_an_unreadable_part_is_reported_and_the_rest_served(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _ledger(root).write_text(AGENTS)
            with patch('lab.trading.live._journal', side_effect=OSError('state unreadable')):
                out = journal.build(root, NOW)
        self.assertEqual(out['parts']['kills']['status'], 'failed')
        self.assertIn('state unreadable', out['parts']['kills']['reason'])
        self.assertEqual(out['parts']['releases']['status'], 'failed')  # no docs/releases in this root
        self.assertEqual(out['parts']['decisions']['status'], 'ok')
        self.assertEqual(out['meta']['status'], 'ok')
        self.assertEqual(out['meta']['reason'], 'unreadable: kills, releases')
        self.assertTrue(out['entries'])

    def test_everything_unreadable_is_failed(self):
        with tempfile.TemporaryDirectory() as d, patch('lab.trading.live._journal', side_effect=OSError('x')):
            out = journal.build(Path(d), NOW)
        self.assertEqual((out['meta']['status'], out['entries']), ('failed', []))

    def test_read_kills_finds_valuations_in_desk_sqlite_when_log_removed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _ledger(root).write_text(AGENTS)
            (root / 'docs' / 'releases').mkdir(parents=True)
            live_dir = root / 'live'
            live_dir.mkdir()

            rec = {'id': 'r1:crypto-trend', 'sleeve': 'crypto-trend', 'at': '2026-09-27T00:10:00Z',
                   'status': 'reconciled', 'holdings': {}}
            (live_dir / 'valuations.jsonl').write_text(json.dumps(rec) + '\n')

            desk_db.import_logs(live_dir)
            self.assertTrue((live_dir / 'desk.sqlite').exists())

            # Remove valuations.jsonl after import: desk.sqlite holds the history
            (live_dir / 'valuations.jsonl').unlink()

            killed_state = {'killed': {'crypto-trend': {'at': '2026-09-26T00:10:00+00:00',
                                                       'drawdown': -0.26, 'kill_drawdown': -0.25}}}
            with patch('lab.trading.live._journal', return_value=killed_state), \
                 patch('lab.trading.live.STATE_DIR', live_dir):
                out = journal.build(root, NOW)
                self.assertEqual(out['parts']['kills']['status'], 'ok')
                kills = [e for e in out['entries'] if e.get('related') == {'kind': 'alpha', 'id': 'crypto-trend'}]
                self.assertEqual(len(kills), 1)
                self.assertEqual(kills[0]['flat'], 'flattened')
                self.assertIn('flattened (reconciled with no fill-attributed holdings at 2026-09-27T00:10:00Z)', kills[0]['text'])

                # A newer un-imported valuation in valuations.jsonl overlays desk.sqlite
                rec_pending = {'id': 'r1:crypto-trend', 'sleeve': 'crypto-trend', 'at': '2026-09-27T00:10:00Z',
                               'status': 'reconciled', 'holdings': {'BTC/USD': 0.05}}
                (live_dir / 'valuations.jsonl').write_text(json.dumps(rec_pending) + '\n')
                out2 = journal.build(root, NOW)
                kills2 = [e for e in out2['entries'] if e.get('related') == {'kind': 'alpha', 'id': 'crypto-trend'}]
                self.assertEqual(kills2[0]['flat'], 'pending')


    def test_journal_reads_decisions_and_releases_from_desk_sqlite_step4(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live_dir = root / 'data' / 'live'
            live_dir.mkdir(parents=True)
            (root / 'docs' / 'releases').mkdir(parents=True)
            _ledger(root).write_text(AGENTS)
            rel_file = root / 'docs' / 'releases' / '2026-10-27-1058.md'
            rel_file.write_text('# Release 2026-10-27 10:58\n\n- #1518 Unpause\n')

            con = desk_db.connect(live_dir / 'desk.sqlite')
            try:
                res = desk_db.import_decisions_and_releases(con, root)
                self.assertGreater(res['decisions_added'], 0)
                self.assertGreater(res['releases_added'], 0)
            finally:
                con.close()

            # Delete the ledger and release file: desk.sqlite holds them!
            _ledger(root).unlink()
            rel_file.unlink()

            with patch('lab.trading.live.STATE_DIR', live_dir):
                out = journal.build(root, NOW)
                self.assertEqual(out['parts']['decisions']['status'], 'ok')
                self.assertEqual(out['parts']['releases']['status'], 'ok')
                decs = [e for e in out['entries'] if e['kind'] == 'decision']
                rels = [e for e in out['entries'] if e['kind'] == 'release']
                self.assertGreater(len(decs), 0)
                self.assertGreater(len(rels), 0)
                self.assertEqual(rels[0]['text'], 'Release 2026-10-27 10:58: 1 PR')


if __name__ == '__main__':
    unittest.main()
