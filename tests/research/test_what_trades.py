import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from lab.research import registry
from lab.research import what_trades as wt
from lab.trading import live


class RegisterOnTheRepoTests(unittest.TestCase):
    """The register as the repo stands: every sleeve has a row and every row an authority on file."""

    def test_no_problems(self):
        self.assertEqual(wt.problems(), [])

    def test_every_gate_sleeve_is_a_row_with_its_results_verdict(self):
        table = {r['sleeve']: r for r in wt.rows()}
        for exp in live.passing():
            verdict = registry.load_state(exp.name)['verdict']
            self.assertEqual(table[exp.name]['authority'], {'kind': 'gate', 'ref': f'{verdict} in lab/results/{exp.name}.json'})
            self.assertEqual(table[exp.name]['evidence'], 'backtest')

    def test_books_read_their_kill_and_pause_from_the_order_code(self):
        table = {r['sleeve']: r for r in wt.rows()}
        for name, entry in live.SLEEVE_KILLS.items():
            if name in table and table[name]['authority']['kind'] != 'gate':
                self.assertIn(f"{entry['kill']:.0%}", table[name]['kill'])
        for name, entry in live.SLEEVE_PAUSES.items():
            if name in table and table[name]['authority']['kind'] != 'gate':
                self.assertIn(entry['decided'], table[name]['pause'])

    def test_switch_names_match_the_code_that_reads_them(self):
        from ops.jobs import desk_ideas
        names = {s for r in wt.rows() for s in r['switches']}
        self.assertIn(desk_ideas.TRADE_ENV, names)
        self.assertIn(live.RATINGS_ENV, names)

    def test_cli_prints_the_table_and_exits_zero(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(wt.main([]), 0)
        self.assertIn('| Sleeve | Path |', out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(wt.main(['--json']), 0)
        self.assertEqual(json.loads(out.getvalue())['problems'], [])


class RegisterFailsOnGapsTests(unittest.TestCase):
    """The check fails when a sleeve trades without a row or without a named authority."""

    def test_a_new_sleeve_kill_without_a_row_fails(self):
        kills = {**live.SLEEVE_KILLS, 'mystery-sleeve': {'kill': -0.1, 'decided': '2026-11-18', 'by': 'user', 'reason': 'x'}}
        with mock.patch.object(live, 'SLEEVE_KILLS', kills):
            self.assertIn('mystery-sleeve: in live.SLEEVE_KILLS, neither a gate experiment nor a register row',
                          wt.problems())

    def test_a_new_sleeve_constant_in_live_without_a_row_fails(self):
        with mock.patch.object(wt, '_live_sleeve_names', return_value={live.TREASURY, 'new-book'}):
            self.assertIn('new-book: booked by lab/trading/live.py with no register row', wt.problems())

    def test_the_sleeve_constants_are_found_in_live(self):
        self.assertTrue({live.AI_SLEEVE, live.RATINGS_SLEEVE, live.TOKENIZED_GAP_SLEEVE} <= wt._live_sleeve_names())

    def test_a_new_kill_switch_without_a_row_fails(self):
        from lab.trading import switches
        with mock.patch.object(switches, 'KILLS', switches.KILLS + ('NEW_VENUE_TRADE',)):
            self.assertIn('NEW_VENUE_TRADE: a kill switch (lab/trading/switches.py KILLS) no register row names',
                          wt.problems())

    def test_a_row_without_authority_fails(self):
        table = copy.deepcopy(wt.rows())
        table[-1]['authority'] = {'kind': 'owner', 'ref': ''}
        self.assertIn(f"{table[-1]['sleeve']}: trades with no named authority", wt.problems(table))

    def test_an_owner_decision_not_on_file_fails(self):
        table = copy.deepcopy(wt.rows())
        row = next(r for r in table if r['authority']['kind'] == 'owner')
        row['authority']['ref'] = 'ADR 9999, ledger 1999-01-01'
        found = wt.problems(table)
        self.assertIn(f"{row['sleeve']}: cites ADR 9999, not on file", found)
        self.assertIn(f"{row['sleeve']}: cites ledger 1999-01-01, not on file", found)

    def test_an_owner_row_citing_nothing_checkable_fails(self):
        table = copy.deepcopy(wt.rows())
        row = next(r for r in table if r['authority']['kind'] == 'owner')
        row['authority']['ref'] = 'the owner said so'
        self.assertIn(f"{row['sleeve']}: cites no ADR or ledger date, not on file", wt.problems(table))

    def test_a_gate_row_that_is_not_pass_or_incubate_fails(self):
        table = copy.deepcopy(wt.rows())
        row = next(r for r in table if r['authority']['kind'] == 'gate')
        row['authority']['ref'] = f"FAIL in lab/results/{row['sleeve']}.json"
        self.assertIn(f"{row['sleeve']}: a gate row whose results file says FAIL", wt.problems(table))

    def test_cli_exits_one_on_a_problem(self):
        with mock.patch.object(wt, 'problems', return_value=['x: trades with no named authority']):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(wt.main([]), 1)

    def test_gaps_name_issue_rows_only(self):
        table = [{'sleeve': 'a', 'authority': {'kind': 'issue', 'ref': '#1'}},
                 {'sleeve': 'b', 'authority': {'kind': 'owner', 'ref': 'ADR 0038'}},
                 {'sleeve': 'c', 'authority': {'kind': 'rule', 'ref': 'AGENTS.md "Execution safety"'}}]
        self.assertEqual(wt.gaps(table), ['a: issue only (#1)'])

    def test_the_repo_has_no_gaps_and_the_mirror_is_retired(self):  # #3024
        table = wt.rows()
        self.assertEqual(wt.gaps(table), [])
        self.assertNotIn('hl-testnet-mirror', {r['sleeve'] for r in table})
        probes = next(r for r in table if r['sleeve'] == 'probes')
        self.assertEqual(probes['authority'], {'kind': 'rule', 'ref': 'AGENTS.md "Execution safety"'})

    def test_a_new_owner_path_without_a_look_date_or_kill_fails(self):  # #2917, with a fake sleeve
        table = copy.deepcopy(wt.rows()) + [{
            'sleeve': 'fake-book', 'path': 'owner-decision sleeve', 'venue': 'alpaca', 'switches': ['LAB_LIVE_EXECUTE'],
            'allocation': 0.01, 'allocation_basis': 'cap of equity', 'kill': None, 'pause': None,
            'authority': {'kind': 'owner', 'ref': 'ADR 0038'}, 'evidence': 'forward', 'evidence_ref': 'x', 'code': 'x'}]
        self.assertIn('fake-book: trades without a gate verdict with no pre-registered look date and no kill (#2917)',
                      wt.problems(table))
        table[-1].update(kill='-10% from peak', look={'on': '2027-04-02', 'ref': 'lab/no/such-preregistration.md'})
        self.assertIn("fake-book: trades without a gate verdict with a look date whose pre-registration "
                      "'lab/no/such-preregistration.md' is not a file (#2917)", wt.problems(table))
        table[-1]['look']['ref'] = 'lab/research/studies/forward_scorecard_preregistration.md'
        self.assertEqual(wt.problems(table), [])
        table[-1]['bet'] = False  # a flatten or a cash buffer is no bet: no look needed
        table[-1].update(kill=None, look=None)
        self.assertEqual(wt.problems(table), [])

    def test_the_owned_books_look_at_the_forward_scorecard_and_the_questions_are_listed(self):
        from lab.research.studies import forward_scorecard as fs
        table = {r['sleeve']: r for r in wt.rows()}
        for name in fs.OWNED:
            self.assertEqual(table[name]['look']['on'], fs.LOOK_ON)
            self.assertTrue(table[name]['kill'], name)
        self.assertEqual(sorted(q.split(':')[0] for q in wt.questions(list(table.values()))), ['demo-perps', 'kalshi-demo'])

    def test_an_answered_owner_question_must_leave_the_list(self):
        table = copy.deepcopy(wt.rows())
        row = next(r for r in table if r['sleeve'] == 'kalshi-demo')
        row.update(kill='-10% from peak', look={'on': '2027-04-02', 'ref': 'lab/research/studies/forward_scorecard_preregistration.md'})
        self.assertIn('kalshi-demo: has its look and kill now; drop it from OWNER_QUESTIONS', wt.problems(table))

    def test_a_rule_row_citing_no_agents_section_fails(self):
        table = copy.deepcopy(wt.rows())
        row = next(r for r in table if r['authority']['kind'] == 'rule')
        row['authority']['ref'] = 'AGENTS.md "No such section"'
        self.assertIn(f"{row['sleeve']}: cites AGENTS.md \"No such section\", not an AGENTS.md section", wt.problems(table))


if __name__ == '__main__':
    unittest.main()
