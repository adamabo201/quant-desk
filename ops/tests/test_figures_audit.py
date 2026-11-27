"""ops/figures_audit.py (#3010): the served figures agree between routes, totals carry their window and count, equity
is cash plus positions and the sleeves' exposure is the positions'. Recorded-shape fixtures; no network."""
import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ops import figures_audit as fa

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'figures_audit'
NESTED = {'public_record': '/api/public/record'}  # the file name ``reader`` gives a nested route
BODIES = {NESTED.get(p.stem, f'/api/{p.stem}'): json.loads(p.read_text(encoding='utf-8')) for p in FIXTURES.glob('*.json')}


def reading(bodies):
    def read(route):
        if route not in bodies:
            raise fa.Unreadable(f'{route}: not recorded')
        return bodies[route]
    return read


def checks(result):
    return sorted((f['check'], f['figure']) for f in result['findings'])


class FiguresAudit(unittest.TestCase):
    def test_the_recorded_books_add_up(self):
        result = fa.audit(reading(BODIES))
        self.assertEqual((result['findings'], result['unreadable']), ([], []))
        self.assertEqual(result['checked'], len(json.loads(fa.FIGURES.read_text(encoding='utf-8'))))

    def test_one_figure_two_routes_that_disagree_fails(self):
        bodies = copy.deepcopy(BODIES)
        bodies['/api/pulse']['totals']['alpaca']['day_pl'] = -200.0  # the desk says -212.50
        self.assertEqual(checks(fa.audit(reading(bodies))), [('disagree', 'day_pnl')])

    def test_a_disagreement_at_the_same_snapshot_fails_on_the_first_read(self):
        bodies = copy.deepcopy(BODIES)
        bodies['/api/pulse']['totals']['alpaca']['day_pl'] = -200.0
        reads, waits = [], []
        result = fa.audit(lambda route: reads.append(route) or reading(bodies)(route), sleep=waits.append)
        self.assertEqual(checks(result), [('disagree', 'day_pnl')])
        self.assertEqual((reads.count('/api/pulse'), waits, result['reads']), (1, [], 1))

    def test_two_routes_on_two_account_reads_are_not_compared_until_their_stamps_match(self):
        # #3329, production 2026-11-23 07:50Z: /api/desk's cached body still held the 07:47:52 account read (day P&L
        # 314.55) while /api/pulse read the job's 07:49:49 one (306.95); 30 s later both served 07:49:49.
        desk, ahead = copy.deepcopy(BODIES['/api/desk']), copy.deepcopy(BODIES['/api/pulse'])
        desk['accounts']['alpaca_strategy'].update(dayChangeUSD=314.5474016611988, asOf='2026-11-23T07:47:52.271729+00:00')
        ahead['totals']['alpaca'].update(day_pl=306.94740166120755, as_of='2026-11-23T07:49:49.005992+00:00')
        caught_up = copy.deepcopy(desk)
        caught_up['accounts']['alpaca_strategy'].update(dayChangeUSD=306.94740166120755, asOf='2026-11-23T07:49:49.005992+00:00')
        desks, waits = iter([desk, caught_up]), []

        def read(route):
            return next(desks) if route == '/api/desk' else ahead if route == '/api/pulse' else reading(BODIES)(route)
        result = fa.audit(read, sleep=waits.append)
        self.assertEqual((result['findings'], result['unmatched'], result['reads']), ([], [], 2))
        self.assertEqual(waits, [fa.SNAPSHOT_WAIT_S])

    def test_a_figure_still_on_two_snapshots_is_not_judged_not_passed(self):
        ahead = copy.deepcopy(BODIES)
        ahead['/api/pulse']['totals']['alpaca'].update(day_pl=-205.9, as_of='2026-11-18T16:01:00Z')
        waits = []
        result = fa.audit(reading(ahead), sleep=waits.append)
        self.assertEqual((result['findings'], result['reads'], len(waits)), ([], fa.SNAPSHOT_READS, fa.SNAPSHOT_READS - 1))
        self.assertEqual(len(result['unmatched']), 1)
        self.assertIn('day_pnl', result['unmatched'][0])
        with patch.object(fa, 'audit', return_value=result), patch.object(fa, 'reader'), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fa.main([]), 2)
        self.assertIn('NOT JUDGED day_pnl', out.getvalue())

    def test_a_copy_served_without_its_as_of_fails(self):
        bodies = copy.deepcopy(BODIES)
        del bodies['/api/pulse']['totals']['alpaca']['as_of']
        self.assertEqual(checks(fa.audit(reading(bodies), sleep=lambda s: None)), [('no_as_of', 'day_pnl')])

    def test_a_total_without_its_window_or_count_fails(self):
        bodies = copy.deepcopy(BODIES)
        del bodies['/api/desk']['ledger']['since']
        del bodies['/api/desk']['venues'][0]['quality']['n']
        self.assertEqual(checks(fa.audit(reading(bodies))),
                         [('no_count', 'slippage_vs_mid'), ('no_window', 'fill_count'), ('no_window', 'realized_pnl')])

    def test_equity_that_is_not_cash_plus_positions_fails(self):
        bodies = copy.deepcopy(BODIES)
        bodies['/api/desk']['accounts']['alpaca_strategy']['cash'] = 38000.0
        found = fa.audit(reading(bodies))['findings']
        self.assertEqual([(f['check'], f['detail']) for f in found],
                         [('equity', 'equity 100000.00 but cash + positions = 98000.00 (gap +2000.00)')])

    def test_sleeve_exposure_off_the_positions_beyond_the_tolerance_fails(self):
        bodies = copy.deepcopy(BODIES)
        bodies['/api/desk']['alphas'][1]['exposure_usd'] = 13000.0  # 2,100 below the positions: past 1% of 100k
        self.assertEqual(checks(fa.audit(reading(bodies))), [('exposure', 'sleeve_exposure')])
        self.assertEqual(fa.audit(reading(bodies), exposure_tol=0.05)['findings'], [])

    def test_an_unread_route_is_not_a_pass(self):
        bodies = {k: v for k, v in BODIES.items() if k != '/api/equity'}
        result = fa.audit(reading(bodies))
        self.assertEqual((result['findings'], result['unreadable']), ([], ['/api/equity: not recorded']))
        with patch.dict('os.environ', {'FIGURES_AUDIT_FIXTURES': str(FIXTURES)}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fa.main([]), 0)
        self.assertIn('0 findings, 0 routes unread', out.getvalue())

    def test_pluck_reads_lists_and_selected_items(self):
        desk = BODIES['/api/desk']
        self.assertEqual(fa.pluck(desk, 'venues[id=alpaca].quality.median_slip_bps'), 2.3)
        self.assertEqual(fa.pluck(desk, 'alphas[].risk.drawdown'), [-0.03, -0.01])
        self.assertIsNone(fa.pluck(desk, 'venues[id=okx].quality.n'))

    def test_the_token_is_sent_and_never_printed(self):
        seen = {}

        def urlopen(req, timeout):
            seen['auth'], seen['url'] = req.get_header('Authorization'), req.full_url
            raise OSError('refused Bearer secret-token-value')
        env = {'FIGURES_AUDIT_URL': 'http://127.0.0.1:9', 'DESK_ANALYST_TOKEN': 'secret-token-value'}
        with patch('urllib.request.urlopen', urlopen):
            with self.assertRaises(fa.Unreadable) as e:
                fa.reader(env)('/api/equity')
        self.assertEqual(seen, {'auth': 'Bearer secret-token-value', 'url': 'http://127.0.0.1:9/api/equity?venue=alpaca&period=ALL'})
        self.assertEqual(str(e.exception), '/api/equity: OSError')
        self.assertNotIn('secret', str(e.exception))

    def test_it_names_a_user_agent_the_edge_accepts(self):
        # #3025: production's edge answers urllib's default `Python-urllib` agent with 403, so every route was unread.
        seen = {}

        def urlopen(req, timeout):
            seen['agent'] = req.get_header('User-agent')
            raise OSError('stop')
        with patch('urllib.request.urlopen', urlopen), self.assertRaises(fa.Unreadable):
            fa.reader({'FIGURES_AUDIT_URL': 'http://127.0.0.1:9'})('/api/desk')
        self.assertEqual(seen['agent'], fa.USER_AGENT)
        self.assertNotIn('urllib', seen['agent'].lower())

    def test_the_live_smoke_check_runs_it_through_its_proxy(self):
        sh = (Path(__file__).resolve().parents[2] / 'ops' / 'live_smoke.sh').read_text(encoding='utf-8')
        self.assertIn('FIGURES_AUDIT_URL="http://127.0.0.1:$port" "$PY" ops/figures_audit.py', sh)
        self.assertLess(sh.index('ops/figures_audit.py'), sh.rindex('exit "$rc"'))
        self.assertIn('1) echo "live smoke: the figures audit found', sh)
        self.assertNotIn('DESK_ANALYST_TOKEN" ops/figures_audit', sh)  # the proxy holds the token, not the command line


if __name__ == '__main__':
    unittest.main()
