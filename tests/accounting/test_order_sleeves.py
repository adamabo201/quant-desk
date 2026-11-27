"""#3007 write side, step 1: every order the trader sends names its
sleeves at creation. Each send goes through ``live._send`` with the order's split, ``fill_nav.record_split`` writes it to
``fill_splits.jsonl``, and the ledger joins the fills to that line. A path that sends without a split, or a split that
names something other than a sleeve, makes its fills unattributed."""
import ast
import unittest
from pathlib import Path

from lab.accounting import ledger
from lab.accounting.fill_nav import SPLITS
from lab.trading import live
from tests.trading import test_live as tl

TRADING = Path(live.__file__).parent


def send_calls():
    """``(file, line, frac node)`` for every call of ``_send`` / ``live._send`` in ``lab/trading``."""
    out = []
    for path in sorted(TRADING.glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Call) and getattr(node.func, 'attr', getattr(node.func, 'id', None)) == '_send':
                frac = node.args[5] if len(node.args) > 5 else next((k.value for k in node.keywords if k.arg == 'frac'), None)
                out.append((path.name, node.lineno, frac))
    return out


class EveryPathPassesASplit(unittest.TestCase):
    def test_every_send_call_hands_the_order_its_split(self):
        calls = send_calls()
        self.assertGreaterEqual(len(calls), 6)  # the sessions, reconcile, the crypto session, the stops, the venue flatten
        missing = [(f, n) for f, n, frac in calls if frac is None or (isinstance(frac, ast.Constant) and frac.value is None)]
        self.assertEqual(missing, [])


class SessionSplitsNameSleeves(unittest.TestCase):
    """An executed open session: each split record's owners are sleeves (``ledger.is_sleeve``)."""

    setUp, tearDown, run_with, ls_sleeve = (tl.LiveShorts.setUp, tl.LiveShorts.tearDown, tl.LiveShorts.run_with,
                                            tl.LiveShorts.ls_sleeve)

    def records(self):
        return ledger.split_records(Path(self.tmp.name) / SPLITS)

    def test_the_open_session_writes_a_sleeve_split_for_every_order(self):
        api = tl.ShortingAlpaca()
        self.run_with(api, [self.ls_sleeve(allocation=0.15), self.ls_sleeve('ls2', ('UP',), 0.1)])
        recs = self.records()
        self.assertTrue(recs)
        self.assertEqual(len(recs), len(api.orders))  # one split line per order sent
        for r in recs:
            self.assertTrue(r['split'], r)
            self.assertTrue(all(ledger.is_sleeve(name) for name in r['split']), r['split'])
            self.assertEqual(r['venue'], 'alpaca')  # #2839: the attempt names its venue, not only its id's shape
            self.assertEqual(r['cid'], next(o['client_order_id'] for o in api.orders if o['client_order_id'] == r['cid']))
        names = {name for r in recs for name in r['split']}
        self.assertEqual(names, {'ls', 'ls2'})


if __name__ == '__main__':
    unittest.main()
