import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import event_match as em
from lab.scanners import engine as scanners


def kalshi_event(ticker='KXNFLGAME-26SEP27SEAWAS', sides=(('WAS', 'Washington', '0.25', '0.27'), ('SEA', 'Seattle', '0.73', '0.75')),
                 close='2026-09-29T17:00:00Z'):
    return {'event_ticker': ticker, 'markets': [
        {'ticker': f'{ticker}-{c}', 'yes_sub_title': n, 'title': f'{n} wins', 'yes_bid_dollars': b, 'yes_ask_dollars': a,
         'close_time': close, 'market_type': 'binary'} for c, n, b, a in sides]}


def poly_market(slug='nfl-sea-was-2026-09-27', outcomes=('Seahawks', 'Commanders'), start='2026-09-27 17:00:00+00'):
    return {'slug': slug, 'outcomes': json.dumps(list(outcomes)), 'clobTokenIds': json.dumps(['tok0', 'tok1']),
            'sportsMarketType': 'moneyline', 'gameStartTime': start}


NFL_TEAMS = em.team_names([{'name': 'Seattle Seahawks', 'alias': 'Seahawks'}, {'name': 'Washington Commanders', 'alias': 'Commanders'},
                           {'name': 'New York Jets', 'alias': 'Jets'}, {'name': 'New York Giants', 'alias': 'Giants'}])


class Names(unittest.TestCase):
    def test_prefix_words_in_order(self):
        self.assertTrue(em.name_match('Los Angeles D', 'Los Angeles Dodgers'))
        self.assertFalse(em.name_match('Los Angeles D', 'Los Angeles Angels'))
        self.assertTrue(em.name_match('Michigan St.', 'Michigan State Spartans'))
        self.assertTrue(em.name_match('Montreal', 'Montréal Canadiens'))
        self.assertFalse(em.name_match('New York J', 'New York Giants'))
        self.assertFalse(em.name_match('Yunchaokete Bu', 'Bu Yunchaokete'))
        self.assertTrue(em.name_match('Yunchaokete Bu', 'Bu Yunchaokete', ordered=False))
        self.assertFalse(em.name_match('John John', 'John Isner', ordered=False))  # each word needs its own match

    def test_team_table_handles_both_layouts_and_drops_collisions(self):
        t = em.team_names([{'name': 'Dallas Cowboys', 'alias': 'Cowboys'}, {'name': 'Rams', 'alias': 'Fordham'},
                           {'name': 'Tigers', 'alias': 'LSU'}, {'name': 'Tigers', 'alias': 'Clemson'}])
        self.assertEqual(t['cowboys'], 'Dallas Cowboys')
        self.assertEqual(t['fordham'], 'Fordham Rams')
        self.assertNotIn('tigers', t)  # two schools share it: ambiguous
        self.assertEqual(t['lsu'], 'LSU Tigers')
        nhl = em.team_names([{'name': 'Jets', 'alias': 'Jets'}], em.STATIC_TEAMS['nhl'])
        self.assertEqual(nhl['jets'], 'Winnipeg Jets')  # the static table wins over the nickname-only row

    def test_dates_and_slugs(self):
        self.assertEqual(em.kalshi_event_date('KXNFLGAME-26SEP27CARCLE'), date(2026, 9, 27))
        self.assertEqual(em.kalshi_event_date('KXMLBGAME-26SEP251840PITDET'), date(2026, 9, 25))
        self.assertEqual(em.kalshi_start_hhmm('KXMLBGAME-26SEP251840PITDET'), '1840')
        self.assertIsNone(em.kalshi_start_hhmm('KXNFLGAME-26SEP27CARCLE'))
        self.assertIsNone(em.kalshi_event_date('KXNFLGAME-26XYZ27CARCLE'))
        self.assertEqual(em.parse_game_slug('mlb-nyy-bos-2026-07-04-game2'),
                         {'league': 'mlb', 'codes': ['nyy', 'bos'], 'date': date(2026, 7, 4), 'game': 'game2'})
        self.assertIsNone(em.parse_game_slug('nfl-sea-was-2026-09-27-spread-away-1pt5'))


