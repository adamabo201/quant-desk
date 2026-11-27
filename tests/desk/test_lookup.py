"""The stock lookup (lab.desk.lookup, #2941): one plain action per name, worded from the trader's own selection, and the
view the page reads."""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.core import desk_db
from lab.desk import lookup
from lab.ratings import store
from lab.trading import live
from tests.ratings.test_store import rating as stored_rating
from tests.trading.test_live import synthetic_panel
from tests.trading.test_ratings_sleeve import DAY, NOW, ON, PREVIOUS, names, rating

TOP = live.RATINGS_TOP_N


def book(ratings):
    return {r['symbol']: r for r in ratings}


def journal(held=None, **extra):
    j = {'sleeves': {}, **extra}
    if held:
        j['sleeves'][live.RATINGS_SLEEVE] = {'shares': dict(held)}
    return j


class Action(unittest.TestCase):
    def setUp(self):
        self.syms = names(25)  # SAA..SAY, conviction rising: SAY ranks first
        self.ratings = [rating(s, conviction=round(0.1 + 0.03 * i, 2)) for i, s in enumerate(self.syms)]
        self.universe = set(self.syms) | {'NEUT', 'UNDER', 'OLD', 'STOP', 'CUT'}

    def act(self, symbol, extra=(), j=None, on=True):
        return lookup.action(symbol, book(self.ratings + list(extra)), self.universe, j or journal(), NOW, on)

    def test_each_case_gets_its_code_and_one_sentence(self):
        cases = {
            'NONE': ('no_rating', 'No rating stored: the sleeve cannot buy it.'),
            'OUTSIDE': ('out_of_universe', 'Outside the ratings universe: shown for reading only, the sleeve never trades it.'),
            'BTC/USD': ('out_of_universe', 'Outside the ratings universe: shown for reading only, the sleeve never trades it.'),
            'UNDER': ('underweight', 'Underweight: scored only, no short.'),
            'NEUT': ('neutral', 'Neutral: the sleeve buys only Overweights.'),
            'OLD': ('stale_rating', 'Not bought: rating 23 days old: opens nothing past 14.'),
            'SAY': ('buys_next_rebalance', f'Picked at the next weekly rebalance: Overweight, ranked 1 of 26, inside '
                                           f'the top {TOP}; sized there at equal risk.'),
            'SAA': ('beyond_top', f'Not bought: Overweight, ranked 25 of 26, the sleeve holds the top {TOP}.'),
        }
        extra = [rating('OUTSIDE', conviction=1.0), rating('BTC/USD', asset='crypto', conviction=1.0),
                 rating('UNDER', 'UW', 1.0), rating('NEUT', 'N', 1.0), rating('OLD', at='2026-09-01T22:00:00Z'),
                 rating('STOP', conviction=0.05)]
        for sym, (code, text) in cases.items():
            with self.subTest(sym):
                got = self.act(sym, extra)
                self.assertEqual((got['code'], got['text']), (code, text))
        self.assertEqual(self.act('STOP', extra)['rank'], 26)  # the lowest conviction ranks last: it was never stopped

    def test_a_stopped_name_waits_for_a_newer_rating(self):
        j = journal(ai_ratings={'stopped': {'SAY': '2026-09-23T15:00:00+00:00'}})
        got = self.act('SAY', j=j)
        self.assertEqual((got['code'], got['text']), ('stopped', 'Not bought: its stop sold it: waits for a rating made after the stop.'))

    def test_a_held_name_is_kept_inside_the_top_sold_beyond_it_and_sold_at_once_when_cut(self):
        j = journal({'SAY': 10, 'SAA': 5, 'CUT': 3})
        extra = [rating('CUT', 'N')]
        self.assertEqual(self.act('SAY', extra, j)['code'], 'held')
        beyond = self.act('SAA', extra, j)
        self.assertEqual((beyond['code'], beyond['text']),
                         ('beyond_top', f'Held, but ranked 25 of 25: sold at the next weekly rebalance, the sleeve holds the top {TOP}.'))
        cut = self.act('CUT', extra, j)
        self.assertEqual((cut['code'], cut['text']), ('sells_next_session', 'Sells at the next open session: cut to N.'))

    def test_switched_off_the_sleeve_says_parked_and_what_it_would_do(self):
        got = self.act('SAY', on=False)
        self.assertEqual(got['code'], 'switch_off')
        self.assertIn('Parked', got['text'])
        self.assertEqual((got['would']['code'], got['rank'], got['of']), ('buys_next_rebalance', 1, 25))

    def test_a_latched_kill_or_an_owner_pause_says_why(self):
        j = journal(killed={live.RATINGS_SLEEVE: {'at': '2026-09-20', 'reason': 'fill NAV -15% from its peak'}})
        got = self.act('SAY', j=j)
        self.assertEqual((got['code'], got['text']), ('killed_or_paused', 'The sleeve plans nothing: fill NAV -15% from its peak.'))
        with patch.dict(live.SLEEVE_PAUSES, {live.RATINGS_SLEEVE: {'reason': 'owner pause'}}):
            self.assertEqual(self.act('SAY')['code'], 'killed_or_paused')

    def test_parity_the_trader_buys_exactly_the_names_the_lookup_says_it_picks_or_keeps(self):
        """Fails when the lookup and ``refresh_ratings_sleeve`` disagree on who is in the top N."""
        ratings = self.ratings + [rating('OLD', at='2026-09-01T22:00:00Z', conviction=1.0), rating('CUT', 'N', 1.0)]
        j = journal({'SAA': 4, 'SAY': 7, 'OLD': 2, 'CUT': 1})
        said = {s: lookup.action(s, book(ratings), self.universe, copy.deepcopy(j), NOW, True)['code']
                for s in self.universe}
        with patch.object(live.data, 'panel', synthetic_panel), patch.dict(os.environ, ON):
            out = live.refresh_ratings_sleeve(None, j, 1_000_000.0, NOW, DAY, PREVIOUS, cash=1_000_000.0,
                                              ratings=ratings, universe=self.universe)
        self.assertEqual(set(out['chosen']), {s for s, c in said.items() if c in ('buys_next_rebalance', 'held')})
        self.assertEqual(set(out['exits']) - {'SAA'}, {s for s, c in said.items() if c == 'sells_next_session'})
        self.assertEqual(said['SAA'], 'beyond_top')  # sold at the rebalance for leaving the top


