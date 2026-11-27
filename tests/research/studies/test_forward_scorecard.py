"""The forward scorecard (lab/research/studies/forward_scorecard.py, E1 #2796), on synthetic valuations only.

Known answers, as the pre-registration (#2821) lists them: a sleeve equal to its replay (tracking error 0, tracks), one
shifted by a known daily shortfall (behind), a seeded epoch and an estimated-fees epoch (not trusted, no number), an
unavailable gap (one spanning observation), a selection change mid-window (the record ends), and a known MinTRL. Also:
interim reads carry no figure, the reconciliation and venue gates, a kill, a sleeve leaving the live set, the pins kept,
and the warehouse read. Nothing under lab/results is read or written."""
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research.studies import forward_scorecard as fs

START = fs.first_session()
DAYS = fs.sessions(START, fs.END)
LOOK_DAY = fs.LOOK_ON


def valuation(day, nav, *, sleeve='etf-sma-trend', status='reconciled', h='h1', tier='incubation', venue=None,
              reason=None, fee_basis=None, killed=False, session='close'):
    r = {'id': f'run-{day}:{sleeve}', 'at': f'{day}T21:00:00+00:00', 'date': day, 'session': session, 'sleeve': sleeve,
         'config': {'strategy': 's', 'hash': h}, 'tier': tier, 'status': status, 'reason': reason,
         'fill_nav': nav if status != 'unavailable' else None, 'fee_basis': fee_basis, 'killed': killed}
    if venue:
        r['venue'] = venue
    return r


def book(returns, *, days=DAYS, **kw):
    """Records for a sleeve whose fill NAV compounds ``returns`` from 1.0 on ``days[0]``."""
    navs = np.concatenate([[1.0], np.cumprod(1 + np.asarray(returns))])
    return [valuation(d, float(n), **kw) for d, n in zip(days, navs)]


def clean(days=DAYS):
    return {d: {'day': d, 'clean': True} for d in days}


def noise(seed, n, sd=0.01):
    return np.random.default_rng(seed).normal(0.0005, sd, n)


class Window(unittest.TestCase):
    def test_the_window_opens_on_the_first_session_after_the_merge(self):
        self.assertEqual(START, '2026-11-16')  # #2821 merged on Saturday 2026-11-14
        self.assertEqual(DAYS[-1], '2027-03-31')
        self.assertNotIn('2026-11-26', DAYS)  # Thanksgiving

    def test_an_unavailable_gap_is_one_spanning_observation(self):
        recs = [valuation(DAYS[0], 1.0), valuation(DAYS[1], None, status='unavailable'), valuation(DAYS[2], 1.02),
                valuation(DAYS[3], 1.0098)]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        obs = fs.observations(rec['points'])
        self.assertEqual([(a, b) for a, b, _ in obs], [(DAYS[0], DAYS[2]), (DAYS[2], DAYS[3])])
        self.assertAlmostEqual(obs[0][2], 0.02)
        self.assertAlmostEqual(obs[1][2], -0.01)

    def test_records_before_the_window_are_not_part_of_it(self):
        recs = [valuation('2026-11-13', 1.0, status='inception'), valuation(DAYS[0], 1.01), valuation(DAYS[1], 1.02)]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        self.assertEqual(rec['start'], START)
        self.assertEqual([p['date'] for p in rec['points']], DAYS[:2])

    def test_a_sleeve_that_starts_later_enters_from_its_inception(self):
        recs = [valuation(DAYS[5], 1.0, status='inception', reason='new sleeve, starts flat'), valuation(DAYS[6], 1.01)]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        self.assertEqual(rec['start'], DAYS[5])
        self.assertFalse(rec['seeded'])