class Matching(unittest.TestCase):
    def setUp(self):
        self.k = em.kalshi_game(kalshi_event(), 'nfl')
        self.p = em.poly_game(poly_market(), NFL_TEAMS)

    def test_game_matches_with_crossed_order(self):
        m, why = em.match_game(self.k, [self.p])
        self.assertEqual(why, 'ok')
        self.assertEqual(m['mapping'], {0: 1, 1: 0})  # Kalshi Washington = Polymarket outcome 1 (Commanders)

    def test_wrong_date_or_league_or_team_is_rejected(self):
        self.assertIsNone(em.match_game(self.k, [em.poly_game(poly_market(slug='nfl-sea-was-2026-09-28'), NFL_TEAMS)])[0])
        self.assertIsNone(em.match_game(self.k, [dict(self.p, league='cfb')])[0])
        other = em.poly_game(poly_market(slug='nfl-sea-nyj-2026-09-27', outcomes=('Seahawks', 'Jets')), NFL_TEAMS)
        self.assertEqual(em.match_game(self.k, [other]), (None, 'no Polymarket game'))

    def test_codes_alone_are_not_enough(self):
        sides = [{'code': 'was', 'name': 'Some Club'}, {'code': 'sea', 'name': 'Other Club'}]
        self.assertEqual(em.match_sides(self.k['sides'], sides), (None, 'codes only, no name confirmation'))

    def test_same_city_teams_are_ambiguous(self):
        k = [{'code': 'X1', 'name': 'New York'}, {'code': 'X2', 'name': 'New York'}]
        p = [{'code': 'nyj', 'name': 'New York Jets'}, {'code': 'nyg', 'name': 'New York Giants'}]
        self.assertEqual(em.match_sides(k, p)[1], 'ambiguous')

    def test_doubleheader_needs_equal_start_time(self):
        k = em.kalshi_game(kalshi_event('KXMLBGAME-26JUL041310NYYBOS', (('NYY', 'New York Y', '.4', '.42'), ('BOS', 'Boston', '.58', '.6'))), 'mlb')
        mk = lambda slug, start: em.poly_game(poly_market(slug, ('New York Yankees', 'Boston Red Sox'), start))
        g1, g2 = mk('mlb-nyy-bos-2026-07-04', '2026-07-04 17:10:00+00'), mk('mlb-nyy-bos-2026-07-04-game2', '2026-07-04 23:05:00+00')
        m, why = em.match_game(k, [g1, g2])
        self.assertEqual(m['poly']['slug'], 'mlb-nyy-bos-2026-07-04')  # 13:10 ET = 17:10 UTC
        k2 = dict(k, start=None)
        self.assertEqual(em.match_game(k2, [g1, g2]), (None, 'several Polymarket games fit (doubleheader?)'))

    def test_yes_no_markets_and_props_are_not_games(self):
        self.assertIsNone(em.poly_game(poly_market(outcomes=('Yes', 'No'))))
        self.assertIsNone(em.poly_game(dict(poly_market(), sportsMarketType='spreads')))

    def test_candidate_slugs_use_both_orders_and_aliases(self):
        slugs = em.candidate_slugs(self.k, 'nfl', {'was': 'wsh'})
        self.assertIn('nfl-sea-was-2026-09-27', slugs)
        self.assertIn('nfl-wsh-sea-2026-09-27', slugs)


