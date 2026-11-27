"""Risk review round 6 (PR #435): a fenced exit when the account holds less than the journal's same-side sleeves claim.
Develop nets the shortfall into the exit (it sends held -> the sum of the targets); the fenced exit must too."""
import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import live
import tests.trading.test_live as TL
from tests.trading.test_live import ShortingAlpaca, experiment, fence_marker, synthetic_panel

ORIG = live.sleeve_targets


def pinned(pins):
    """``sleeve_targets`` for the named sleeves: weights that plan exactly ``pins[name]`` shares."""
    def f(exp, prices):
        if exp.name not in pins:
            return ORIG(exp, prices)
        last = prices['close'].ffill().iloc[-1]
        cap = 100000.0 * exp.allocation
        return {s: (q + 0.5 if q > 0 else q - 0.5) * float(last[s]) / cap for s, q in pins[exp.name].items()}
    return f


class FenceShortfall(unittest.TestCase):
    trend = experiment('etf-sma-trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)
    killed = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
    tsmom = experiment('tsmom', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')

    def session(self, sleeves, exps, pins, fenced, held=20):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as st:
            st.enter_context(patch.object(live, 'STATE_DIR', Path(tmp)))
            st.enter_context(patch.object(live.data, 'panel', synthetic_panel))
            st.enter_context(patch.object(live, 'sleeve_targets', pinned(pins)))
            api = ShortingAlpaca(positions={'SPY': held})
            st.enter_context(patch.object(live, 'Alpaca', return_value=api))
            st.enter_context(patch.object(live, 'passing', return_value=exps))
            live._save({'runs': [], 'sleeves': json.loads(json.dumps(sleeves))})
            if fenced:
                (Path(tmp) / 'restore-fence.json').write_text(json.dumps(fence_marker()))
            live.run(execute=True, now=TL.RestoreFence.at(None, 10, 5))
            return [o for o in api.orders if o['symbol'] == 'SPY']

    def sleeve(self, universe, qty):
        last = float(synthetic_panel(universe)['close']['SPY'].iloc[-1])
        return {'shares': {'SPY': qty}, 'marks': {'SPY': last}, 'capital': 1e9, 'nav': 1.0, 'peak': 1.0}

    def test_a_kill_with_the_account_short_of_the_journal_sells_what_develop_sells(self):
        # trend 15 + credit-spread-equity-filter 10 (killed this session) = 25 in the journal; the account holds 20.
        sleeves = {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 15),
                   'credit-spread-equity-filter': TL.RestoreFence.killed_sleeve(None, 'SPY', 10)}
        develop = self.session(sleeves, [self.killed, self.trend], {'etf-sma-trend': {'SPY': 15}}, fenced=False)
        self.assertEqual([(o['side'], o['qty']) for o in develop], [('sell', '5')])
        fenced = self.session(sleeves, [self.killed, self.trend], {'etf-sma-trend': {'SPY': 222}}, fenced=True)
        self.assertEqual(fenced, develop)

    def test_a_trim_with_the_account_short_of_the_journal_sells_what_develop_sells(self):
        # tsmom trims 10 -> 4 while trend adds 15 -> 222; the account holds 20 of the journal's 25.
        sleeves = {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 15), 'tsmom': self.sleeve(['SPY'], 10)}
        develop = self.session(sleeves, [self.tsmom, self.trend], {'etf-sma-trend': {'SPY': 15}, 'tsmom': {'SPY': 4}},
                               fenced=False)
        self.assertEqual([(o['side'], o['qty']) for o in develop], [('sell', '1')])
        fenced = self.session(sleeves, [self.tsmom, self.trend], {'etf-sma-trend': {'SPY': 222}, 'tsmom': {'SPY': 4}},
                              fenced=True)
        self.assertEqual(fenced, develop)

    def test_the_rule_nets_the_shortfall(self):
        prior = {'killed': 6, 'small': 10, 'flip': 3, 'trend': 5, 'short': -4}
        target = {'small': 4, 'flip': -5, 'trend': 30, 'new': 7}
        self.assertEqual(live._fence_exit(8, prior, target)[0], 3)  # develop: 8 -> small 4 + trend 5 + short -4 = 5
        self.assertEqual(live._fence_exit(4, prior, target)[0], 0)  # the account already holds less than they keep
        self.assertEqual(live._fence_exit(20, prior, target)[0], 15)
        self.assertEqual(live._fence_exit(1.4925, {'a': 1.0, 'k': 0.5}, {'a': 2.0}, tolerance=0.014925)[0], 0.5)  # fees


    def test_a_one_share_kill_netted_into_an_add_still_goes_out(self):
        sleeves = {'etf-sma-trend': self.sleeve(['SPY', 'GLD'], 15),
                   'credit-spread-equity-filter': TL.RestoreFence.killed_sleeve(None, 'SPY', 1)}
        develop = self.session(sleeves, [self.killed, self.trend], {'etf-sma-trend': {'SPY': 15}}, fenced=False, held=16)
        self.assertEqual([(o['side'], o['qty']) for o in develop], [('sell', '1')])
        fenced = self.session(sleeves, [self.killed, self.trend], {'etf-sma-trend': {'SPY': 222}}, fenced=True, held=16)
        self.assertEqual(fenced, develop)

    def test_an_add_of_one_share_is_withheld(self):
        for held, want in ((10, 11), (-10, -11), (0, 1), (0, -1)):
            self.assertFalse(live._reduces(held, want), (held, want))
        for held, want in ((10, 9), (-10, -9), (1, 0), (-1, 0)):
            self.assertTrue(live._reduces(held, want), (held, want))


if __name__ == '__main__':
    unittest.main()