class RecordEnds(unittest.TestCase):
    def test_a_selection_change_mid_window_ends_the_record(self):
        recs = book([0.001] * 9, days=DAYS[:10])[:6] + book([0.001] * 3, days=DAYS[6:10], h='h2')[1:]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START, pin={'hash': 'h1', 'tier': 'incubation'})
        self.assertEqual(rec['points'][-1]['date'], DAYS[5])
        self.assertEqual(rec['end'], DAYS[5])
        self.assertIn('selected configuration changed', rec['ended'])

    def test_a_tier_change_ends_the_record(self):
        recs = book([0.001] * 4, days=DAYS[:5])[:3] + [valuation(DAYS[3], 1.003, tier='promoted')]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        self.assertEqual(rec['end'], DAYS[2])
        self.assertIn('tier', rec['ended'])

    def test_a_window_start_off_the_pin_gives_no_record(self):
        rec = fs.sleeve_record(book([0.001] * 5, days=DAYS[:6], h='other'), 'etf-sma-trend', START,
                               pin={'hash': 'h1', 'tier': 'incubation'})
        self.assertEqual(rec['points'], [])
        self.assertTrue(rec['ended'].startswith(fs.NOT_PINNED))

    def test_a_kill_ends_the_record_at_that_session(self):
        recs = book([0.001] * 3, days=DAYS[:4])
        recs[2]['killed'] = True
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        self.assertEqual(rec['end'], DAYS[2])
        self.assertEqual(len(rec['points']), 3)
        tr = fs.trust(rec, DAYS[-1], clean())
        self.assertEqual(tr['window_sessions'], 3)  # counted to the kill, not to the end of the window

    def test_a_new_epoch_in_the_window_is_not_part_of_it(self):
        recs = book([0.001] * 3, days=DAYS[:4]) + [valuation(DAYS[4], 1.0, status='inception',
                                                             reason='new sleeve, starts flat')]
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        self.assertEqual(rec['points'][-1]['date'], DAYS[3])
        self.assertEqual(rec['end'], DAYS[3])
        self.assertIn('new epoch', rec['ended'])
        self.assertEqual(fs.trust(rec, DAYS[-1], clean())['window_sessions'], 4)

    def test_a_pause_in_the_window_ends_the_record_at_that_session(self):
        recs = book([0.001] * 9, days=DAYS[:10])
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START, pause={'decided': DAYS[4], 'venue': 'alpaca'})
        self.assertEqual((rec['end'], rec['ended']), (DAYS[4], f'paused on {DAYS[4]} (alpaca)'))
        other = fs.sleeve_record(recs, 'etf-sma-trend', START, pause={'decided': DAYS[4], 'venue': 'bybit'})
        self.assertIsNone(other['ended'])  # a pause on another venue
        anywhere = fs.sleeve_record(recs, 'etf-sma-trend', START, pause={'decided': DAYS[4]})
        self.assertEqual(anywhere['ended'], f'paused on {DAYS[4]} (alpaca)')  # no venue: paused on every venue
        bybit = fs.sleeve_record(book([0.001] * 9, days=DAYS[:10], venue='bybit'), 'etf-sma-trend', START,
                                 pause={'decided': DAYS[4]})
        self.assertEqual(bybit['ended'], f'paused on {DAYS[4]} (bybit)')  # it was read as Alpaca-only before

    def test_a_pause_in_force_before_the_window_ends_the_record_at_the_start(self):
        """#2930: tokenized-gap was paused on 2026-11-15, the day before the window opened; it is not scored as a
        flat book to 2027-03-31 but has a record of zero sessions."""
        recs = book([0.0] * 9, days=DAYS[:10], sleeve='tokenized-gap')
        pause = {'decided': '2026-11-15', 'by': 'user'}
        rec = fs.sleeve_record(recs, 'tokenized-gap', START, pause=pause)
        self.assertEqual((rec['points'], rec['start']), ([], None))
        self.assertEqual(rec['ended'], f'paused on 2026-11-15 (alpaca), before the window starts on {START}')
        res = fs.scorecard(recs, clean(), lambda n: None, {}, lambda *a: 0, DAYS[12], pauses={'tokenized-gap': pause})
        row = next(r for r in res['rows'] if r['sleeve'] == 'tokenized-gap')
        self.assertEqual((row['status'], row['reasons']), ('no record', [rec['ended']]))
        self.assertEqual((row['counts']['window_sessions'], row['counts']['observations']), (0, 0))
        bybit = fs.sleeve_record(book([0.0] * 9, days=DAYS[:10], venue='bybit'), 'etf-sma-trend', START,
                                 pause={'decided': '2026-10-24', 'venue': 'alpaca'})
        self.assertIsNone(bybit['ended'])  # paused on Alpaca before the window, trading on Bybit in it

    def test_an_undated_record_before_the_window_is_not_part_of_it(self):
        skipped = valuation(None, None, status='unavailable', h='old')
        skipped['at'] = '2026-11-10T21:00:00+00:00'
        recs = [valuation('2026-11-09', 1.0, status='inception', reason='new sleeve, starts flat', h='old'), skipped] +             book([0.001] * 4, days=DAYS[:5])
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START, pin={'hash': 'h1', 'tier': 'incubation'})
        self.assertIsNone(rec['ended'])
        self.assertEqual((rec['undated'], len(rec['points'])), (0, 5))

    def test_a_pinned_sleeve_that_left_the_live_set_ends_at_its_last_valuation(self):
        recs = book([0.001] * 9, days=DAYS[:10])
        pins = {'etf-sma-trend': {'hash': 'h1', 'tier': 'incubation', 'selected': {}}}
        res = fs.scorecard(recs, clean(), lambda n: None, pins, lambda *a: None, '2026-12-31', current=set())
        r = next(x for x in res['rows'] if x['sleeve'] == 'etf-sma-trend')
        self.assertEqual(r['ended'], fs.LEFT)
        self.assertEqual(r['window'], [START, DAYS[9]])
        self.assertEqual(r['counts']['window_sessions'], 10)