class Probabilities(unittest.TestCase):
    def test_devig(self):
        p = em.devig([1 / 1.8, 1 / 2.1])  # 103.2% book
        self.assertAlmostEqual(sum(p), 1.0)
        mult = em.devig([1 / 1.8, 1 / 2.1], 'multiplicative')
        self.assertAlmostEqual(mult[0], (1 / 1.8) / (1 / 1.8 + 1 / 2.1))
        long_ = em.devig([0.9, 0.15])
        self.assertLess(long_[1], em.devig([0.9, 0.15], 'multiplicative')[1])  # power takes more margin from the longshot
        with self.assertRaises(ValueError):
            em.devig([0.5, 1.2])
        self.assertAlmostEqual(em.american_to_prob(-150), 0.6)
        self.assertAlmostEqual(em.american_to_prob(150), 0.4)

    def test_sportsbook_consensus_is_the_median_sharp_price(self):
        ev = {'home_team': 'Washington Commanders', 'away_team': 'Seattle Seahawks', 'commence_time': '2026-09-27T17:00:00Z',
              'bookmakers': [{'key': k, 'markets': [{'key': 'h2h', 'outcomes': [{'name': 'Seattle Seahawks', 'price': a},
                                                                               {'name': 'Washington Commanders', 'price': b}]}]}
                             for k, a, b in (('pinnacle', 1.33, 3.5), ('lowvig', 1.35, 3.4), ('draftkings', 1.2, 5.0))]}
        cons = em.odds_api_consensus(ev)
        self.assertAlmostEqual(sum(cons.values()), 1.0)
        self.assertTrue(0.70 < cons['Seattle Seahawks'] < 0.74)  # draftkings (not a sharp book) ignored
        k = em.kalshi_game(kalshi_event(), 'nfl')
        by_side = em.odds_for_game([ev], k)
        self.assertAlmostEqual(by_side[1], cons['Seattle Seahawks'])  # Kalshi side 1 is Seattle

    def test_stressed_fee_and_best_trade(self):
        self.assertEqual(em.stressed_fee(0.50), 0.02)   # 0.0175 rounded up to the cent
        self.assertEqual(em.stressed_fee(0.05), 0.01)   # 0.003325 -> 1c
        self.assertEqual(em.stressed_fee(0.30), 0.02)   # 0.0147 -> 2c
        side, price, fee, edge = em.best_trade(0.80, 0.70, 0.72)
        self.assertEqual((side, price, fee), ('yes', 0.72, 0.02))
        self.assertAlmostEqual(edge, 0.80 - 0.72 - 0.02)
        side, price, fee, edge = em.best_trade(0.20, 0.30, 0.32)
        self.assertEqual((side, price), ('no', 0.70))
        self.assertAlmostEqual(edge, 0.80 - 0.70 - 0.02)
        self.assertIsNone(em.best_trade(0.5, None, None))


