import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.predmarkets import event_match as em
from lab.research.studies import parity_scorecard as study

NOW = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
EVENT = 'KXNBAGAME-26NOV18LALBOS'


def cfg(**kw) -> dict:
    return study.spec() | kw


def kalshi_event(lal=(0.40, 0.62), bos=(0.62, 0.40)) -> dict:
    def m(code, name, ya, na):
        return {'ticker': f'{EVENT}-{code}', 'yes_sub_title': name, 'yes_ask_dollars': f'{ya:.4f}',
                'no_ask_dollars': f'{na:.4f}', 'yes_ask_size_fp': '30.00', 'yes_bid_size_fp': '40.00'}
    return {'event_ticker': EVENT, 'markets': [m('LAL', 'Los Angeles L', *lal), m('BOS', 'Boston', *bos)]}


def poly_game() -> dict:
    return {'slug': 'nba-bos-lal-2026-11-18', 'league': 'nba', 'date': date(2026, 11, 18),
            'start': datetime(2026, 11, 18, 23, 0, tzinfo=timezone.utc), 'tokens': ['tb', 'tl'],
            'outcomes': ['Celtics', 'Lakers'],
            'sides': [{'code': 'bos', 'name': 'Boston Celtics'}, {'code': 'lal', 'name': 'Los Angeles Lakers'}],
            'market': {'feesEnabled': True, 'feeSchedule': {'rate': 0.05}}}


def sources(asks=None, book=None) -> study.Sources:
    return study.Sources(kalshi_events=lambda s: [kalshi_event()] if s == 'KXNBAGAME' else [],
                         poly_games=lambda lg: [poly_game()] if lg == 'nba' else [],
                         poly_asks=lambda toks: asks or {'tb': 0.50, 'tl': 0.55},
                         poly_book=lambda tok: book or {'asks': [{'price': '0.50', 'size': '12'}]},
                         clock=lambda: NOW)


def con(path=':memory:'):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c


class Costs(unittest.TestCase):
    def test_both_fees_are_stressed(self):
        self.assertAlmostEqual(em.stressed_fee(0.40), 0.02)              # ceil(0.0168) to the cent
        self.assertAlmostEqual(study.poly_fee(0.50, 0.0), 0.0125)       # fee-free market floored at 0.05
        self.assertAlmostEqual(study.poly_fee(0.50, 0.04), 0.0125)      # politics' 0.04 floored at 0.05
        self.assertAlmostEqual(study.poly_fee(0.50, 0.07), 0.0175)      # crypto keeps its own rate
        self.assertAlmostEqual(study.poly_fee(0.33, 0.05), 0.0111)      # 0.011055 rounded up to $0.0001
        self.assertAlmostEqual(study.poly_fee(0.50, float("nan")), 0.0125)  # unknown rate in a frame

    def test_net_edge_and_slippage_on_each_leg(self):
        self.assertAlmostEqual(study.net_edge(0.40, 0.50, 0.05), 1 - 0.90 - 0.02 - 0.0125)
        self.assertAlmostEqual(study.cost(0.40, 0.50, 0.05, 0.01), 0.41 + 0.51 + 0.02 + 0.0125)

    def test_a_mismatch_pays_nothing(self):
        pnl, mis = study.pair_pnl(1.0, 0.0, 0.40, 0.50, 0.05, 0.01)
        self.assertFalse(mis)
        self.assertAlmostEqual(pnl, 1 - study.cost(0.40, 0.50, 0.05, 0.01))
        for k, p in ((1.0, 1.0), (0.0, 0.0), (1.0, 0.5), (0.5, 0.0)):
            pnl, mis = study.pair_pnl(k, p, 0.40, 0.50, 0.05, 0.01)
            self.assertTrue(mis)
            self.assertAlmostEqual(pnl, -study.cost(0.40, 0.50, 0.05, 0.01))
        self.assertFalse(study.pair_pnl(0.5, 0.5, 0.40, 0.50, 0.05, 0.01)[1])  # a tie split on both venues agrees

    def test_the_rule_is_the_toml_and_the_scanner_threshold(self):
        from lab.scanners import engine
        c = cfg()
        self.assertEqual(c['min_net_edge'], engine.PARITY_MIN_NET_EDGE)
        self.assertEqual((c['slippage'], c['min_pairs'], c['look_after']), (0.01, 50, '2027-03-01'))
        self.assertEqual(c['holdout'], ['2026-11-17', '2027-02-14'])
        self.assertGreater(c['holdout'][0], c['registered'])