class Trust(unittest.TestCase):
    def test_a_seeded_epoch_is_modelled_and_not_trusted(self):
        recs = book([0.001] * 59, days=DAYS[:60])
        recs[0].update(status='inception', reason='seeded from account positions pro rata by targets')
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        tr = fs.trust(rec, DAYS[59], clean())
        self.assertEqual(tr['basis'], 'modelled')
        self.assertFalse(tr['trusted'])

    def test_estimated_fees_make_the_basis_modelled_and_the_look_shows_no_number(self):
        recs = book([0.001] * 59, days=DAYS[:60])
        recs[10]['fee_basis'] = ['schedule 25bp']
        rec = fs.sleeve_record(recs, 'etf-sma-trend', START)
        pred = {'source': None, 'reason': 'no prediction'}
        r = fs.row('etf-sma-trend', rec, DAYS[59], clean(), pred, None, 3, look=True,
                   comparators={'tbill': lambda a, b: 0.0})
        self.assertEqual((r['basis'], r['status'], r['figures']), ('modelled', 'not trusted', 'not trusted: no number'))

    def test_valued_under_90_percent_is_not_trusted(self):
        recs = book([0.001] * 19, days=DAYS[:20])
        for i in (3, 4, 5):
            recs[i].update(status='unavailable', fill_nav=None)
        tr = fs.trust(fs.sleeve_record(recs, 'etf-sma-trend', START), DAYS[19], clean())
        self.assertEqual(tr['valued_sessions'], 17)
        self.assertFalse(tr['trusted'])  # 17 / 20 = 85%

    def test_reconciled_under_80_percent_is_not_trusted_and_80_is(self):
        rec = fs.sleeve_record(book([0.001] * 9, days=DAYS[:10]), 'etf-sma-trend', START)
        v = clean(DAYS[:10])
        v[DAYS[0]]['clean'] = v[DAYS[1]]['clean'] = False
        self.assertTrue(fs.trust(rec, DAYS[9], v)['trusted'])
        v[DAYS[2]]['clean'] = False
        tr = fs.trust(rec, DAYS[9], v)
        self.assertEqual(tr['clean_sessions'], 7)
        self.assertFalse(tr['trusted'])

    def test_no_verdicts_or_another_venue_is_not_trusted(self):
        rec = fs.sleeve_record(book([0.001] * 9, days=DAYS[:10]), 'etf-sma-trend', START)
        self.assertIn('#2816', fs.trust(rec, DAYS[9], None)['reasons'][0])
        days = fs.sessions(START, '2026-11-30', crypto=True)
        rec = fs.sleeve_record(book([0.001] * (len(days) - 1), days=days, venue='bybit', session='crypto',
                                    sleeve='crypto-trend'), 'crypto-trend', START)
        tr = fs.trust(rec, days[-1], clean(days))
        self.assertEqual(tr['window_sessions'], len(days))  # a daily book: every calendar day
        self.assertIn('#2751', tr['reasons'][0])


