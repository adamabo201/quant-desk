"""The cross-asset overview rows carry the change-pair contract (#500): what a row's change_pct measures, a separate
pre-market change while Alpaca's daily bar is still the last session, and a tape label, brief and news moves that
never read a stale pair as today's move. No network."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.desk import brief, intel, regime

PRE = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)  # Fri 08:00 ET, pre-market
REGULAR = datetime(2026, 10, 23, 15, 0, tzinfo=timezone.utc)  # Fri 11:00 ET


def snap(trade_at, price, daily=('2026-10-22', 600.0), prev=('2026-10-21', 590.0)):
    return {'latestTrade': {'p': price, 't': trade_at},
            'dailyBar': {'t': f'{daily[0]}T04:00:00Z', 'c': daily[1]},
            'prevDailyBar': {'t': f'{prev[0]}T04:00:00Z', 'c': prev[1]}}


def row(s, now, symbol='SPY'):
    price, chg = intel._change(s)
    pair = intel.change_pair(s, now)
    return {'symbol': symbol, 'label': symbol, 'price': price, 'change_pct': chg, **pair,
            'premarket_change': intel.premarket_change(s, pair)}


class PremarketChange(unittest.TestCase):
    def test_a_premarket_trade_before_the_bar_rolls_is_measured_against_the_last_close(self):
        r = row(snap('2026-10-23T11:50:00Z', 606.0), PRE)  # 07:50 ET today; the daily bar is still Thursday's
        self.assertEqual(r['pair_status'], 'stale_reference')  # change_pct is the trade against Wednesday's close
        self.assertAlmostEqual(r['change_pct'], (606 / 590 - 1) * 100)  # served as it is, never recomputed
        self.assertAlmostEqual(r['premarket_change'], 1.0)  # 606 against Thursday's 600
        self.assertAlmostEqual(intel.fresh_change(r), 1.0)

    def test_once_the_bar_rolls_change_pct_is_the_current_pair_and_there_is_no_second_figure(self):
        rolled = snap('2026-10-23T11:50:00Z', 606.0, daily=('2026-10-23', 606.0), prev=('2026-10-22', 600.0))
        r = row(rolled, PRE)
        self.assertEqual((r['pair_status'], r['change_basis']), ('valid', 'premarket_vs_prior_close'))
        self.assertIsNone(r['premarket_change'])
        self.assertAlmostEqual(intel.fresh_change(r), 1.0)

    def test_last_night_s_trade_in_the_premarket_is_no_move_at_all(self):
        r = row(snap('2026-10-22T23:00:00Z', 603.0), PRE)  # Thursday 19:00 ET, after hours
        self.assertEqual(r['pair_status'], 'stale_price')
        self.assertIsNone(r['premarket_change'])
        self.assertIsNone(intel.fresh_change(r))

    def test_regular_hours_keep_change_pct(self):
        r = row(snap('2026-10-23T14:59:00Z', 594.0, daily=('2026-10-23', 594.0), prev=('2026-10-22', 600.0)), REGULAR)
        self.assertEqual(r['pair_status'], 'valid')
        self.assertAlmostEqual(intel.fresh_change(r), -1.0)
        self.assertEqual(intel.fresh_change({'symbol': 'BTC/USD', 'change_pct': 2.0}), 2.0)  # crypto: no pair, as before


class Overview(unittest.TestCase):
    def test_every_etf_row_carries_the_pair_and_crypto_keeps_its_own(self):
        snaps = {'SPY': snap('2026-10-23T11:50:00Z', 606.0)}
        with patch.object(intel, '_snapshots', return_value=snaps), patch.object(intel, '_get', side_effect=OSError('down')):
            ov = intel.overview({}, PRE)
        rows = [r for g in ov['groups'] for r in g['rows']]
        spy = next(r for r in rows if r['symbol'] == 'SPY')
        self.assertTrue(set(intel.CHANGE_PAIR_FIELDS) <= set(spy))
        self.assertAlmostEqual(spy['premarket_change'], 1.0)
        self.assertEqual(spy['collected_at'], '2026-10-23T12:00:00+00:00')
        other = next(r for r in rows if r['symbol'] != 'SPY')
        self.assertEqual((other['pair_status'], other['premarket_change']), ('missing_price', None))

    def test_the_tape_is_the_regime_label_and_has_no_rule_of_its_own(self):
        # #2030: one market verdict. The tape (intel.sentiment, the brief's tape, the "now" focus) is the regime label's
        # word; lab.desk.intel's own SPY/VIXY/news-tone rule is gone.
        self.assertFalse(hasattr(intel, 'sentiment_label'))
        self.assertEqual(regime.tape({'regime': {'label': 'risk-on', 'score': 31}}), 'Risk-on')
        self.assertEqual(regime.tape({'regime': {'label': 'risk-off', 'score': -40}}), 'Risk-off')
        self.assertEqual(regime.tape({'regime': {'label': 'neutral', 'score': 3}}), 'Mixed')
        self.assertEqual(regime.tape({'regime': {'label': 'unknown', 'score': None}}), 'Unknown')
        self.assertEqual(regime.tape(None), 'Unknown')
        self.assertEqual(set(regime.TAPE.values()), set(brief.TAPES))  # every tape word is produced ('Quiet' was not)

    def test_the_tape_is_unknown_once_the_read_is_older_than_its_age_limit(self):
        # #2046: a stalled market read never keeps its last label as today's tape.
        read, now = {'regime': {'label': 'risk-on', 'score': 31}}, datetime(2026, 11, 9, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(regime.fresh_tape(read, '2026-11-09T14:45:00+00:00', 900, now), 'Risk-on')  # at the limit
        self.assertEqual(regime.fresh_tape(read, '2026-11-09T14:44:59+00:00', 900, now), 'Unknown')  # a second past
        self.assertEqual(regime.fresh_tape(read, '2026-11-09T14:59:00Z', 900, now), 'Risk-on')
        self.assertEqual(regime.fresh_tape(read, '2026-11-09T14:59:00', 900, now), 'Risk-on')  # naive is UTC
        for bad in (None, '', 'not a time', '2026-11-09T15:10:00+00:00'):  # missing, junk, future
            self.assertEqual(regime.fresh_tape(read, bad, 900, now), 'Unknown', bad)
        self.assertEqual(regime.fresh_tape(None, '2026-11-09T14:59:00+00:00', 900, now), 'Unknown')

    def test_the_brief_never_serves_a_stale_pair_as_today_s_cross_asset_move(self):
        stale = {**row(snap('2026-10-22T23:00:00Z', 603.0), PRE), 'label': 'S&P 500'}
        fresh = {**row(snap('2026-10-23T11:50:00Z', 606.0), PRE, 'QQQ'), 'label': 'Nasdaq 100'}
        f = brief.facts({'overview': {'groups': [{'name': 'US indices', 'rows': [stale, fresh]}]}, 'news': []},
                        {'account': {}, 'positions': []}, {}, [], [])
        self.assertEqual(f['cross_asset']['US indices'], {'S&P 500': None, 'Nasdaq 100': 1.0})



class Session(unittest.TestCase):
    def test_the_session_follows_the_nyse_calendar(self):
        at = lambda d, h, m=0: datetime(2026, 11, d, h, m, tzinfo=timezone.utc)  # November: ET is UTC-5
        self.assertEqual(intel.session(at(26, 15)), 'closed')  # Thanksgiving, 10:00 ET (was 'regular')
        self.assertEqual(intel.session(at(27, 17, 30)), 'regular')  # Black Friday 12:30 ET
        self.assertEqual(intel.session(at(27, 19)), 'after')  # 14:00 ET, after the 13:00 early close (was 'regular')
        self.assertEqual(intel.session(at(27, 22, 30)), 'closed')  # 17:30 ET, four hours after it
        self.assertEqual(intel.session(at(30, 13)), 'pre')  # an ordinary Monday, 08:00 ET
        self.assertEqual(intel.session(at(28, 15)), 'closed')  # Saturday


class StandoutWording(unittest.TestCase):
    def test_a_standout_s_move_from_an_earlier_session_says_so(self):
        last_night = {**row(snap('2026-10-22T23:00:00Z', 603.0), PRE, 'NVDA'), 'change_pct': 4.1, 'headline': 'Nvidia beats'}
        broken = {**row(snap('2026-10-23T11:50:00Z', 606.0), PRE, 'AMD'), 'change_pct': -3.0, 'headline': None,
                  'story_status': 'no causal headline found'}
        f = brief.facts({'standouts': [last_night, broken], 'news': []}, {'account': {}, 'positions': []}, {}, [], [])
        self.assertEqual((f['standouts'][0]['pair_status'], f['standouts'][0]['price_session']), ('stale_price', '2026-10-22'))
        why = [s['why'] for s in brief.compose(f)['standouts']]
        self.assertEqual(why[0], '+4.1% (on Thu Oct 22, not today): Nvidia beats')
        self.assertTrue(why[1].startswith('-3.0% (not a current move) ('), why[1])
        fresh = {'symbol': 'META', 'change_pct': 4.5, 'headline': 'Meta beats', 'pair_status': 'valid'}
        f = brief.facts({'standouts': [fresh], 'news': []}, {'account': {}, 'positions': []}, {}, [], [])
        self.assertNotIn('pair_status', f['standouts'][0])
        self.assertEqual(brief.compose(f)['standouts'][0]['why'], '+4.5%: Meta beats')


class HeldMoves(unittest.TestCase):
    """A held name's big-move alert reads its own snapshot pair, never the screener's bare change (#500)."""
    def moves(self, s, now):
        rows = [{'symbol': 'ACME', 'held': True, 'change_pct': 7.5}, {'symbol': 'OTHR', 'held': False, 'change_pct': 9.0}]
        asked = []

        def fake(headers, symbols):
            asked.append(symbols)
            return {'ACME': s}
        with patch.object(intel, '_snapshots', fake):
            out = intel.held_moves({}, now, rows)
        self.assertEqual(asked, [['ACME']])  # held names only, in one request
        return out

    def test_a_current_session_move_alerts(self):
        out = self.moves(snap('2026-10-23T14:55:00Z', 645.0, daily=('2026-10-23', 645.0), prev=('2026-10-22', 600.0)), REGULAR)
        self.assertEqual([(m['symbol'], round(m['change_pct'], 2), m['session'], m['text']) for m in out],
                         [('ACME', 7.5, '2026-10-23', 'ACME +7.5% (regular session)')])

    def test_friday_s_move_read_on_saturday_keeps_friday_s_key(self):
        saturday = datetime(2026, 10, 24, 15, 0, tzinfo=timezone.utc)  # the screener still lists Friday's movers
        out = self.moves(snap('2026-10-23T19:59:00Z', 645.0, daily=('2026-10-23', 645.0), prev=('2026-10-22', 600.0)), saturday)
        self.assertEqual([m['session'] for m in out], ['2026-10-23'])  # the alert fired on Friday is not raised again

    def test_a_stale_pair_is_no_move(self):
        tuesday = datetime(2026, 10, 27, 15, 0, tzinfo=timezone.utc)  # the snapshot still holds Friday's trade
        self.assertEqual(self.moves(snap('2026-10-23T19:59:00Z', 645.0, daily=('2026-10-23', 645.0), prev=('2026-10-22', 600.0)), tuesday), [])

    def test_a_premarket_trade_before_the_bar_rolls_is_measured_against_the_last_close(self):
        out = self.moves(snap('2026-10-23T11:50:00Z', 636.0), PRE)  # +7.8% vs Wednesday, +6.0% vs Thursday's 600
        self.assertEqual([(round(m['change_pct'], 2), m['text']) for m in out], [(6.0, 'ACME +6.0% (pre-market, vs last close)')])

    def test_a_small_fresh_move_does_not_alert_whatever_the_screener_says(self):
        self.assertEqual(self.moves(snap('2026-10-23T14:55:00Z', 606.0, daily=('2026-10-23', 606.0), prev=('2026-10-22', 600.0)), REGULAR), [])


if __name__ == '__main__':
    unittest.main()