class Pairs(unittest.TestCase):
    def test_each_poly_outcome_gets_its_cheapest_kalshi_complement(self):
        g = em.kalshi_game(kalshi_event(lal=(0.40, 0.62), bos=(0.63, 0.38)), 'nba')
        match, why = em.match_game(g, [poly_game()])
        self.assertEqual(why, 'ok')
        pairs = {p['poly_pick']: p for p in study.game_pairs(g, match, {'tb': 0.50, 'tl': 0.55}, 0.05)}
        # Boston on Polymarket: Kalshi NO on Boston at 0.38 beats YES on Los Angeles at 0.40
        self.assertEqual((pairs['0']['kalshi_ticker'], pairs['0']['kalshi_side'], pairs['0']['kalshi_price']),
                         (f'{EVENT}-BOS', 'no', 0.38))
        self.assertEqual(pairs['0']['kalshi_size'], 40.0)  # the NO ask's size is the YES bid's
        # Los Angeles on Polymarket: YES Boston 0.63 or NO Los Angeles 0.62
        self.assertEqual((pairs['1']['kalshi_side'], pairs['1']['kalshi_price']), ('no', 0.62))
        self.assertAlmostEqual(pairs['0']['net_edge'], study.net_edge(0.38, 0.50, 0.05))

    def test_a_missing_or_crossed_ask_is_not_priced(self):
        g = em.kalshi_game(kalshi_event(), 'nba')
        match, _ = em.match_game(g, [poly_game()])
        self.assertEqual([p['poly_pick'] for p in study.game_pairs(g, match, {'tb': None, 'tl': 1.0}, 0.05)], [])


class Collect(unittest.TestCase):
    def test_first_qualifying_snapshot_is_kept_and_every_snapshot_counted(self):
        c = con()
        out = study.collect(c, cfg(), sources())
        self.assertEqual((out['matched'], out['priced'], out['qualifying'], out['new_pairs']), (1, 1, 1, 1))
        study.collect(c, cfg(), sources(asks={'tb': 0.45, 'tl': 0.55}))
        rows = study.game_rows(c, ('2026-11-17', '2026-11-30'))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r['poly_price'], r['poly_depth'], r['poly_pick'], r['source']), (0.50, 12.0, '0', 'games'))
        self.assertEqual(r['hours_to_start'], 23.0)
        f = study.frequency(c, ('2026-11-17', '2026-11-30'))
        self.assertEqual((f['priced_events'], f['qualifying_events']), (1, 1))
        self.assertEqual(f['by_league']['nba']['qualifying_snapshots'], 2)
        self.assertEqual(f['by_league']['nfl']['priced_snapshots'], 0)

    def test_below_the_edge_nothing_is_recorded(self):
        c = con()
        out = study.collect(c, cfg(), sources(asks={'tb': 0.56, 'tl': 0.55}))
        self.assertEqual((out['priced'], out['qualifying'], out['new_pairs']), (1, 0, 0))

    def test_games_too_close_to_the_start_are_not_quoted(self):
        c = con()
        out = study.collect(c, cfg(max_hours_to_start=12.0), sources())
        self.assertEqual(out['matched'], 0)

    def test_a_shake_out_pair_never_pre_empts_the_window(self):
        c = con()
        src = sources()
        src.clock = lambda: datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
        study.collect(c, cfg(), src)
        self.assertEqual(study.game_rows(c, ('2026-11-17', '2026-11-30')), [])
        study.collect(c, cfg(), sources())  # 2026-11-18: the window's first qualifying snapshot of the same event
        rows = study.game_rows(c, ('2026-11-17', '2026-11-30'))
        self.assertEqual([(r['event_ticker'], r['phase']) for r in rows], [(EVENT, 'forward')])
        self.assertEqual(study.frequency(c, ('2026-11-17', '2026-11-30'))['priced_events'], 1)

    def test_a_slow_quote_drops_the_league_snapshot(self):
        calls = iter(range(10_000))
        src = sources()
        src.clock = lambda: NOW + pd.Timedelta(seconds=61 * next(calls))  # every read 61 s after the last
        c = con()
        out = study.collect(c, cfg(), src)
        self.assertEqual(out['new_pairs'], 0)
        self.assertIn('quote gap 61s', out['errors']['nba'])
        self.assertEqual(c.execute('SELECT COUNT(*) FROM pairs').fetchone()[0], 0)

    def test_a_league_failure_is_on_its_run_row(self):
        src = sources()
        src.poly_asks = mock.Mock(side_effect=OSError('down'))
        c = con()
        out = study.collect(c, cfg(), src)
        self.assertIn('nba', out['errors'])
        self.assertIn('OSError', c.execute("SELECT error FROM runs WHERE league='nba'").fetchone()[0])

    def test_an_unread_book_leaves_depth_none(self):
        src = sources()
        src.poly_book = mock.Mock(side_effect=OSError('no book'))
        c = con()
        study.collect(c, cfg(), src)
        self.assertIsNone(study.game_rows(c, ('2026-11-17', '2026-11-30'))[0]['poly_depth'])