class Prediction(unittest.TestCase):
    def test_min_trl_has_the_known_value(self):
        self.assertAlmostEqual(fs.min_trl(0.1), 1 + 1.005 * (1.645 / 0.1) ** 2)
        self.assertIsNone(fs.min_trl(0.0))
        self.assertIsNone(fs.min_trl(-0.2))

    def test_sessions_still_needed_converts_a_daily_file_to_sessions(self):
        result = {'holdout': {'at': 'x', 'stress': {'sr_per_period': 0.1, 'sharpe': 0.1 * math.sqrt(365),
                                                     'max_dd': -0.3, 'vol': 0.3, 'end': '2026-09-25'}}}
        pred = fs.prediction(result, 'crypto-trend')
        self.assertEqual(pred['periods_per_year'], 365)
        need = fs.sessions_needed(pred, valued=10)
        self.assertEqual(need['at_100pct'], math.ceil(fs.min_trl(0.1) * 252 / 365 - 10))
        self.assertEqual(need['at_50pct'], math.ceil(fs.min_trl(0.05) * 252 / 365 - 10))
        self.assertEqual(fs.sessions_needed(pred, valued=10 ** 6)['at_100pct'], 0)

    def test_a_daily_book_counts_its_valued_days_in_session_units(self):
        pred = {'source': 'x', 'sr_per_period': 0.1, 'periods_per_year': 365}
        need = fs.sessions_needed(pred, valued=100, record_ppy=365)
        self.assertEqual(need['at_100pct'], math.ceil((fs.min_trl(0.1) - 100) * 252 / 365))

    def test_no_holdout_or_a_non_positive_sharpe_is_no_prediction(self):
        self.assertEqual(fs.sessions_needed(fs.prediction(None, 'x'), 0)['reading'], 'no prediction')
        bad = {'holdout': {'stress': {'sr_per_period': -0.01, 'sharpe': -0.16}}}
        self.assertEqual(fs.sessions_needed(fs.prediction(bad, 'x'), 0)['reading'], 'no prediction')


class Tracking(unittest.TestCase):
    def _look(self, live_shift, n=60):
        days = DAYS[:n + 1]
        rep = pd.Series(noise(1, n), index=pd.to_datetime(days[1:]))
        live = rep.to_numpy() + live_shift + (np.random.default_rng(2).normal(0, 1e-4, n) if live_shift else 0)
        rec = fs.sleeve_record(book(live, days=days), 'etf-sma-trend', START)
        pred = {'source': 'x', 'max_dd': -0.2, 'vol': 0.15}
        stress = rep - 0.0001 + np.random.default_rng(5).normal(0, 1e-5, n)  # paying more cost: live reads ahead
        return fs.statistics(rec, 252, lambda a, b: 0.0, None, {'base': rep, 'stress': stress}, pred)

    def test_a_sleeve_equal_to_its_replay_tracks_with_zero_tracking_error(self):
        t = self._look(0.0)['tracking']
        self.assertEqual(t['reading'], 'tracks')
        self.assertAlmostEqual(t['base_cost']['tracking_error'], 0.0, places=12)
        self.assertAlmostEqual(t['base_cost']['corr'], 1.0, places=9)
        self.assertEqual(t['stress_cost']['reading'], 'ahead of the replay')

    def test_a_known_daily_shortfall_reads_behind(self):
        t = self._look(-0.001)['tracking']['base_cost']
        self.assertEqual(t['reading'], 'behind the replay')
        self.assertAlmostEqual(t['shortfall_ann'], -0.252, delta=0.01)
        self.assertLess(t['hac_t'], -2)

    def test_under_40_observations_is_insufficient(self):
        self.assertEqual(self._look(-0.001, n=30)['tracking']['reading'], 'insufficient')


