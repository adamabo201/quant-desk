"""Risk review round 7 (PR #435): the fenced exit never sells more than the account holds and never crosses zero, and
it nets even a one-share shortfall, whichever side the account is on. The reconciler sends a one-share exit netted into
a withheld add, and a planned order drops the hold record, so a later cut sells only the journal's cut."""
import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.trading import live
import tests.trading.test_live as TL
import tests.trading.test_live_fence_shortfall as SF
from tests.trading.test_live import ShortingAlpaca, experiment, fence_marker, synthetic_panel


class FenceCap(unittest.TestCase):
    trend, tsmom = SF.FenceShortfall.trend, SF.FenceShortfall.tsmom
    session, sleeve = SF.FenceShortfall.session, SF.FenceShortfall.sleeve
    tsmom2 = experiment('tsmom2', 'sma_trend', ['SPY'], {'window': 50}, 0.2, 'promoted')

    def test_a_fenced_exit_never_crosses_zero(self):
        # The account holds SPY 20 = trend 50 + tsmom -30 (a long/short sleeve short the same ETF). trend cuts to 0
        # while tsmom2 opens 100: the net buy of 50 is withheld and trend's exit goes out, but only the account's 20
        # (develop goes flat first). Without the cap the fence sells 50 and crosses zero.
        sleeves = {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 50), 'tsmom': self.sleeve(['SPY'], -30)}
        exps = [self.trend, self.tsmom, self.tsmom2]
        develop = self.session(sleeves, exps, {'etf-sma-trend': {'SPY': 0}, 'tsmom': {'SPY': -30}, 'tsmom2': {'SPY': 0}},
                               fenced=False)
        self.assertEqual([(o['side'], o['qty']) for o in develop], [('sell', '20')])
        fenced = self.session(sleeves, exps, {'etf-sma-trend': {'SPY': 0}, 'tsmom': {'SPY': -30}, 'tsmom2': {'SPY': 100}},
                              fenced=True)
        self.assertEqual(fenced, develop)

    def test_the_rule_caps_at_the_position_on_both_sides(self):
        self.assertEqual(live._fence_exit(20, {'trend': 50, 'tsmom': -30}, {'tsmom': -30, 'tsmom2': 100})[0], 20)
        self.assertEqual(live._fence_exit(-20, {'trend': -50, 'tsmom': 30}, {'tsmom': 30, 'tsmom2': -100})[0], 20)
        # An account on the other side of the journal's net (long 20 against a net short 25): flat first, as develop.
        self.assertEqual(live._fence_exit(20, {'long': 5, 'short': -30}, {'short': -30})[0], 20)

    def test_a_one_share_shortfall_is_netted(self):
        self.assertEqual(live._fence_exit(19, {'killed': 10, 'trend': 10}, {'trend': 222})[0], 9)
        self.assertEqual(live._fence_exit(-19, {'killed': -10, 'trend': -10}, {'trend': -222})[0], 9)


class Calendar(ShortingAlpaca):
    """ShortingAlpaca whose calendar ends on ``days[-1]``, so one test can run the open sessions of several days."""
    days = ('2026-09-23', '2026-09-24')

    def get(self, path):
        if path.startswith('/v2/calendar'):
            return [{'date': d, 'open': '09:30', 'close': '16:00'} for d in self.days]
        return super().get(path)


def through_0924(symbols, refresh=False):
    """``synthetic_panel`` with a flat bar on 2026-09-24, so the open of 2026-09-25 has its previous session's bar."""
    panel = synthetic_panel(symbols)
    return {k: pd.concat([v, v.iloc[[-1]].set_axis([pd.Timestamp('2026-09-24')])]) for k, v in panel.items()}


def open_at(day: int, hh=10, mm=5) -> datetime:  # September 2026 in New York (UTC-4)
    return datetime(2026, 9, day, hh + 4, mm, tzinfo=timezone.utc)