class Scanner(unittest.TestCase):
    def test_scanner_pairs_are_read_at_their_recorded_asks(self):
        from lab.scanners import engine
        c = con()
        engine._init_schema(c)
        meta = {'direction': 'kalshi_yes_poly_no', 'kalshi_ask': 0.40, 'poly_no_ask': 0.52, 'poly_slug': 'fed-cut',
                'net_edge': 0.03}
        c.execute("INSERT INTO signals(id,scanner,created_at,market,side,meta) VALUES('s1','probability_parity',"
                  "'2026-11-20T10:00:00+00:00','KXFED-26DEC-T4.00','yes',?)", (json.dumps(meta),))
        c.execute("INSERT INTO signals(id,scanner,created_at,market,side,meta) VALUES('s2','cross_venue',"
                  "'2026-11-20T10:00:00+00:00','KXFED-26DEC-T4.00','yes','{}')")
        rows = study.scanner_rows(c, ('2026-11-17', '2027-02-14'))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['kalshi_price'], rows[0]['poly_price'], rows[0]['poly_pick']), (0.40, 0.52, 'no'))
        self.assertIsNone(rows[0]['poly_rate'])  # no shadow leg: the 0.05 floor prices it
        self.assertEqual(study.scanner_rows(c, ('2026-11-21', '2027-02-14')), [])


def row(event, k_side='yes', pick='0', at='2026-11-20T10:00:00+00:00', source='games'):
    return {'source': source, 'event_ticker': event, 'league': 'nba', 'recorded_at': at, 'kalshi_ticker': f'{event}-A',
            'kalshi_side': k_side, 'kalshi_price': 0.40, 'kalshi_size': 30.0, 'poly_slug': event.lower(),
            'poly_pick': pick, 'poly_token': 't', 'poly_price': 0.50, 'poly_rate': 0.05, 'poly_depth': 12.0}