class Statistics(unittest.TestCase):
    def test_excess_and_benchmark_figures_have_their_known_values(self):
        days = DAYS[:61]
        r = noise(3, 60)
        rec = fs.sleeve_record(book(r, days=days), 'etf-sma-trend', START)
        rf = 0.0001  # per span
        closes = pd.Series(np.concatenate([[100.0], 100 * np.cumprod(1 + r / 2)]), index=pd.to_datetime(days))
        s = fs.statistics(rec, 252, lambda a, b: rf, closes, None, {'source': 'x', 'max_dd': -0.1, 'vol': 0.2})
        self.assertAlmostEqual(s['fill_nav_return'], float(np.prod(1 + r) - 1))
        x = r - rf
        self.assertAlmostEqual(s['excess_tbills']['sharpe'], x.mean() / x.std(ddof=1) * math.sqrt(252))
        self.assertAlmostEqual(s['excess_benchmark']['beta'], 2.0, places=6)
        navs = np.concatenate([[1.0], np.cumprod(1 + r)])
        dd = float((navs / np.maximum.accumulate(navs) - 1).min())
        self.assertAlmostEqual(s['drawdown']['ratio_to_holdout'], dd / -0.1)
        self.assertNotIn('tracking', s)

    def test_a_span_compounds_the_replay_and_reads_the_last_close(self):
        net = pd.Series([0.01, 0.02, -0.01], index=pd.to_datetime(['2026-11-16', '2026-11-17', '2026-11-18']))
        self.assertAlmostEqual(fs.span_net(net, '2026-11-16', '2026-11-18'), 1.02 * 0.99 - 1)
        self.assertIsNone(fs.span_net(net, '2026-11-16', '2026-11-19'))
        close = pd.Series([100.0, 110.0], index=pd.to_datetime(['2026-11-13', '2026-11-17']))
        self.assertAlmostEqual(fs.span_close(close, '2026-11-15', '2026-11-18'), 0.1)


class Scorecard(unittest.TestCase):
    PINS = {'etf-sma-trend': {'hash': 'h1', 'tier': 'incubation', 'selected': {}, 'commit': 'abc'}}

    def _run(self, today, look, recs=None):
        recs = recs if recs is not None else book(noise(4, 60), days=DAYS[:61]) + \
            book([0.001] * 60, days=DAYS[:61], sleeve='ai-ratings', tier='ai')
        rep = pd.Series(noise(4, 60), index=pd.to_datetime(DAYS[1:61]))  # the gate sleeve's own returns

        def comparators(name, rec):
            return {'tbill': lambda a, b: 0.0, 'bench': None, 'replay': {'base': rep, 'stress': rep}}
        return fs.scorecard(recs, clean(), lambda n: None, self.PINS, lambda *a: 5, today,
                            current={'etf-sma-trend'}, look=look, comparators=comparators)

    def test_an_interim_read_carries_counts_and_never_a_figure(self):
        res = self._run('2027-03-01', look=False)
        self.assertEqual(res['mode'], 'interim')
        for r in res['rows']:
            self.assertEqual(r['figures'], fs.WITHHELD)
        r = next(x for x in res['rows'] if x['sleeve'] == 'etf-sma-trend')
        self.assertEqual(r['fills'], 5)
        self.assertEqual(r['counts']['valued_sessions'], 61)
        self.assertEqual(r['status'], 'not trusted')  # 61 valued of more sessions to 2027-02-28

    def test_the_look_gives_figures_to_a_trusted_gate_sleeve_and_counts_to_an_own_look_sleeve(self):
        recs = book(noise(4, 60), days=DAYS[:61]) + book([0.001] * 60, days=DAYS[:61], sleeve='ai-ratings', tier='ai')
        res = self._run(DAYS[61], look=True, recs=recs)
        gate = next(x for x in res['rows'] if x['sleeve'] == 'etf-sma-trend')
        self.assertEqual(gate['counts']['window_sessions'], 61)
        self.assertEqual(gate['status'], 'trusted')
        self.assertEqual(gate['figures']['tracking']['reading'], 'tracks')
        self.assertEqual(gate['figures']['basis'], 'broker-confirmed')
        own = next(x for x in res['rows'] if x['sleeve'] == 'ai-ratings')
        self.assertIn('its own look', own['figures'])
        ideas = next(x for x in res['rows'] if x['sleeve'] == 'ai-ideas')
        self.assertEqual(ideas['status'], 'no record')

    def test_a_comparator_short_of_the_window_is_a_look_gap(self):
        res = self._run(DAYS[61], look=True)
        self.assertEqual(fs.look_gaps(res), [])
        recs = book(noise(4, 60), days=DAYS[:61])
        short = fs.scorecard(recs, clean(), lambda n: None, self.PINS, lambda *a: None, DAYS[61],
                             current={'etf-sma-trend'}, look=True,
                             comparators=lambda n, r: {'tbill': lambda a, b: None, 'bench': None,
                                                       'replay': {'base': pd.Series(dtype=float)}})
        self.assertEqual(fs.look_gaps(short), ['etf-sma-trend excess_tbills', 'etf-sma-trend tracking base_cost'])

    def test_no_valuation_series_is_blocked(self):
        res = fs.scorecard(None, None, lambda n: None, self.PINS, lambda *a: None, '2026-11-15')
        self.assertTrue(all(r['status'] == 'blocked' for r in res['rows']))
        self.assertEqual({r['sleeve'] for r in res['rows']}, {'etf-sma-trend'} | set(fs.OWNED))

    def test_excluded_sleeves_never_get_a_row(self):
        recs = book([0.001] * 5, days=DAYS[:6], sleeve='treasury')
        res = fs.scorecard(recs, None, lambda n: None, {}, lambda *a: None, '2026-12-01')
        self.assertNotIn('treasury', {r['sleeve'] for r in res['rows']})