class FenceFollowThrough(unittest.TestCase):
    """Fenced runs after the first one: the reconciler's one-share exit and the hold record across sessions."""
    trend, killed, tsmom = SF.FenceShortfall.trend, SF.FenceShortfall.killed, SF.FenceShortfall.tsmom
    sleeve = SF.FenceShortfall.sleeve

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch.object(live, 'STATE_DIR', self.dir))
        self.pins = {}
        self.stack.enter_context(patch.object(live, 'sleeve_targets', lambda exp, prices: SF.pinned(self.pins)(exp, prices)))

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()

    def run_at(self, api, exps, now, panel=synthetic_panel):
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel):
            return live.run(execute=True, now=now)

    def fence(self):
        (self.dir / 'restore-fence.json').write_text(json.dumps(fence_marker()))

    def test_the_reconciler_sends_a_one_share_kill_netted_into_a_withheld_add(self):
        # The open session: credit-spread-equity-filter is killed holding SPY 1 while trend adds 15 -> 222. The buy of 206 is withheld
        # and the kill's 1 share goes out, but the sale expires. The reconciler then sees the account at 16 against
        # trend's 15 (the hold record) and sends that 1 share on its own, as develop's no-add order would (16 -> 15).
        live._save({'runs': [], 'sleeves': {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 15),
                                            'credit-spread-equity-filter': TL.RestoreFence.killed_sleeve(None, 'SPY', 1)}})
        self.fence()
        self.pins = {'etf-sma-trend': {'SPY': 222}}
        api = ShortingAlpaca(positions={'SPY': 16})
        session = self.run_at(api, [self.killed, self.trend], open_at(24))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '1')])
        self.assertEqual(session['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
        self.assertEqual(live._journal()[live.FENCE_HOLDS]['shares'], {'SPY': {'etf-sma-trend': 15}})
        api.orders.clear()  # the sale expired: the account still holds 16 and nothing is working
        report = self.run_at(api, [self.killed, self.trend], open_at(24, 10, 30))
        self.assertEqual(report['session'], 'reconcile')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '1')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o.get('exit_leg')) for o in report['restore_fence']['withheld']],
                         [('SPY', 'buy', '206', {'side': 'sell', 'qty': '1', 'sleeves': {}, 'unowned': 1.0})])
        self.assertEqual(live._journal()['reconcile_tries']['SPY']['want'], 15)

    def test_a_planned_reduction_drops_the_hold_record_so_a_later_cut_sells_only_the_journals_cut(self):
        # 2026-09-23: the account holds SPY 25 = trend 15 + tsmom 10; trend's add to 222 is withheld and recorded.
        # 2026-09-24: trend 12 and tsmom 2 are a planned reduction (sell 11) with no sleeve adding: it goes out and the
        # record is dropped. (Trend at 20 would add against the record's 15, so the fence would sell tsmom's 8 instead of
        # the plan's 3: #446, tests/trading/test_live_fence_inline.py.)
        # 2026-09-25: tsmom cuts 2 -> 0 inside trend's add 12 -> 222: the fence sells tsmom's 2, as develop's no-add
        # order does. A record kept past the planned order would read trend as 15 and sell nothing.
        live._save({'runs': [], 'sleeves': {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 15), 'tsmom': self.sleeve(['SPY'], 10)}})
        self.fence()
        exps = [self.tsmom, self.trend]
        api = Calendar(positions={'SPY': 25})
        api.days = ('2026-09-22', '2026-09-23')
        self.pins = {'etf-sma-trend': {'SPY': 222}, 'tsmom': {'SPY': 10}}
        first = self.run_at(api, exps, open_at(23))
        self.assertEqual((api.orders, [(o['side'], o['qty']) for o in first['restore_fence']['withheld']]), ([], [('buy', '207')]))
        self.assertEqual(live._journal()[live.FENCE_HOLDS]['shares'], {'SPY': {'etf-sma-trend': 15}})

        api.days = ('2026-09-23', '2026-09-24')
        self.pins = {'etf-sma-trend': {'SPY': 12}, 'tsmom': {'SPY': 2}}
        second = self.run_at(api, exps, open_at(24))
        self.assertEqual([(o['side'], o['qty']) for o in api.orders], [('sell', '11')])
        self.assertEqual(second['restore_fence']['withheld'], [])
        self.assertEqual(live._journal()[live.FENCE_HOLDS]['shares'], {})  # the planned order dropped the record
        api.orders.clear()
        api.positions['SPY'] = 14  # the sale filled
        after_second = (self.dir / 'state.json').read_text()

        api.days = ('2026-09-24', '2026-09-25')
        self.pins = {'etf-sma-trend': {'SPY': 222}, 'tsmom': {'SPY': 0}}
        third = self.run_at(api, exps, open_at(25), through_0924)
        self.assertEqual([(o['side'], o['qty']) for o in api.orders], [('sell', '2')])
        self.assertEqual([(o['side'], o['qty'], o['exit_leg']) for o in third['restore_fence']['withheld']],
                         [('buy', '208', {'side': 'sell', 'qty': '2', 'sleeves': {'tsmom': 2.0}, 'unowned': 0.0})])

        # Develop from the same journal, with no fence and trend not adding: the same order.
        (self.dir / 'restore-fence.json').unlink()
        (self.dir / 'state.json').write_text(after_second)
        develop = Calendar(positions={'SPY': 14})
        develop.days = api.days
        self.pins = {'etf-sma-trend': {'SPY': 12}, 'tsmom': {'SPY': 0}}
        self.run_at(develop, exps, open_at(25), through_0924)
        self.assertEqual(develop.orders, api.orders)


if __name__ == '__main__':
    unittest.main()
