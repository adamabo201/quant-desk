"""QA regression tests for PR #83 (#11 perps minors, #67 board/fill labels): the order-path cases the PR's own
``tests/trading/test_perps_minors.py`` left open. Every #11 change may only send fewer orders; these try to make one send more.

* reduce-only: a held coin the sleeves no longer want is flattened (reduce-only) even while its funding is unreadable
  (the funding read is not consulted for it);
* the cancel-confirming open-orders read failing at the HTTP level (the real ccxt error path), and a cancel that
  lags on one coin but not another;
* reservations add up: an untradeable position plus a held-in-place coin can close the cap entirely, and a full
  reserve only ever reduces held positions (risk finding 2, accepted as fail-closed);
* the Bybit venue: an empty funding history keeps the mirror out (the hedge trades), the cancel-ack window, outside
  notional from ccxt ``notional``, and caches keyed by venue in the other direction (an OKX entry never blocks or
  skips Bybit);
* the ``marks_at`` index is used without ``ANALYZE`` (production never runs it)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import perps
from lab.venues import Position
from tests.trading.test_perps import NOW
from tests.trading.test_perps_minors import MIRROR, MinorsHttp, _Minors, held
from tests.trading.test_perps_qa import SYN, copy, positions
from tests.trading.test_perps_venue_qa import ENV_BASE, RESTING, SpyBybit, _Base

CANCEL = '/api/v5/trade/cancel-order'
PENDING = '/api/v5/trade/orders-pending'


class LagHttp(MinorsHttp):
    """``MinorsHttp`` where a cancel of an order id in ``lag_ids`` is acknowledged but not applied yet, and where the
    open-orders read can be made to fail only after a cancel was sent (``fail_after_cancel``)."""

    def __init__(self):
        super().__init__()
        self.lag_ids: set = set()
        self.fail_after_cancel = False

    def request(self, method, url, data=None, headers=None, **kw):
        from urllib.parse import urlsplit
        path = urlsplit(url).path
        if method == 'POST' and path == CANCEL:
            body = json.loads(data.decode()) if data else {}
            self.cancel_lag = body.get('ordId') in self.lag_ids
            reply = super().request(method, url, data=data, headers=headers, **kw)
            self.cancel_lag = False
            if self.fail_after_cancel:
                self.pending_error = True
            return reply
        return super().request(method, url, data=data, headers=headers, **kw)


class _Qa(_Minors):
    def setUp(self):
        super().setUp()
        self.http = LagHttp()
        self.venue.ex.session.request = self.http.request

    def ours(self, coin, ord_id, cid):
        row = copy(SYN['orders_pending_ours']['data'][0])
        row.update(instId=f'{coin}-USDT-SWAP', ordId=ord_id, clOrdId=cid)
        return row


# ------------------------------------------------------------------ reduce-only flattening while funding is unreadable


class ReduceOnlyWhileFundingUnreadable(_Qa):
    def test_a_coin_no_sleeve_wants_is_still_flattened_reduce_only_and_its_funding_is_not_read(self):
        self.http.positions = positions(BTC=4)
        self.http.funding_error = {'BTC'}
        eth_only = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'ETH/USD': 1000.0}}}}
        out = self.run_cycle({}, eth_only)
        btc = self.trades(out)['BTC-USD']
        self.assertEqual((btc['side'], btc['count'], btc['reduce_only'], btc['status']), ('sell', 4.0, True, 'quoted (maker, resting)'))
        self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders() if o['instId'].startswith('BTC')],
                         [('BTC-USDT-SWAP', 'sell', '4', True)])
        self.assertEqual(self.funding_calls('BTC'), 0)  # not a mirror coin any more: its funding does not decide anything

# ------------------------------------------------------------------ the kept mirror part (round 2, risk finding 1 fix)


class KeptMirrorBounds(_Qa):
    """What the last-target keep must not do while a held coin's funding is unreadable: follow a killed sleeve, open a
    coin we do not hold, ignore PERPS_MIRROR=0, or escape the cap."""

    def outage(self):
        self.http.funding_error = {'BTC'}
        self.okx._funding.clear()  # past the cached good read

    def test_a_sleeve_killed_during_the_outage_is_flattened_not_kept(self):
        self.http.positions = positions(BTC=4)
        self.run_cycle({}, MIRROR)  # readable: at target, remembered
        self.outage()
        out = self.run_cycle({}, {'runs': [{'equity': 100000}], 'sleeves': {}})  # the sleeve's weight is gone
        self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()],
                         [('BTC-USDT-SWAP', 'sell', '4', True)])
        self.assertNotIn('BTC-USD', out['mirror_skipped'])  # never asked: a zero weight needs no funding read

    def test_the_mirror_switched_off_during_the_outage_is_flattened(self):
        self.http.positions = positions(BTC=4)
        self.run_cycle({}, MIRROR)
        self.outage()
        with patch.dict(os.environ, {'PERPS_MIRROR': '0'}):
            self.run_cycle({}, MIRROR)
        self.assertEqual([(o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()], [('sell', '4', True)])

    def test_a_coin_not_held_is_not_opened_from_a_remembered_target(self):
        self.run_cycle({}, MIRROR)                      # readable: buy 4 (resting, unfilled)
        self.assertEqual([(o['side'], o['sz']) for o in self.orders()], [('buy', '4')])
        self.http.sent.clear()
        self.http.pending = {'code': '0', 'msg': '', 'data': []}
        self.outage()
        out = self.run_cycle({}, MIRROR)                # still flat, funding unreadable: the remembered +4 is not used
        self.assertEqual(self.orders(), [])
        self.assertNotIn('mirror kept', out['mirror_skipped']['BTC-USD'])

    def test_a_kept_target_still_fits_under_the_cap(self):
        self.http.positions = positions(BTC=4)
        self.run_cycle({}, MIRROR)
        self.outage()
        rows = held(BTC=(4, '3359'))
        foreign = copy(rows['data'][0])
        foreign.update(instId='BTC-USD-SWAP', pos='-10', notionalUsd='3000', posId='inv')  # $2,000 of cap left
        rows['data'].append(foreign)
        self.http.positions = rows
        out = self.run_cycle({}, MIRROR)
        self.assertIn('mirror kept at its last target', out['mirror_skipped']['BTC-USD'])
        self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders()],
                         [('BTC-USDT-SWAP', 'sell', '2', True)])  # the kept 4.76 scales to 2 contracts


# ------------------------------------------------------------------ the cancel-confirming read


class CancelConfirmation(_Qa):
    def test_the_confirming_read_failing_at_the_venue_blocks_the_cancelled_coin(self):
        self.http.pending = copy(SYN['orders_pending_ours'])  # our BTC quote (cancelled) and a manual ETH order
        self.http.fail_after_cancel = True                    # OKX 50026 on the read after the cancel (real ccxt path)
        out = self.run_cycle({'BTC-USD': 0.05, 'ETH-USD': -1.0})
        btc = self.trades(out)['BTC-USD']
        self.assertEqual(btc['side'], 'hold')
        self.assertTrue(btc['status'].startswith('held: cancel of lab0123456789abcdef0123456789ab not confirmed (open orders unreadable: '),
                        btc['status'])
        self.assertEqual([o['instId'] for o in self.orders()], ['ETH-USDT-SWAP'])  # a coin with no cancel still trades
        pending_reads = [i for i, c in enumerate(self.http.calls) if c[1] == PENDING]
        positions_read = next(i for i, c in enumerate(self.http.calls) if c[1] == '/api/v5/account/positions')
        # The first read, then the confirming read tried READ_ATTEMPTS (3) times: a transient venue error is retried
        # before the coin is held (lab/venues/ccxt_venue.py retry_reads, #1648 B3); the outcome is unchanged.
        self.assertEqual(len(pending_reads), 4)
        self.assertLess(pending_reads[-1], positions_read)  # confirmed (or failed) before the position read

    def test_only_the_coin_whose_cancel_lags_is_blocked(self):
        self.http.pending = {'code': '0', 'msg': '', 'data': [self.ours('BTC', '2941500000001', 'labbtc'),
                                                              self.ours('SOL', '2941500000003', 'labsol')]}
        self.http.lag_ids = {'2941500000001'}  # BTC's cancel is acknowledged but not applied; SOL's applied
        out = self.run_cycle({'BTC-USD': 0.05, 'SOL-USD': 3.0})
        self.assertEqual(sorted(b['ordId'] for p, b in self.http.sent if p == CANCEL), ['2941500000001', '2941500000003'])
        self.assertEqual(self.trades(out)['BTC-USD']['status'], 'held: cancel of labbtc not confirmed yet (asynchronous ack)')
        self.assertEqual([(o['instId'], o['side'], o['sz']) for o in self.orders()], [('SOL-USDT-SWAP', 'sell', '3')])

    def test_a_dry_run_cancels_nothing_and_does_not_read_open_orders_again(self):
        self.http.pending = copy(SYN['orders_pending_ours'])
        out = self.run_cycle({'BTC-USD': 0.05}, execute=False)  # LAB_LIVE_EXECUTE off (switch off: cancel-only, #3536)
        self.assertEqual(out['mode'], 'dry-run')
        self.assertEqual([c for c in self.http.calls if c[1] == CANCEL], [])
        self.assertEqual(sum(1 for c in self.http.calls if c[1] == PENDING), 0)


# ------------------------------------------------------------------ reservations add up


class ReservationsAddUp(_Qa):
    def test_an_outside_position_plus_a_held_in_place_coin_close_the_cap(self):
        rows = held(BTC=(4, '3359'))
        foreign = copy(rows['data'][0])
        foreign.update(instId='BTC-USD-SWAP', pos='-10', notionalUsd='1800', posId='inv')  # hand-placed inverse swap
        rows['data'].append(foreign)
        self.http.positions = rows
        out = self.run_cycle({'SOL-USD': 3.0}, hold=('BTC-USD',))  # BTC (4 held, $3,359) held in place: bets unknown
        self.assertEqual(out['outside_notional'], 1800.0)
        self.assertEqual(self.trades(out)['BTC-USD']['side'], 'hold')
        # deploy review a8f2eff item 2: the outside reserve squeezes only the mirror, so this 3 SOL HEDGE goes out; the
        # held-in-place BTC still counts ($3,359 of $5,000 leaves $1,641 for the $366 of SOL)
        self.assertEqual([(o['instId'], o['side'], o['sz']) for o in self.orders()], [('SOL-USDT-SWAP', 'sell', '3')])
        # the two reservations still add up against a MIRROR: $1,800 + $3,359 > $5,000 leaves no room for a 3 SOL mirror...
        mirror = lambda outside: {r['product']: (r['side'], r.get('count')) for r in perps.plan(
            {}, {'SOL-USD': 3.0}, {'BTC-USD': 4.0}, self.okx.instruments(), {p: self.okx.book(i.symbol) for p, i in
                                                                            self.okx.instruments().items() if p in ('BTC-USD', 'SOL-USD')},
            5000.0, hold={'BTC-USD'}, whole=True, outside=outside)}
        self.assertEqual(mirror(1800.0), {'BTC-USD': ('hold', None)})
        self.assertEqual(mirror(800.0), {'BTC-USD': ('hold', None), 'SOL-USD': ('buy', 3.0)})  # ...$841 left: it fits

    def test_a_full_reserve_only_reduces_held_positions_never_opens(self):
        """Risk review of 889fa34, finding 2: a position without a usable notional. At 889fa34 it reserved the whole
        cap, which flattened every held position, the Kalshi-bet hedge included. Changed by venue-engineer in the fix
        round (risk asked for the safer of flatten-all and hold-all): only orders that reduce a position go out, so
        nothing opens and the hedge stays in place. Still pinned: every order is reduce-only and at most the held size."""
        rows = held(BTC=(-5, '4199'), ETH=(3, '808'))
        foreign = copy(rows['data'][0])
        foreign.update(instId='BTC-USD-SWAP', pos='-10', notionalUsd='', posId='inv')  # no notional reported
        rows['data'].append(foreign)
        self.http.positions = rows
        eth = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'ETH/USD': 10000.0}}}}
        out = self.run_cycle({'BTC-USD': 0.05, 'SOL-USD': 3.0}, eth)  # BTC -5 is the bets' hedge; SOL is not held
        self.assertEqual(out['outside_unknown'], ['BTC-USD-SWAP'])
        self.assertNotIn('outside_notional', out)
        self.assertEqual(self.trades(out)['SOL-USD']['side'], 'hold')  # the new SOL hedge would open: held
        self.assertNotIn('BTC-USD', self.trades(out))                  # the BTC hedge is at target: kept, not flattened
        have = {'BTC-USDT-SWAP': -5, 'ETH-USDT-SWAP': 3}
        sent = [(o['instId'], o['side'], float(o['sz']), o.get('reduceOnly')) for o in self.orders()]
        self.assertEqual(sorted(sent), [('ETH-USDT-SWAP', 'sell', 2.0, True)])  # the mirror's cut to its 1-contract target
        for inst, side, size, _ in sent:
            self.assertEqual(side, 'buy' if have[inst] < 0 else 'sell')
            self.assertLessEqual(size, abs(have[inst]))

    def test_a_zero_quantity_is_never_a_position_and_reserves_nothing(self):
        rows = held(BTC=(0, ''))
        rows['data'][0].update(instId='BTC-USD-SWAP')      # OKX lists a flat inverse swap with pos "0": not a position
        self.http.positions = rows
        out = self.run_cycle({'BTC-USD': 0.05})
        self.assertNotIn('outside_notional', out)
        self.assertEqual(self.trades(out)['BTC-USD']['count'], 5.0)


# ------------------------------------------------------------------ Bybit


BYBIT_MIRROR = {'runs': [{'equity': 100000}], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 80000.0}}}}


class LaggingBybit(SpyBybit):
    def cancel(self, order_id, symbol):
        self.writes.append(('cancel', order_id))  # acknowledged, still resting


class Bybit(_Base):
    def bybit_cycle(self, spy, exposure=None, journal=None):
        env = {**ENV_BASE, 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1', 'PERPS_VENUE': 'bybit'}
        with patch.dict(os.environ, env):
            os.environ.pop('OKX_PERPS_TRADE', None)
            return perps.cycle(execute=True, now=NOW, okx=perps.DemoPerps(spy),
                               exposure_fn=lambda now: ({'BTC-USD': 0.0053} if exposure is None else exposure, set(), None),
                               journal=journal or {'runs': [], 'sleeves': {}})

    def test_an_empty_funding_history_keeps_the_mirror_out_but_the_hedge_trades(self):
        spy = self.spy()
        client = perps.DemoPerps(spy)
        asked = []
        spy.funding_history = lambda symbol, limit=9: asked.append(symbol) or []
        env = {**ENV_BASE, 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1', 'PERPS_VENUE': 'bybit'}
        with patch.dict(os.environ, env):
            for _ in range(2):
                spy.writes.clear()
                out = perps.cycle(execute=True, now=NOW, okx=client, journal=BYBIT_MIRROR,
                                  exposure_fn=lambda now: ({'BTC-USD': 0.0053}, set(), None))
                self.assertEqual(out['mirror'], {})
                self.assertEqual(out['mirror_skipped'], {'BTC-USD': 'funding history unavailable this cycle (FundingUnavailable)'})
                self.assertEqual([w for w in spy.writes if w[0] == 'place'], [('place', 'BTC/USDT:USDT', 'sell', 0.005, False)])
        self.assertEqual((len(asked), client._funding), (2, {}))  # asked every cycle, never cached

    def test_a_cancel_that_has_not_applied_blocks_the_coin(self):
        spy = LaggingBybit(self.dir / 'cache', resting=RESTING)
        out = self.bybit_cycle(spy)
        self.assertEqual(spy.writes, [('cancel', 'b0')])  # no leverage change, no quote
        self.assertEqual(out['trades'][0]['status'], 'held: cancel of labstale0000000000000000000000 not confirmed yet (asynchronous ack)')
        spy.resting = []  # applied by the next cycle
        spy.writes.clear()
        again = self.bybit_cycle(spy)
        self.assertEqual(again['trades'][0]['status'], 'quoted (maker, resting)')

    def test_an_unlisted_position_reserves_its_ccxt_notional(self):
        xrp = Position('XRP/USDT:USDT', 1000.0, 'perp', avg_price=0.9, market_value=700.0)  # not listed on this venue
        spy = self.spy(held=[xrp])
        out = self.bybit_cycle(spy)
        self.assertEqual(out['outside_notional'], 700.0)
        place = [w for w in spy.writes if w[0] == 'place']
        # $300 left of $1,000 squeezes only a mirror (deploy review a8f2eff item 2): the Kalshi-bet hedge keeps its 0.005
        self.assertEqual(place, [('place', 'BTC/USDT:USDT', 'sell', 0.005, False)])
        spy = self.spy(held=[Position('XRP/USDT:USDT', 1000.0, 'perp', avg_price=0.9, market_value=None)])
        self.bybit_cycle(spy)
        self.assertEqual([w for w in spy.writes if w[0] == 'place'], [])  # no notional: the whole cap, nothing new

    def test_okx_cache_entries_neither_block_nor_skip_bybit(self):
        perps._UNKNOWN[('okx', 'labokx')] = {'symbol': 'BTC/USDT:USDT', 'product': 'BTC-USD', 'at': time.time()}
        perps._LEVERAGE_SET[('okx', 'BTC/USDT:USDT')] = int(ENV_BASE['PERPS_LEVERAGE'])
        spy = self.spy()
        out = self.bybit_cycle(spy)
        self.assertEqual(out['trades'][0]['status'], 'quoted (maker, resting)')
        self.assertEqual([w[0] for w in spy.writes], ['leverage', 'place'])  # Bybit sets its own leverage
        self.assertIn(('okx', 'labokx'), perps._UNKNOWN)  # left for the OKX client
        self.assertIn(('bybit', 'BTC/USDT:USDT'), perps._LEVERAGE_SET)

    def test_bybit_orders_log_owners(self):
        spy = self.spy()
        self.bybit_cycle(spy)
        row = json.loads(perps.orders_log('bybit').read_text().splitlines()[-1])
        self.assertEqual(row['owners'], ['kalshi-hedge'])


# ------------------------------------------------------------------ the marks_at index without ANALYZE


class MarksIndexWithoutAnalyze(unittest.TestCase):
    def test_the_events_query_uses_marks_at_on_a_fresh_database_without_statistics(self):
        from lab.scanners import engine as scanners
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'scanners.sqlite'
            with patch.object(scanners, 'DB', db):
                con = scanners._db()
            con.executemany('INSERT INTO forecast_marks(forecast_id, market, at, bid, ask, ext_p) VALUES(?,?,?,?,?,?)',
                            [(f'f{i % 6}', f'KX{i % 6}', f'2026-09-{10 + i // 2000:02d}T{(i // 60) % 24:02d}:{i % 60:02d}:00+00:00', .4, .5, .6)
                             for i in range(20000)])
            con.commit()
            self.assertEqual(con.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0] if
                             con.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'").fetchone() else 0, 0)
            sql = ('SELECT m.* FROM forecast_marks m JOIN (SELECT market, MAX(at) at FROM forecast_marks '
                   'WHERE ext_p IS NOT NULL AND at >= ? GROUP BY market) l ON m.market = l.market AND m.at = l.at')
            plan = ' | '.join(r[-1] for r in con.execute('EXPLAIN QUERY PLAN ' + sql, ('2026-09-19T00:00:00',)))
            con.close()
        self.assertIn('SEARCH forecast_marks USING INDEX marks_at', plan)
        self.assertNotRegex(plan, r'SCAN (forecast_marks|m)\b')


if __name__ == '__main__':
    unittest.main()
