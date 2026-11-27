"""The post-restore entry fence (#373) on the demo perps (#467), through the fake-HTTP OKX demo harness; no network.

While ``lab.trading.live.restore_fence`` reports a fence, ``perps.cycle`` sends only orders that bring a position closer to zero:
nothing opens, grows or flips (a flip is clipped to close the position), the same rule the Alpaca paths follow. The
mirror follows the restored journal's sleeve weights, so without the fence it could open positions from stale state."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import live, perps
from lab.core.backup import FENCE_SCHEMA
from lab.venues import Position
from tests.trading.test_perps import BOOKS, INSTRUMENTS, NOW
from tests.trading.test_perps_qa import _Okx

MARKER = {'schema': FENCE_SCHEMA, 'status': 'restored', 'fenced_at': '2026-10-05T09:00:00+00:00',
          'restored_at': '2026-10-05T09:05:00+00:00',
          'backup': {'key': 'daily/2026-10-05.tar.gz', 'created_at': '2026-10-05T03:00:00+00:00'}}
# BTC opens (sell 2), ETH covers a short (-3 -> 0), SOL flips (+2 -> -5); GROW: ETH's short grows (-3 -> -5)
EXPOSURE = {'BTC-USD': 0.02, 'SOL-USD': 5.0}
GROW = {'ETH-USD': 0.5}
HELD = [Position('ETH/USDT:USDT', -3.0, 'perp'), Position('SOL/USDT:USDT', 2.0, 'perp')]


class PerpsRestoreFence(_Okx):
    def setUp(self):
        super().setUp()
        self.state = Path(self.tmp.name) / 'lab-live'
        self.state.mkdir()
        self.positions = list(HELD)
        for p in (patch.object(live, 'STATE_DIR', self.state), patch.dict(os.environ, {'STAGING': '0'}),
                  patch.object(self.okx, 'instruments', return_value=INSTRUMENTS),
                  patch.object(self.okx, 'positions', side_effect=lambda: self.positions),
                  patch.object(self.okx, 'book', side_effect=lambda symbol: BOOKS.get(perps.product_of(symbol)))):
            p.start()
            self.patches.append(p)

    def fence(self, doc=MARKER):
        (self.state / live.RESTORE_FENCE).write_text(json.dumps(doc))

    def go(self, exposure=EXPOSURE, journal=None, execute=True):
        self.http.sent.clear()
        out = perps.cycle(execute=execute, now=NOW, okx=self.okx, exposure_fn=lambda now: (dict(exposure), set(), None),
                          journal=journal or {'runs': [], 'sleeves': {}})
        return out, [(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()]

    def test_while_fenced_only_orders_that_shrink_a_position_go_out(self):
        out, sent = self.go()
        self.assertNotIn('restore_fence', out)
        self.assertEqual(sorted(sent), [('BTC-USDT-SWAP', 'sell', '2', None), ('ETH-USDT-SWAP', 'buy', '3', True),
                                        ('SOL-USDT-SWAP', 'sell', '7', None)])
        _, sent = self.go(GROW)
        self.assertEqual(sorted(sent), [('ETH-USDT-SWAP', 'sell', '2', None), ('SOL-USDT-SWAP', 'sell', '2', True)])
        self.fence()
        out, sent = self.go()
        # the open waits; the flip is clipped to close the long; the cover goes out as before
        self.assertEqual(sorted(sent), [('ETH-USDT-SWAP', 'buy', '3', True), ('SOL-USDT-SWAP', 'sell', '2', True)])
        rows = {r['product']: r for r in out['trades']}
        self.assertEqual(rows['BTC-USD']['side'], 'hold')
        self.assertIn('restore fence', rows['BTC-USD']['status'])
        self.assertTrue(all(r.get('reduce_only') for r in out['trades'] if r.get('side') in ('buy', 'sell')))
        fence = out['restore_fence']
        self.assertEqual(fence['withheld'], ['BTC-USD'])
        self.assertIn('daily/2026-10-05.tar.gz', fence['reason'])
        self.assertIsNone(fence['error'])
        # the add to the short waits; the close of the long goes out
        out, sent = self.go(GROW)
        self.assertEqual(sent, [('SOL-USDT-SWAP', 'sell', '2', True)])
        self.assertEqual(out['restore_fence']['withheld'], ['ETH-USD'])
        # a dry run reports the same plan and sends nothing
        out, sent = self.go(execute=False)
        self.assertEqual((sent, out['restore_fence']['withheld']), ([], ['BTC-USD']))
        # the fence cleared: the next cycle opens again
        (self.state / live.RESTORE_FENCE).unlink()
        out, sent = self.go()
        self.assertNotIn('restore_fence', out)
        self.assertIn(('BTC-USDT-SWAP', 'sell', '2', None), sent)

    def test_the_restored_journal_mirror_opens_nothing_while_fenced(self):
        self.positions = []
        journal = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 50000.0}}}}
        out, sent = self.go({}, journal)
        self.assertEqual([(i, s) for i, s, _, _ in sent], [('BTC-USDT-SWAP', 'buy')])  # the mirror opens a long unfenced
        self.fence()
        out, sent = self.go({}, journal)
        self.assertEqual(sent, [])
        self.assertEqual(out['restore_fence']['withheld'], ['BTC-USD'])
        self.assertGreater(out['mirror']['BTC-USD'], 0)  # still planned as without the fence, only withheld

    def test_an_unreadable_marker_or_a_failed_fence_read_counts_as_a_fence(self):
        (self.state / live.RESTORE_FENCE).mkdir()  # not a regular file: live.restore_fence fails closed
        out, sent = self.go()
        self.assertEqual(sorted(sent), [('ETH-USDT-SWAP', 'buy', '3', True), ('SOL-USDT-SWAP', 'sell', '2', True)])
        self.assertTrue(out['restore_fence']['error'])  # the wording differs by OS (not a regular file / cannot be read)
        (self.state / live.RESTORE_FENCE).rmdir()
        with patch.object(live, 'restore_fence', side_effect=PermissionError('volume')):
            out, sent = self.go()
        self.assertEqual(sorted(sent), [('ETH-USDT-SWAP', 'buy', '3', True), ('SOL-USDT-SWAP', 'sell', '2', True)])
        self.assertIn('PermissionError', out['restore_fence']['error'])

    def test_the_send_loop_withholds_a_planned_increase_the_plan_let_through(self):
        # belt and braces: a planned row without reduce_only is never sent while fenced, whatever the planner says
        row = {'venue': 'okx_demo', 'product': 'BTC-USD', 'coin': 'BTC', 'symbol': 'BTC/USDT:USDT', 'ticker': 'BTC-USDT-SWAP',
               'name': 'BTC perpetual (OKX demo)', 'held': 0.0, 'contract_size': 0.01, 'exposure_coins': 0.02, 'mirror_coins': 0.0,
               'side': 'sell', 'count': 2.0, 'coins': 0.02, 'notional': 1679.55, 'limit': 83977.3, 'mid': 83977.25,
               'target': -2.0, 'target_uncapped': -2.0, 'maker': True, 'reduce_only': False, 'status': 'planned'}
        with patch.object(perps, 'plan', side_effect=lambda *a, **k: [dict(row)]):
            out, sent = self.go()
            self.assertEqual(sent, [('BTC-USDT-SWAP', 'sell', '2', None)])
            self.fence()
            out, sent = self.go()
        self.assertEqual(sent, [])
        self.assertEqual(out['trades'][0]['side'], 'hold')
        self.assertIn('restore fence', out['trades'][0]['status'])
        self.assertEqual(out['restore_fence']['withheld'], ['BTC-USD'])


if __name__ == '__main__':
    unittest.main()