class View(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con = desk_db.connect(self.dir / 'desk.sqlite')
        store.ingest(self.con, {'ratings': [stored_rating('MSFT', at='2026-09-22T22:00:00Z')]}, NOW)
        self.names = {'MSFT': {'symbol': 'MSFT', 'name': 'Microsoft Corp', 'sector': 'Technology', 'as_of': '2026-09-01'},
                      'AAPL': {'symbol': 'AAPL', 'name': 'Apple Inc', 'sector': 'Technology', 'as_of': '2026-09-01'}}

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def view(self, symbol, state=None):
        path = self.dir / 'state.json'
        if state is not None:
            path.write_text(json.dumps(state))
        j, src = lookup.state(path)
        return lookup.view(symbol, self.con, j, src, self.dir, NOW, names=self.names, trade_on=True)

    def test_a_rated_unheld_name_answers_with_its_rating_action_and_sources(self):
        v = self.view('MSFT', {'sleeves': {}})
        self.assertEqual((v['label'], v['name'], v['in_universe']), (store.LABEL, 'Microsoft Corp', True))
        self.assertEqual((v['rating']['rating'], v['rating']['thesis'], v['rating']['stale']), ('OW', 'Ahead of SPY.', False))
        self.assertEqual(v['rating']['age_days'], 1.7)
        self.assertEqual((v['action']['code'], v['action']['rank'], v['action']['of']), ('buys_next_rebalance', 1, 1))
        self.assertEqual(v['position'], {'status': 'ok', 'owners': [], 'shares': {}, 'held': False, 'ratings_sleeve': False,
                                         'source': lookup.SOURCES['position'], 'as_of': v['action']['as_of']})
        self.assertEqual(v['decisions']['status'], 'not recorded')
        self.assertEqual(v['rating_source']['as_of'], '2026-09-22T22:00:00Z')

    def test_a_held_name_shows_its_sleeves_and_todays_decision_records(self):
        rec = {'schema': 1, 'trace_id': 't1', 'decided_at': '2026-09-24T13:31:00+00:00', 'session': 'open',
               'sleeve': 'etf-sma-trend', 'status': 'decided',
               'decision': {'symbol': 'AAPL', 'unit': 'shares', 'target_qty': 5, 'prior_qty': 5, 'delta': 0, 'reason_code': 'hold'}}
        (self.dir / 'decision_trace.jsonl').write_text(json.dumps(rec) + '\n')
        v = self.view('AAPL', {'sleeves': {'etf-sma-trend': {'shares': {'AAPL': 5}}}})
        self.assertEqual((v['position']['owners'], v['position']['shares']), (['etf-sma-trend'], {'etf-sma-trend': 5}))
        self.assertEqual(v['action']['code'], 'no_rating')
        self.assertIsNone(v['rating'])
        self.assertEqual((v['decisions']['status'], v['decisions']['day']), ('recorded', '2026-09-24'))
        self.assertEqual(v['decisions']['records'][0]['reason_code'], 'hold')

    def test_an_unreadable_state_file_is_unavailable_with_its_reason_never_an_empty_book(self):
        (self.dir / 'state.json').write_text('{not json')
        v = self.view('MSFT')
        self.assertEqual(v['action']['status'], 'unavailable')
        self.assertIn('source_failed', v['action']['reason'])
        self.assertEqual(v['position']['status'], 'unavailable')
        self.assertEqual(v['rating']['rating'], 'OW')  # the rating does not depend on the state file


if __name__ == '__main__':
    unittest.main()
