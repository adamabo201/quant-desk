"""Critique round 4, rank 21 (defect 2): a minute stop's client id cut the sleeve name to 12 characters,
``lab-stop-{YYYYmmddHHMM}-{sleeve[:12]}-{SYM}``, and 'crypto-trend' is also the first 12 characters of
'crypto-trend-basket', so the ledger could not tell their stops apart. The id now carries the full name,
``lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}`` (``lab.trading.live.stop_client_id``), within Alpaca's 128 characters, and keeps
the structure its readers parse: the ``lab-`` and ``lab-stop-`` prefixes, the stamp first and the symbol last.

The stop order is otherwise the same: the same side, qty, type and time in force at the same minute, and the journal,
the split record and the decision trace are byte-identical once the id string is swapped."""
import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from lab.trading import live
from lab.accounting import ledger
from lab.desk import evidence
from tests.trading.test_live import FakeAlpaca
from tests.test_preview_stop_eval import snapshot, without_wall_clock

AT = datetime(2026, 10, 8, 15, 21, 24, tzinfo=timezone.utc)  # crypto-trend's ETH minute stop (rank 15's)
OLD_FORM = lambda now, name, sym: f"lab-stop-{now:%Y%m%d%H%M}-{name[:12]}-{sym.replace('/', '')}"  # the replaced line


class Ids(unittest.TestCase):
    def test_known_answers_crypto_trend_and_its_basket_differ(self):
        self.assertEqual(live.stop_client_id(AT, 'crypto-trend', 'ETH/USD'), 'lab-stop-20261008T1521Z-crypto-trend-ETHUSD')
        self.assertEqual(live.stop_client_id(AT, 'crypto-trend-basket', 'ETH/USD'),
                         'lab-stop-20261008T1521Z-crypto-trend-basket-ETHUSD')
        # the stamp is the UTC minute whatever the clock's zone (the trader passes UTC)
        self.assertEqual(live.stop_client_id(AT.astimezone(ZoneInfo('America/New_York')), 'crypto-trend', 'ETH/USD'),
                         'lab-stop-20261008T1521Z-crypto-trend-ETHUSD')
        # the defect: the old form gave both sleeves the same id
        self.assertEqual(OLD_FORM(AT, 'crypto-trend', 'ETH/USD'), 'lab-stop-202610081521-crypto-trend-ETHUSD')
        self.assertEqual(OLD_FORM(AT, 'crypto-trend-basket', 'ETH/USD'), OLD_FORM(AT, 'crypto-trend', 'ETH/USD'))

    def test_every_known_sleeve_round_trips_through_the_ledger_and_is_served_as_itself(self):
        names = ledger._sleeve_names()
        self.assertTrue({'crypto-trend', 'crypto-trend-basket', 'etf-tsmom-ls', 'etf-tsmom-ls-presample-replication',
                         'ai-ideas'} <= names)
        for name in sorted(names):
            for sym in ('ETH/USD', 'PEPE/USD', 'BRK.B', 'SPY'):
                cid = live.stop_client_id(AT, name, sym)
                self.assertEqual(ledger._stop_sleeve(cid), (name, ''), cid)
                self.assertEqual(ledger.stop_alpha(cid)[0], name, cid)
                self.assertEqual(ledger.alpaca_alpha(cid, sym, {sym.replace('/', ''): ['someone-else']}), name, cid)
                # the structure the readers parse: the bot's prefix, the stop prefix, the stamp first and the symbol last
                self.assertTrue(cid.startswith(live.BOT_ORDER_PREFIX) and cid.startswith('lab-stop-'), cid)
                stamp, _, rest = cid[len('lab-stop-'):].partition('-')
                self.assertEqual((stamp, rest.rpartition('-')[2]), ('20261008T1521Z', sym.replace('/', '')), cid)
                self.assertEqual(ledger._alpaca_tag(cid), 'strategy')
                self.assertLessEqual(len(cid), 80, cid)  # far under Alpaca's 128
                self.assertEqual(evidence.order_ref(cid), cid)  # the evidence API serves the id itself, not its hash

    def test_an_id_over_128_characters_falls_back_to_the_12_character_form(self):
        sym = 'ETH/USD'
        fits = 'n' * (live.STOP_ID_MAX - len(live.stop_client_id(AT, '', sym)))
        self.assertEqual(len(live.stop_client_id(AT, fits, sym)), live.STOP_ID_MAX)
        self.assertEqual(live.stop_client_id(AT, fits, sym), f'lab-stop-20261008T1521Z-{fits}-ETHUSD')
        too_long = fits + 'n'
        self.assertEqual(live.stop_client_id(AT, too_long, sym), OLD_FORM(AT, too_long, sym))
        self.assertLessEqual(len(live.stop_client_id(AT, 'x' * 400, sym)), live.STOP_ID_MAX)