class Scanner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()
        scanners._POLY_LISTS.clear()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()
        scanners._POLY_LISTS.clear()

    def run_scan(self, poly_bid, poly_ask, hours=6):
        scanners._POLY_LISTS.clear()  # the 30-minute list cache would keep the previous start time
        start = (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S+00')
        day = (datetime.now(timezone.utc) + timedelta(hours=hours)).astimezone(em.NY)
        ticker = f"KXNFLGAME-{day:%y}{day.strftime('%b').upper()}{day:%d}SEAWAS"
        pm = poly_market(slug=f'nfl-sea-was-{day:%Y-%m-%d}', start=start)

        def fake(url, headers=None, timeout=20):
            if url.endswith('/sports'):
                return [{'sport': 'nfl', 'series': '1'}]
            if '/teams' in url:
                return [{'name': 'Seattle Seahawks', 'alias': 'Seahawks'}, {'name': 'Washington Commanders', 'alias': 'Commanders'}]
            if 'gamma-api' in url and '/events' in url:
                return [{'markets': [pm]}] if 'series_id=1' in url else []
            if 'series_ticker=KXNFLGAME' in url:
                return {'events': [kalshi_event(ticker)]}
            return {'events': []}
        with patch.object(scanners, '_get', side_effect=fake), \
                patch.object(scanners, '_poly_books', return_value={'tok0': (poly_bid, poly_ask)}):
            return scanners.scan_event_consensus(self.con), ticker

    def test_signal_toward_polymarket_and_fair_values_published(self):
        # Polymarket: Seahawks 81-82c; Kalshi Seattle ask 75c -> buy YES Seattle, edge 0.815 - 0.75 - 0.02 = 4.5c.
        res, ticker = self.run_scan(0.81, 0.82)
        self.assertEqual(res['signals'], 1)
        s = self.con.execute("SELECT * FROM signals WHERE scanner='event_consensus'").fetchone()
        # Seattle to win: YES on the Seattle market or, at the same price, NO on the Washington market
        self.assertIn((s['market'], s['side']), [(f'{ticker}-SEA', 'yes'), (f'{ticker}-WAS', 'no')])
        self.assertEqual((s['price'], s['fee']), (0.75, 0.02))
        self.assertAlmostEqual(s['edge'], 0.815 - 0.75 - 0.02)
        fair = dict(self.con.execute("SELECT market, p_yes FROM paper_fair WHERE source='event_consensus'").fetchall())
        self.assertAlmostEqual(fair[f'{ticker}-SEA'], 0.815)
        self.assertAlmostEqual(fair[f'{ticker}-WAS'], 0.185)
        again, _ = self.run_scan(0.81, 0.82)
        self.assertEqual(again['signals'], 0)  # one signal per game per day

    def test_no_signal_when_gap_is_inside_fees_or_polymarket_is_wide_or_game_started(self):
        self.assertEqual(self.run_scan(0.77, 0.78)[0]['signals'], 0)
        self.assertEqual(self.run_scan(0.78, 0.86)[0]['signals'], 0)   # 8c-wide Polymarket book: no reference
        self.assertEqual(self.run_scan(0.81, 0.82, hours=-1)[0]['signals'], 0)  # in play: never

    def test_signals_are_shadow_only_until_the_scorecard_is_promising(self):
        from lab.predmarkets import paper_book
        self.run_scan(0.81, 0.82)
        sig = dict(self.con.execute("SELECT * FROM signals WHERE scanner='event_consensus'").fetchone())
        book = lambda t: {'yes_dollars': [], 'no_dollars': [['0.25', '100']]}
        self.assertEqual(paper_book.trade(self.con, [sig], book, {'event_consensus': 'incubating'}), [])
        self.assertEqual(len(paper_book.trade(self.con, [sig], book, {'event_consensus': 'promising'})), 1)



class Study(unittest.TestCase):
    def test_quotes_and_decision(self):
        from lab.research.studies import kalshi_polymarket as kp
        hist = [{'t': 100, 'p': 0.5}, {'t': 3700, 'p': 0.5}]
        self.assertIsNone(kp.poly_price(hist, 4000))  # stuck at 0.50 since listing: no book yet
        hist.append({'t': 7300, 'p': 0.62})
        self.assertEqual(kp.poly_price(hist, 7400), 0.62)
        self.assertIsNone(kp.poly_price(hist, 7300 + kp.POLY_STALE_S + 1))  # too old
        candles = [{'t': 3600, 'bid': 0.50, 'ask': 0.52}, {'t': 7200, 'bid': None, 'ask': 0.55}]
        self.assertEqual(kp.kalshi_quote(candles, 5000), (0.50, 0.52))
        self.assertIsNone(kp.kalshi_quote(candles, 7300))  # one-sided book
        g = {'poly_hist': [{'t': 0, 'p': 0.40}, {'t': 3600, 'p': 0.70}], 'mapping': {0: 1, 1: 0},
             'candles': [[{'t': 3600, 'bid': 0.40, 'ask': 0.42}], [{'t': 3600, 'bid': 0.58, 'ask': 0.60}]]}
        d = kp.decide(g, 3700)
        # Polymarket outcome 0 at 70c = Kalshi market 1 (ask 60c): YES there, edge 0.70 - 0.60 - 0.02
        # (or NO on Kalshi market 0 at 1 - 0.40: the same bet at the same price)
        self.assertIn((d['best']['market'], d['best']['side']), [(1, 'yes'), (0, 'no')])
        self.assertAlmostEqual(d['best']['price'], 0.60)
        self.assertAlmostEqual(d['best']['edge'], 0.08)

    def test_demo_decision_rule(self):
        from lab.research.studies import kalshi_polymarket as kp
        self.assertTrue(kp.demo_decision('no edge', {'trades': 300, 'mean_pnl': -0.05}).startswith('shadow'))
        self.assertTrue(kp.demo_decision('inconclusive', {'trades': 300, 'mean_pnl': -0.01}).startswith('shadow'))
        self.assertTrue(kp.demo_decision('inconclusive', {'trades': 40, 'mean_pnl': 0.02}).startswith('shadow'))
        self.assertTrue(kp.demo_decision('inconclusive', {'trades': 300, 'mean_pnl': 0.01}).startswith('trade'))


if __name__ == '__main__':
    unittest.main()
