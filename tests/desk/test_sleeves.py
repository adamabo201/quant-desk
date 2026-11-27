"""lab/desk/sleeves.py: one state per sleeve and non-sleeve name, read from the trader's rules (#3011). Synthetic
sources only: the passing sleeves, the latched kills and the venue are patched, the roster and ledger are temp files."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lab.accounting import ledger
from lab.desk import sleeves
from lab.trading import live

# tests/__init__.py clears the owner's pauses for the run; these are the two shapes they take (venue-scoped and not)
PAUSES = {'crypto-trend': {'decided': '2026-10-24', 'by': 'user', 'venue': 'alpaca', 'reason': 'paused on Alpaca'},
          'tokenized-gap': {'decided': '2026-11-15', 'by': 'user', 'reason': 'not owner-mandated'}}
ROSTER = '[[member]]\nexperiment = "ibs-reversion"\n\n[[member]]\nexperiment = "etf-sma-trend"\n'
# the research rows production's strategies list read as unknown (#3393), with their leaderboard verdicts, plus a live PASS
# and a FAIL; the real experiment tomls give the reasons
RESEARCH = {'crypto-trend-atr-stop': 'PASS', 'crypto-trend-basket-atr-stop': 'PASS',
            'crypto-trend-presample-replication': 'INCUBATE', 'etf-sma-trend-presample-replication': 'PASS',
            'etf-sma-trend-volmanaged': 'INCUBATE', 'perp-funding-carry': 'PASS'}
BOARD = {'experiments': [*({'experiment': n, 'verdict': v, 'live': False} for n, v in RESEARCH.items()),
                         {'experiment': 'etf-sma-trend', 'verdict': 'PASS', 'live': True},
                         {'experiment': 'failed-idea', 'verdict': 'FAIL', 'live': False}]}
STOPPED_SCANNERS = ('asset_fair', 'crypto_fair', 'news_drift', 'weather_fair')


class SleevesTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.roster = self.dir / 'roster.toml'
        self.roster.write_text(ROSTER)
        self.ledger = self.dir / 'ledger.sqlite'
        con = sqlite3.connect(self.ledger)
        con.execute('CREATE TABLE fill_alloc(fill_id TEXT, strategy TEXT, frac REAL, qty REAL, status TEXT)')
        con.executemany('INSERT INTO fill_alloc VALUES(?,?,1,1,?)',
                        [('f1', 'etf-sma-trend', 'split'), ('f2', 'probe', 'direct'), ('f3', 'old-sleeve', 'split'),
                         ('f4', 'crypto-trend+crypto-trend-basket', 'split'), ('f8', 'crypto_fair', 'direct')])
        con.commit()
        con.close()
        self.venue = 'bybit'
        self.killed = {}
        self.env = {'AI_IDEAS_TRADE': '1', 'AI_RATINGS_TRADE': '0'}
        self.board = self.dir / 'leaderboard.json'
        self.board.write_text(json.dumps(BOARD))

    def listing(self, passing=('etf-sma-trend', 'crypto-trend'), ledger_path=None, board_path=None):
        exps = [SimpleNamespace(name=n) for n in passing]
        venue = lambda e: self.venue if e.name.startswith('crypto') else 'alpaca'  # noqa: E731
        with patch.object(live, 'passing', return_value=exps), patch.object(live, 'sleeve_venue', side_effect=venue), \
                patch('lab.desk.alphas.killed_sleeves', return_value=self.killed), patch.dict(os.environ, self.env), \
                patch.dict(live.SLEEVE_PAUSES, PAUSES, clear=True):
            return sleeves.sleeves(ledger_path or self.ledger, self.roster, board_path or self.board)

    def row(self, listing, name):
        return next(r for r in listing['rows'] if r['name'] == name)

    def test_passing_sleeve_trades_and_keeps_its_explore_flag(self):
        r = self.row(self.listing(), 'etf-sma-trend')
        self.assertEqual((r['state'], r['source'], r['venue'], r['explore']), ('trading', 'live.passing', 'alpaca', True))

    def test_tokenized_gap_reads_paused_with_the_owner_reason(self):
        r = self.row(self.listing(), live.TOKENIZED_GAP_SLEEVE)
        self.assertEqual((r['state'], r['source']), ('paused', 'live.SLEEVE_PAUSES'))
        self.assertEqual((r['reason'], r['decided'], r['by']), ('not owner-mandated', '2026-11-15', 'user'))

    def test_crypto_pause_holds_only_where_the_sleeve_trades(self):
        self.assertEqual(self.row(self.listing(), 'crypto-trend')['state'], 'trading')
        self.venue = 'alpaca'
        r = self.row(self.listing(), 'crypto-trend')
        self.assertEqual((r['state'], r['venue']), ('paused', 'alpaca'))

    def test_latched_kill_reads_killed_not_trading(self):
        self.killed = {'etf-sma-trend': {'at': '2026-11-20'}}
        r = self.row(self.listing(), 'etf-sma-trend')
        self.assertEqual((r['state'], r['source']), ('killed', 'journal.killed'))
        self.assertEqual(r['reason'], live.SLEEVE_KILLS['etf-sma-trend']['reason'])

    def test_roster_member_with_nothing_else_reads_explore(self):
        r = self.row(self.listing(), 'ibs-reversion')
        self.assertEqual((r['state'], r['source'], r['explore']), ('explore', 'explore roster', True))

    def test_ai_sleeves_follow_their_switches(self):
        listing = self.listing()
        self.assertEqual(self.row(listing, live.AI_SLEEVE)['state'], 'trading')
        r = self.row(listing, live.RATINGS_SLEEVE)
        self.assertEqual((r['state'], r['source']), ('paused', 'switch'))
        self.assertIn('AI_RATINGS_TRADE is 0', r['reason'])

    def test_every_unowned_and_cost_table_label_is_a_non_sleeve_row(self):
        listing = self.listing()
        for name in (*ledger.UNOWNED, live.TREASURY, 'strategy (bybit)', 'other (bybit)',
                     *(n for n in ledger.NOT_SLEEVES if n)):
            r = sleeves.state_of(name, listing)
            self.assertEqual(r['kind'], 'non_sleeve', name)
            self.assertTrue(r['reason'], name)

    def test_ledger_owner_in_no_source_is_listed_as_unknown(self):
        listing = self.listing()
        r = self.row(listing, 'old-sleeve')
        self.assertEqual((r['state'], r['source'], r['reason']), ('unknown', 'ledger fill_alloc', sleeves.UNKNOWN_REASON))
        self.assertEqual(self.row(listing, 'crypto-trend+crypto-trend-basket')['kind'], 'non_sleeve')
        self.assertEqual(listing['sources']['ledger'], 'read')
        self.assertEqual(sleeves.state_of('never-seen', listing)['state'], 'unknown')

    def test_unreadable_ledger_is_shown_and_the_code_rows_stay(self):
        bad = self.dir / 'bad.sqlite'
        bad.write_bytes(b'not a database' * 100)
        listing = self.listing(ledger_path=bad)
        self.assertTrue(listing['sources']['ledger'].startswith('unavailable'), listing['sources'])
        self.assertEqual(self.row(listing, 'etf-sma-trend')['state'], 'trading')
        self.assertEqual(self.listing(ledger_path=self.dir / 'none.sqlite')['sources']['ledger'], 'missing')

    def test_failed_passing_read_is_shown(self):
        with patch.object(live, 'passing', side_effect=OSError('results unreadable')), \
                patch('lab.desk.alphas.killed_sleeves', return_value={}), patch.dict(os.environ, self.env), \
                patch.dict(live.SLEEVE_PAUSES, PAUSES, clear=True):
            listing = sleeves.sleeves(self.ledger, self.roster, self.board)
        self.assertTrue(listing['sources']['passing'].startswith('unavailable: OSError'))
        self.assertEqual(self.row(listing, live.TOKENIZED_GAP_SLEEVE)['state'], 'paused')

    def test_retired_sleeve_reads_retired_over_a_pass_and_a_kill(self):
        self.killed = {'etf-tsmom-ls': {'at': '2026-10-20'}}
        r = self.row(self.listing(passing=('etf-sma-trend', 'etf-tsmom-ls')), 'etf-tsmom-ls')
        self.assertEqual((r['state'], r['source'], r['kind']), ('retired', 'live.RETIRED', 'strategy'))
        self.assertEqual({k: r[k] for k in ('decided', 'by', 'reason')},
                         {k: live.RETIRED['etf-tsmom-ls'][k] for k in ('decided', 'by', 'reason')})

    def test_every_cost_and_journal_name_resolves_and_only_the_unknown_reads_unknown(self):
        from lab.accounting import costs
        from lab.desk import journal_positions as jp
        con = sqlite3.connect(self.ledger)
        con.execute('CREATE TABLE fills(id TEXT, venue TEXT, symbol TEXT, side TEXT, qty REAL, price REAL, fee REAL, '
                    'at TEXT, tag TEXT, account TEXT)')
        fills = [('f1', 'alpaca', 'SPY', 'strategy'), ('f2', 'alpaca', 'SPY', 'probe'), ('f3', 'alpaca', 'IWM', 'strategy'),
                 ('f4', 'alpaca', 'BTC/USD', 'strategy'), ('f5', 'alpaca', 'QQQ', 'strategy'),
                 ('f6', 'bybit', 'BTCUSDT', 'strategy'), ('f7', 'alpaca', 'TLT', 'reconcile')]
        con.executemany("INSERT INTO fills VALUES(?,?,?,'buy',1,100,0,'2026-11-02T15:00:00Z',?,'paper')", fills)
        con.execute("INSERT INTO fill_alloc VALUES('f7','reconcile',1,1,'direct')")
        con.commit()
        con.close()
        rows, src = costs.fill_costs(self.ledger, self.dir / 'no-record.sqlite')
        self.assertEqual(src['ledger'], 'read')
        owners = {o for r in rows for o, _ in r['owners']}
        self.assertTrue({'etf-sma-trend', 'probe', 'old-sleeve', 'unattributed', 'strategy (bybit)', 'reconcile'} <= owners)
        listing = self.listing()
        unknown = {o for o in owners if sleeves.state_of(o, listing)['state'] == 'unknown'}
        self.assertEqual(unknown, {'old-sleeve'})
        listed = {r['name'] for r in listing['rows']}
        self.assertTrue(all(o in listed or sleeves.non_sleeve(o) for o in owners), owners - listed)
        positions = [{'sleeve': o if o != 'unattributed' else None, 'attribution': None, 'tag': None, 'venue': 'alpaca', 'account_label': 'Alpaca paper',
                      'symbol': 'SPY', 'notional': 100.0, 'fees': 0.0, 'slippage': None, 'cost': 0.0, 'model_bp': None,
                      'model_cost': None, 'basis': 'measured'} for o in sorted(owners)]
        table = jp.summary(positions, listing)['sleeves']
        self.assertEqual({r['label'] for r in table}, owners)
        self.assertEqual({r['label'] for r in table if r['state'] == 'unknown'}, {'old-sleeve'})
        self.assertEqual({r['label']: r['state'] for r in table}['etf-sma-trend'], 'trading')
        self.assertEqual({r['label']: r['kind'] for r in table}['probe'], 'non_sleeve')
        self.assertEqual({r['state'] for r in jp.summary(positions)['sleeves']}, {'unavailable'})  # no list: never a guess

    def test_stopped_scanners_read_stopped_with_the_owner_decision(self):
        from lab.scanners import engine
        listing = self.listing()
        for name in STOPPED_SCANNERS:
            r = sleeves.state_of(name, listing)
            self.assertEqual((r['state'], r['source'], r['kind']), ('stopped', 'scanners.STOPPED', 'scanner'), name)
            self.assertEqual({k: r[k] for k in ('decided', 'by', 'reason')}, engine.STOPPED[name], name)
        self.assertEqual(self.row(listing, 'news_drift')['venue'], 'alpaca')

    def test_stopped_scanner_with_fills_in_the_ledger_reads_stopped_not_unknown(self):
        r = self.row(self.listing(), 'crypto_fair')
        self.assertEqual((r['state'], r['venue']), ('stopped', 'kalshi'))
        self.assertEqual(sum(x['name'] == 'crypto_fair' for x in self.listing()['rows']), 1)

    def test_stopped_scanners_cannot_book(self):
        from lab.predmarkets import paper_book
        from lab.scanners import engine
        self.assertFalse(set(engine.STOPPED) & {*paper_book.SCANNERS, *paper_book.EARN_FIRST})
        self.assertFalse(paper_book.allowed({'scanner': 'crypto_fair'}, {'crypto_fair': 'promising'}))

    def test_scored_scanner_not_on_the_book_list_reads_shadow(self):
        r = self.row(self.listing(), 'range_arb')
        self.assertEqual((r['state'], r['source'], r['reason']), ('shadow', 'paper_book.SCANNERS', sleeves.SHADOW_REASON))
        self.assertEqual(self.row(self.listing(), 'cross_venue')['state'], 'trading')

    def test_research_rows_read_research_with_why_they_are_not_traded(self):
        listing = self.listing()
        for name in RESEARCH:
            r = sleeves.state_of(name, listing)
            self.assertEqual((r['state'], r['source'], r['kind']), ('research', 'leaderboard', 'strategy'), name)
            self.assertIn(r['reason'], ('validation-only experiment (live = false)', 'passes the gate; not in the trader'))
        self.assertEqual(self.row(listing, 'etf-sma-trend-volmanaged')['reason'], 'validation-only experiment (live = false)')
        self.assertEqual(self.row(listing, 'etf-sma-trend')['state'], 'trading')  # a live PASS trades, never research
        self.assertEqual(sleeves.state_of('failed-idea', listing)['state'], 'unknown')  # a FAIL is no research row
        self.assertEqual(listing['sources']['leaderboard'], 'read')

    def test_missing_leaderboard_is_shown_and_its_rows_stay_unknown(self):
        listing = self.listing(board_path=self.dir / 'no-board.json')
        self.assertEqual(listing['sources']['leaderboard'], 'missing')
        self.assertEqual(sleeves.state_of('perp-funding-carry', listing)['state'], 'unknown')
        bad = self.dir / 'bad-board.json'
        bad.write_text('{not json')
        self.assertEqual(self.listing(board_path=bad)['sources']['leaderboard'], 'empty or unreadable')

    def test_one_row_per_name(self):
        names = [r['name'] for r in self.listing()['rows']]
        self.assertEqual(len(names), len(set(names)))


if __name__ == '__main__':
    unittest.main()