class StopOrderIsOtherwiseTheSame(unittest.TestCase):
    """crypto-trend's minute stop, fired with the old id and with the new: everything it sends and writes is the same
    once the id string is swapped."""

    def fire(self, execute, form=None):
        api = FakeAlpaca(positions={'ETHUSD': 2.5})
        api.trades = {'ETH/USD': 2486.07}
        journal = {'runs': [], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'ETH/USD': 4693.0},
                                                            'marks': {'ETH/USD': 2563.0},
                                                            'updated': '2026-10-08T00:10:24+00:00'},
                                           'crypto-trend-basket': {'kind': 'crypto', 'notional': {'ETH/USD': 640.77},
                                                                   'marks': {'ETH/USD': 2560.0}}},
                   'exits': {'crypto-trend': {'ETH/USD': {'entry_price': 2600.0, 'entry_date': '2026-10-01', 'entry_atr': 50.0,
                                                          'running_high': 2650.0, 'atr': 50.0, 'blocked': False}}}}
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(live, 'STATE_DIR', Path(tmp)))
            if form:
                stack.enter_context(patch.object(live, 'stop_client_id', form))
            fired = live.check_intraday_stops(api, journal, AT, execute=execute)
            files = snapshot(Path(tmp))
        return fired, api.orders, files

    def test_the_same_order_and_records_with_only_the_id_changed(self):
        old_id, new_id = OLD_FORM(AT, 'crypto-trend', 'ETH/USD'), 'lab-stop-20261008T1521Z-crypto-trend-ETHUSD'
        old_fired, old_orders, old_files = self.fire(True, OLD_FORM)
        new_fired, new_orders, new_files = self.fire(True)
        self.assertEqual(len(new_orders), 1)
        self.assertEqual(new_orders[0]['client_order_id'], new_id)
        self.assertEqual(old_orders[0]['client_order_id'], old_id)
        swap = lambda x: json.loads(json.dumps(x, sort_keys=True).replace(old_id, new_id))
        self.assertEqual(new_orders, swap(old_orders))  # side, qty, type, time in force: the same body
        self.assertEqual({k: new_orders[0][k] for k in ('symbol', 'side', 'type', 'time_in_force', 'qty')},
                         {'symbol': 'ETH/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                          'qty': f'{4693.0 / 2563.0:.9f}'.rstrip('0')})  # the sleeve's share: notional over its mark
        self.assertEqual(new_fired, swap(old_fired))  # the same minute, price, stop and qty
        self.assertEqual(set(new_files), {'state.json', 'decision_trace.jsonl', 'fill_splits.jsonl'})
        for name in ('state.json', 'decision_trace.jsonl'):  # byte for byte once the id is swapped
            self.assertEqual(new_files[name], old_files[name].replace(old_id.encode(), new_id.encode()), name)
        self.assertEqual(without_wall_clock(new_files)['fill_splits.jsonl'],
                         swap(without_wall_clock(old_files)['fill_splits.jsonl']))
        self.assertIn(new_id.encode(), new_files['fill_splits.jsonl'])
        self.assertNotIn(old_id.encode(), b''.join(new_files.values()))
        # the ledger names the stop's sleeve from its split record (joined by client id) and from its id alone
        records = [json.loads(line) for line in new_files['fill_splits.jsonl'].decode().splitlines()]
        rec = ledger.stop_split(None, new_id, records)
        self.assertEqual(ledger.stop_alpha(new_id, rec), ('crypto-trend', 'its split record (intraday_stop)'))
        self.assertEqual(ledger.stop_alpha(new_id)[0], 'crypto-trend')
        self.assertEqual(ledger.stop_alpha(old_id)[0], 'unattributed')  # what the old id alone gave

    def test_a_dry_run_differs_by_the_id_only(self):
        old_fired, old_orders, old_files = self.fire(False, OLD_FORM)
        new_fired, new_orders, new_files = self.fire(False)
        self.assertEqual((old_orders, new_orders, old_files, new_files), ([], [], {}, {}))  # nothing sent or written
        old_id = OLD_FORM(AT, 'crypto-trend', 'ETH/USD')
        self.assertEqual(new_fired, json.loads(json.dumps(old_fired).replace(old_id, live.stop_client_id(AT, 'crypto-trend', 'ETH/USD'))))


if __name__ == '__main__':
    unittest.main()