class Settle(unittest.TestCase):
    def kget(self, values):
        def get(ticker):
            v = values[ticker.rsplit('-', 1)[0]]
            if v == 'missing':
                raise study.NotFound(ticker)
            return {'status': 'finalized' if v is not None else 'active', 'settlement_value_dollars': v,
                    'settlement_ts': '2026-11-21T04:00:00Z', 'event_ticker': ticker.rsplit('-', 1)[0]}
        return get

    def pget(self, prices):
        return lambda slug: {'closed': prices[slug] is not None, 'outcomes': '["A", "B"]',
                             'outcomePrices': json.dumps(prices[slug] or ['0.5', '0.5']),
                             'closedTime': '2026-11-21T05:00:00Z'}

    def test_payouts_mismatch_one_sided_unsettled_and_not_served(self):
        rows = [row('E1'), row('E2'), row('E3'), row('E4'), row('E5'), row('E1', at='2026-11-20T11:00:00+00:00')]
        df = study.settle(rows, self.kget({'E1': '1.0000', 'E2': '1.0000', 'E3': None, 'E4': 'missing', 'E5': None}),
                          self.pget({'e1': ['0', '1'], 'e2': ['1', '0'], 'e3': ['0', '1'], 'e4': ['0', '1'],
                                     'e5': None})).set_index('event_ticker')
        self.assertEqual(len(df), 5)  # one pair per event, the first
        self.assertEqual((df.loc['E1', 'k_pay'], df.loc['E1', 'p_pay']), (1.0, 0.0))
        self.assertEqual(df.loc['E2', 'p_pay'], 1.0)        # both legs pay: a mismatch
        self.assertTrue(df.loc['E3', 'one_sided'])          # Polymarket paid, Kalshi has not: a mismatch
        self.assertTrue(df.loc['E4', 'not_served'])
        self.assertTrue(np.isnan(df.loc['E5', 'k_pay']) and np.isnan(df.loc['E5', 'p_pay']))  # neither: left out
        s = study.score(df.reset_index(), cfg())
        self.assertEqual((s['pairs'], s['settled'], s['unsettled'], s['mismatches'], s['not_served'], s['one_sided']),
                         (5, 4, 1, 3, 1, 1))
        self.assertEqual(s['unsettled_by_league'], {'nba': 1})
        c = study.cost(0.40, 0.50, 0.05, 0.01)
        self.assertAlmostEqual(s['mean_pnl'], ((1 - c) - 3 * c) / 4)
        self.assertEqual(s['mismatch_events'], ['E2', 'E3', 'E4'])

    def test_a_scanner_pair_and_a_game_pair_on_one_event_keep_the_first(self):
        rows = [row('E1', source='scanner', at='2026-11-20T12:00:00+00:00'), row('E1')]
        df = study.settle(rows, self.kget({'E1': '1.0000'}), self.pget({'e1': ['0', '1']}))
        self.assertEqual(list(df['source']), ['games'])

    def test_a_no_leg_pays_one_minus_the_settlement_value(self):
        df = study.settle([row('E1', k_side='no', pick='1')], self.kget({'E1': '0.0000'}), self.pget({'e1': ['1', '0']}))
        self.assertEqual((df['k_pay'].iloc[0], df['p_pay'].iloc[0]), (1.0, 0.0))

    def test_other_read_errors_stop_the_look(self):
        with self.assertRaises(OSError):
            study.settle([row('E1')], mock.Mock(side_effect=OSError('down')), self.pget({'e1': ['1', '0']}))


def settled(n, pnl_noise=True, mismatch_every=0, days=20):
    rng = np.random.default_rng(1)
    rows = []
    for i in range(n):
        r = row(f'E{i}', at=f'2026-12-{1 + i % days:02d}T10:00:00+00:00')
        r['kalshi_price'] = 0.40 + (rng.uniform(-0.03, 0.0) if pnl_noise else 0.0)
        mis = mismatch_every and i % mismatch_every == 0
        r.update(k_pay=1.0, p_pay=1.0 if mis else 0.0, not_served=False, one_sided=False,
                 k_at=datetime.fromisoformat(r['recorded_at']).timestamp() + 86400, p_at=None)
        rows.append(r)
    return pd.DataFrame(rows)


class Verdict(unittest.TestCase):
    def test_bar(self):
        c = cfg()
        s = study.score(settled(60), c)
        self.assertGreater(s['mean_pnl'], 0)
        self.assertEqual(study.verdict(s, 0.04, c)[0], 'edge')
        self.assertEqual(study.verdict(s, None, c)[0], 'no edge')          # no cash rate, no pass
        self.assertEqual(study.verdict(study.score(settled(49), c), 0.04, c)[0], 'inconclusive')
        self.assertEqual(study.verdict(study.score(settled(60, mismatch_every=5), c), 0.04, c)[0], 'no edge')

    def test_capacity_and_hold(self):
        s = study.score(settled(60), cfg())
        self.assertAlmostEqual(s['mean_hold_days'], 1.0)
        self.assertAlmostEqual(s['capacity_usd'], 12 * s['mean_pnl'] * 60)  # min(30 Kalshi, 12 Polymarket) contracts