class Stores(unittest.TestCase):
    def test_pins_are_kept_once_recorded(self):
        class Exp:
            name, strategy, universe, fixed, tier = 'etf-sma-trend', 'sma_trend', ['SPY'], {'window': 9}, 'incubation'
        prev = {'etf-sma-trend': {'hash': 'old'}}
        self.assertEqual(fs.pins(prev, 'now', [Exp()]), prev)

    def test_the_warehouse_read_keeps_the_last_record_per_id(self):
        import duckdb
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'w.duckdb'
            con = duckdb.connect(str(path))
            con.execute('CREATE SCHEMA desk')
            con.execute('CREATE TABLE desk.records (id INTEGER, stream TEXT, body TEXT)')
            rows = [(1, 'valuations', json.dumps({'id': 'a', 'fill_nav': 1.0})), (2, 'activity', json.dumps({'id': 'z'})),
                    (3, 'valuations', json.dumps({'id': 'a', 'fill_nav': 2.0}))]
            con.executemany('INSERT INTO desk.records VALUES (?, ?, ?)', rows)
            con.execute('CREATE SCHEMA meta')
            con.execute("CREATE TABLE meta.sources AS SELECT 'desk' AS name, 'k.tar.gz' AS backup_key, 't' AS built_at")
            con.close()
            self.assertEqual(fs.records_from_warehouse(path), [{'id': 'a', 'fill_nav': 2.0}])
            self.assertEqual(fs.warehouse_built(path), {'backup_key': 'k.tar.gz', 'built_at': 't'})
            self.assertIsNone(fs.fills_from_warehouse(path, 'x', START, fs.END))  # no ledger view in this warehouse
        self.assertIsNone(fs.records_from_warehouse(Path(d) / 'missing.duckdb'))

    def test_verdicts_are_read_with_a_sha256_per_file(self):
        with tempfile.TemporaryDirectory() as d:
            body = json.dumps({'day': '2026-11-16', 'clean': True}).encode()
            (Path(d) / '2026-11-16.json').write_bytes(body)
            verdicts, shas = fs.read_verdicts(Path(d))
        self.assertTrue(verdicts['2026-11-16']['clean'])
        self.assertEqual(shas, [{'file': '2026-11-16.json', 'sha256': hashlib.sha256(body).hexdigest()}])
        self.assertEqual(fs.read_verdicts(None), (None, []))

    def test_the_owned_book_names_match_the_trader(self):
        from lab.trading import live
        self.assertEqual(set(fs.OWNED), {live.TOKENIZED_GAP_SLEEVE, live.RATINGS_SLEEVE, live.AI_SLEEVE})
        self.assertIn(live.TREASURY, fs.EXCLUDED)

    def test_the_look_is_refused_before_its_date(self):
        if fs.date.today().isoformat() < LOOK_DAY:
            with mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': '#2796'}):
                with self.assertRaisesRegex(SystemExit, LOOK_DAY):
                    fs.main(['--look'])


if __name__ == '__main__':
    unittest.main()