class StatusAndLook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = self.tmp / study.STORE
        study.collect(con(self.store), cfg(), sources())

    def test_status_is_counts_only(self):
        out = study.status(self.store, None, cfg(), today=date(2026, 11, 20))
        text = json.dumps(out)
        self.assertEqual(out['games']['qualifying_events'], 1)
        for word in ('pnl', 'pay', 'price"', 'edge', 'mismatch', 'roc', 'outcome"'):  # "priced" counts are fine
            self.assertNotIn(word, text.replace('no outcome or P&L', ''))
        self.assertIsNone(out['scanner_pairs'])
        self.assertIn('not started', study.status(self.store, None, cfg(), today=date(2026, 11, 16))['note'])

    def test_look_before_its_date_is_refused_and_a_forced_one_fails(self):
        with self.assertRaises(SystemExit):
            study.look({}, cfg(), self.store, None, False, today=date(2027, 2, 28))
        kget = lambda t: {'status': 'finalized', 'settlement_value_dollars': '1.0000', 'event_ticker': EVENT}  # noqa: E731
        pget = lambda s: {'closed': True, 'outcomes': '["Celtics", "Lakers"]', 'outcomePrices': '["0", "1"]'}  # noqa: E731
        bills = pd.Series(0.04, index=pd.date_range('2026-11-10', '2027-02-20'))
        with mock.patch.object(study.registry, 'append_trials') as trials, \
                mock.patch.object(study.registry, 'provenance_start', return_value=(None, 'test')), \
                mock.patch.object(study.cash_hurdle, 'tbill', return_value=bills):
            res = study.look({}, cfg(), self.store, None, True, today=date(2027, 2, 28), kget=kget, pget=pget)
            self.assertTrue(res['holdout']['early_look'])
            self.assertEqual(res['verdict'], 'no edge')
            self.assertEqual(res['holdout']['selected']['settled'], 1)
            self.assertEqual(trials.call_count, 1)
            with self.assertRaises(SystemExit):
                study.look(res, cfg(), self.store, None, False, today=date(2027, 3, 2), kget=kget, pget=pget)

    def test_no_t_bill_rate_stops_the_look_before_a_trial(self):
        with mock.patch.object(study.registry, 'append_trials') as trials, \
                mock.patch.object(study.registry, 'provenance_start', return_value=(None, 'test')), \
                mock.patch.object(study.cash_hurdle, 'tbill', return_value=pd.Series(dtype=float)), \
                self.assertRaises(SystemExit):
            study.look({}, cfg(), self.store, None, False, today=date(2027, 3, 2))
        trials.assert_not_called()

    def test_scanner_pairs_are_reported_beside_the_bar_not_in_it(self):
        from lab.scanners import engine
        scanners = self.tmp / 'scanners.sqlite'
        c = con(scanners)
        engine._init_schema(c)
        meta = {'direction': 'kalshi_yes_poly_no', 'kalshi_ask': 0.40, 'poly_no_ask': 0.52, 'poly_slug': 'fed-cut'}
        c.execute("INSERT INTO signals(id,scanner,created_at,market,side,meta) VALUES('s1','probability_parity',"
                  "'2026-11-20T10:00:00+00:00','KXFED-26DEC-T4.00','yes',?)", (json.dumps(meta),))
        c.commit()

        def kget(t):
            return {'status': 'finalized', 'settlement_value_dollars': '1.0000', 'event_ticker': t.rsplit('-', 1)[0]}

        def pget(s):
            names = '["Yes", "No"]' if s == 'fed-cut' else '["Celtics", "Lakers"]'
            return {'closed': True, 'outcomes': names, 'outcomePrices': '["1", "0"]' if s == 'fed-cut' else '["0", "1"]'}

        bills = pd.Series(0.04, index=pd.date_range('2026-11-10', '2027-02-20'))
        with mock.patch.object(study.registry, 'append_trials'), \
                mock.patch.object(study.registry, 'provenance_start', return_value=(None, 'test')), \
                mock.patch.object(study.cash_hurdle, 'tbill', return_value=bills):
            res = study.look({}, cfg(), self.store, scanners, False, today=date(2027, 3, 2), kget=kget, pget=pget)
        self.assertEqual(res['holdout']['selected']['settled'], 1)          # the one game pair
        self.assertEqual(res['holdout']['scanner_pairs']['settled'], 1)
        self.assertEqual(res['holdout']['scanner_pairs']['mismatches'], 0)  # Kalshi YES + Polymarket NO paid $1

    def test_the_look_needs_its_review(self):
        with mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': ''}), self.assertRaises(SystemExit):
            study.main(['--look', '--desk', str(self.tmp)])


if __name__ == '__main__':
    unittest.main()
