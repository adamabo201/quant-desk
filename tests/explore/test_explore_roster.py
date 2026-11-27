"""The explore-tier roster (lab/explore/roster.py, lab/explore/PROTOCOL.md, #505).

- The committed cohort-1 roster and the PASS/INCUBATE sleeve cards validate.
- The validator refuses every breach the protocol names.
- The luck benchmark, the card model estimates and the sizing bounds match their formulas and the strategy code.

Offline and deterministic: nothing reads the clock or the network, and nothing is written under lab/results. The
promotion-claim tests build a throwaway git repository in a temporary directory."""
import ast
import contextlib
import copy
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from statistics import NormalDist
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.explore import roster as explore
from lab.calendars import nyse as nyse_calendar

ROOT = Path(__file__).resolve().parents[2]
ROSTER = explore.load(explore.ROSTER)
CARDS = explore.load(explore.CARDS)
CLOSE_MEMBERS = {'ibs-reversion', 'ibs-international-replication', 'ibs-sectors-replication', 'rsi2-pullback',
                 'turn-of-month', 'pre-fomc'}
NOT_READY = {'crypto-risk-regime': ['venue-pending'], 'crypto-xsmom': ['venue-pending'],
             'etf-sma-trend-atr-stop': ['exit-overlay'], 'news-drift-big-names': ['alt-data'],
             'three-pillar-score': ['alt-data'], 'pre-fomc': ['next-row-calendar'],
             'turn-of-month': ['next-row-calendar']}
START = '2026-10-19'  # a Monday session after registration, for the start-date cases


def roster():
    return copy.deepcopy(ROSTER)


def after_registration(adm: dict) -> set[str]:
    """Backtests whose holdout look came after the roster's registration date. PROTOCOL.md section 2 lists every
    backtest whose holdout was seen *by* registration; explore.problems leaves a later one (e.g. options-sentiment-timing,
    FAIL on 2026-10-07, #632) to a later cohort's own roster PR, neither a member nor excluded here."""
    registered = explore._date(ROSTER['registered'])
    return {n for n, v in adm.items() if v['kind'] == 'backtest'
            and (seen := explore._date(((explore._results(n, explore.RESULTS) or {}).get('holdout') or {}).get('at')))
            and seen > registered}


def member(r, name):
    return next(m for m in r['member'] if m['experiment'] == name)


def resize(r):
    """Give every member the size the decided rule computes (after a test adds or changes members)."""
    sizes = explore.cohort_sizes(r)
    for m in r['member']:
        m['size'] = sizes[m['experiment']]
    return r


def digest(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file()}


def _rmtree(path):
    """Removes a test's temporary tree, read-only entries included: on Windows a read-only file blocks the unlink, so
    the failed entry and its parent are made writable and the unlink is retried. The earlier walk set every directory
    to S_IWRITE (0o200 on Linux) before descending, so the tree stayed behind in TMPDIR on every Linux run (#2118)."""
    def unlock(func, entry, _exc):
        for p in {entry, os.path.dirname(entry)}:
            os.chmod(p, stat.S_IRWXU)
        func(entry)
    shutil.rmtree(path, onexc=unlock)


_SNAPSHOT: list[Path] = []


def setUpModule():
    """One copy of lab/experiments and the matching lab/results files in a temporary directory, read by every test
    that only reads them: ``problems`` re-reads about 480 files per call, and on the owner's PC the repository sits on
    a Windows mount where each read costs a millisecond or more (#1797: the module took 841 s, nearly all of it reads)."""
    tmp = Path(tempfile.mkdtemp())
    _SNAPSHOT[:] = [tmp]
    _copy_committed_lab(tmp)


def _copy_committed_lab(tmp: Path):
    experiments, results = tmp / 'experiments', tmp / 'results'
    experiments.mkdir()
    results.mkdir()
    for spec in explore.EXPERIMENTS.glob('*.toml'):
        shutil.copy(spec, experiments / spec.name)
        if (explore.RESULTS / f'{spec.stem}.json').exists():
            shutil.copy(explore.RESULTS / f'{spec.stem}.json', results / f'{spec.stem}.json')


def tearDownModule():
    _rmtree(_SNAPSHOT.pop())


def snapshot() -> dict:
    """``experiments_dir`` and ``results_dir`` of the module's snapshot, for a test that reads but never writes."""
    return {'experiments_dir': _SNAPSHOT[0] / 'experiments', 'results_dir': _SNAPSHOT[0] / 'results'}


def copy_lab(test) -> tuple[Path, Path]:
    """The snapshot's experiments and results, copied into a fresh temporary directory the test may edit; another
    module that imports this helper (no ``setUpModule`` ran) gets them copied from the repository."""
    tmp = Path(tempfile.mkdtemp())
    test.addCleanup(_rmtree, tmp)
    if _SNAPSHOT:
        shutil.copytree(_SNAPSHOT[0] / 'experiments', tmp / 'experiments')
        shutil.copytree(_SNAPSHOT[0] / 'results', tmp / 'results')
    else:
        _copy_committed_lab(tmp)
    return tmp / 'experiments', tmp / 'results'


class TempTreesAreRemoved(unittest.TestCase):
    def test_rmtree_leaves_nothing_behind_read_only_entries_included(self):
        # #2118: the old helper left every copy_lab tree in TMPDIR as 0o200 dirs the PC runner could not delete.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        tree = tmp / 'tree'
        (tree / 'experiments' / 'deep').mkdir(parents=True)
        (tree / 'experiments' / 'deep' / 'a.toml').write_text('x')
        (tree / 'experiments' / 'deep' / 'a.toml').chmod(stat.S_IREAD)
        (tree / 'results').mkdir()
        _rmtree(tree)
        self.assertFalse(tree.exists())


class CommittedRoster(unittest.TestCase):
    def test_roster_and_sleeve_cards_validate(self):
        self.assertEqual(explore.problems(roster()), [])
        self.assertEqual(explore.card_problems(copy.deepcopy(CARDS)), [])
        self.assertIs(type(explore.validate(roster())), dict)

    def test_members_are_exactly_the_mechanical_admission_set_and_all_fail(self):
        adm = explore.admission()
        admitted = {n for n, v in adm.items() if not v['reasons']} - after_registration(adm)
        self.assertEqual({adm[n]['verdict'] for n in admitted}, {'FAIL'})
        members = {m['experiment'] for m in ROSTER['member']}
        self.assertEqual(members, admitted)
        self.assertEqual(len(members), 27)
        venues = [m['venue'] for m in ROSTER['member']]
        self.assertEqual((venues.count('alpaca-explore'), venues.count('crypto-demo')), (25, 2))

    def test_a_holdout_verdict_other_than_fail_is_not_admitted(self):
        experiments, results = copy_lab(self)
        state = json.loads((results / 'halloween.json').read_text(encoding='utf-8'))
        state['verdict'] = 'DEVELOPED'
        (results / 'halloween.json').write_text(json.dumps(state))
        self.assertEqual(explore.admission(experiments, results)['halloween']['reasons'], ['not-fail'])
        found = explore.problems(roster(), experiments_dir=experiments, results_dir=results)
        self.assertTrue(any('not admitted by mechanical-v1' in p for p in found), found)

    def test_every_spec_is_accounted_for_and_every_fail_backtest_is_a_member(self):
        adm = explore.admission()
        later = after_registration(adm)
        members = {m['experiment'] for m in ROSTER['member']}
        excluded = {e['experiment']: e for e in ROSTER['excluded']}
        self.assertEqual(members | set(excluded), set(adm) - later)
        self.assertFalse(members & set(excluded))
        fails = {n for n, v in adm.items() if v['verdict'] == 'FAIL' and v['kind'] == 'backtest'
                 and v['execution'] in explore.TRADED_EXECUTION and 'perps' not in v['reasons']} - later
        # A dev FAIL that a study records in its state (lab.research.studies.consensus, #613) never had a holdout look, so
        # admission gives it 'no-holdout': it is accounted for as that exclusion, never as a member.
        dev_fails = {n for n in fails if 'no-holdout' in adm[n]['reasons']}
        self.assertEqual({n: excluded.get(n, {}).get('reasons') for n in dev_fails},
                         {n: ['no-holdout'] for n in dev_fails})
        # ADR 0027's rescored FAILs were PASS when the roster was drawn: accounted for as that exclusion, never members
        rescored = {n for n in fails if adm[n]['reasons'] == ['rescored']}
        self.assertEqual(rescored, {'etf-tsmom-ls', 'sma-trend-broad-replication'})
        self.assertEqual(fails - dev_fails - rescored, members)
        for name in ('vix-term-regime-ls', 'ibs-reversion', 'etf-sma-trend-atr-stop', 'crypto-risk-regime',
                     'momentum-turning-points'):  # the program's named near-misses
            self.assertIn(name, members)

    def test_a_holdout_after_registration_is_a_later_cohorts_question(self):
        adm = explore.admission()
        later = after_registration(adm)
        listed = {m['experiment'] for m in ROSTER['member']} | {e['experiment'] for e in ROSTER['excluded']}
        self.assertFalse(later & listed)  # cohort 1 is not re-sized by a later holdout
        self.assertEqual(explore.problems(roster()), [])  # and the validator does not ask for it
        if 'options-sentiment-timing' in adm and adm['options-sentiment-timing']['verdict'] == 'FAIL':
            self.assertIn('options-sentiment-timing', later)  # admitted by the rule, but seen 2026-10-07 (#632)
            self.assertEqual(adm['options-sentiment-timing']['reasons'], [])

    def test_exclusions_carry_the_rules_reasons(self):
        excluded = {e['experiment']: sorted(e['reasons']) for e in ROSTER['excluded']}
        self.assertEqual(excluded['overnight-drift'], ['legs'])
        self.assertEqual(excluded['spy-putwrite-vrp'], ['legs', 'unroutable'])
        self.assertEqual(excluded['crypto-trend-ls-perp'], ['perps'])
        self.assertEqual(excluded['crypto-weekend-reversal'], ['no-holdout', 'perps'])
        # fx-carry-etf-ls (#1008) was pre-registered after the roster and failed the develop bar, so it never had a holdout look
        self.assertEqual(excluded['fx-carry-etf-ls'], ['no-holdout'])
        # crypto-trend-basket-voltarget (queue row 6) had its one holdout look after the roster: a later cohort's question
        self.assertNotIn('crypto-trend-basket-voltarget', excluded)
        # treasury-curve-duration (queue row 7) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['treasury-curve-duration'], ['no-holdout'])
        # gold-real-rate-timing (queue row 13) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['gold-real-rate-timing'], ['no-holdout'])
        # dollar-cycle-em-equity (queue row 15) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['dollar-cycle-em-equity'], ['no-holdout'])
        # bitcoin-hash-ribbons (queue row 42) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['bitcoin-hash-ribbons'], ['no-holdout'])
        # stablecoin-supply-bitcoin (queue row 46) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['stablecoin-supply-bitcoin'], ['no-holdout'])
        # macro-momentum-duration (queue row 26) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['macro-momentum-duration'], ['no-holdout'])
        # month-end-rebalancing-flow (queue row 28) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['month-end-rebalancing-flow'], ['no-holdout'])
        # copper-gold-duration (queue row 29) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['copper-gold-duration'], ['no-holdout'])
        # sector-residual-momentum (queue row 30) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['sector-residual-momentum'], ['no-holdout'])
        # breakeven-tips-rotation (queue row 31) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['breakeven-tips-rotation'], ['no-holdout'])
        # high-yield-credit-trend (queue row 32) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['high-yield-credit-trend'], ['no-holdout'])
        # inflation-momentum-commodities (queue row 33) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['inflation-momentum-commodities'], ['no-holdout'])
        # treasury-auction-cycle (queue row 36) was pre-registered after the roster and stopped on costs: never a holdout
        self.assertEqual(excluded['treasury-auction-cycle'], ['no-holdout'])
        # stock-bond-correlation-hedge (queue row 38) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['stock-bond-correlation-hedge'], ['no-holdout'])
        # consumer-sentiment-contrarian (queue row 44) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['consumer-sentiment-contrarian'], ['no-holdout'])
        # fed-policy-stance-equity (queue row 40) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['fed-policy-stance-equity'], ['no-holdout'])
        # factor-etf-momentum (queue row 43) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['factor-etf-momentum'], ['no-holdout'])
        # cot-hedging-pressure-commodities (queue row 41) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['cot-hedging-pressure-commodities'], ['no-holdout'])
        # fed-net-liquidity-equity (queue row 48) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['fed-net-liquidity-equity'], ['no-holdout'])
        # bitcoin-mvrv-valuation (queue row 45) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['bitcoin-mvrv-valuation'], ['no-holdout'])
        # bitcoin-network-growth (queue row 47) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['bitcoin-network-growth'], ['no-holdout'])
        # us-m2-bitcoin (queue row 49) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['us-m2-bitcoin'], ['no-holdout'])
        # stablecoin-supply-ether (queue row 50) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['stablecoin-supply-ether'], ['no-holdout'])
        # coinbase-premium-bitcoin (queue row 51) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['coinbase-premium-bitcoin'], ['no-holdout'])
        # eth-btc-ratio-rotation (queue row 53) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['eth-btc-ratio-rotation'], ['no-holdout'])
        # bitcoin-leads-nasdaq (queue row 54) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['bitcoin-leads-nasdaq'], ['no-holdout'])
        # bitcoin-leads-nasdaq-presample (queue row 55) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['bitcoin-leads-nasdaq-presample'], ['no-holdout'])
        # bitcoin-leads-small-caps (queue row 56) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['bitcoin-leads-small-caps'], ['no-holdout'])
        # crypto-fear-greed-bitcoin-carry (queue row 57) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['crypto-fear-greed-bitcoin-carry'], ['no-holdout'])
        # fomc-cycle-even-weeks (queue row 34) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['fomc-cycle-even-weeks'], ['no-holdout'])
        # growth-trend-equity-timing (queue row 25) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['growth-trend-equity-timing'], ['no-holdout'])
        # bond-equity-cross-momentum (queue row 24) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['bond-equity-cross-momentum'], ['no-holdout'])
        # sector-52w-high-rotation (queue row 18) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['sector-52w-high-rotation'], ['no-holdout'])
        # golden-cross-etf (queue row 63) was pre-registered after the roster with a pinned forward holdout; the other
        # three (rows 64-66) failed develop: never a holdout
        for name in ('golden-cross-etf', 'macd-trend-etf', 'high-52w-trend-etf', 'low-52w-rebound-etf'):
            self.assertEqual(excluded[name], ['no-holdout'])
        # curve-slope-sector-tilt (queue row 17) was pre-registered after the roster and failed develop: never a holdout
        self.assertEqual(excluded['curve-slope-sector-tilt'], ['no-holdout'])
        # oil-shock-equity-timing (queue row 16) was pre-registered after the roster with a pinned forward holdout
        self.assertEqual(excluded['oil-shock-equity-timing'], ['no-holdout'])
        # credit-spread-equity-filter (queue row 11) had its one holdout look after the roster: a later cohort's question
        self.assertNotIn('credit-spread-equity-filter', excluded)
        gated = {n for n, r in excluded.items() if r == ['gated']}
        self.assertEqual(gated, {'etf-sma-trend', 'crypto-trend', 'crypto-trend-basket',
                                 'crypto-trend-atr-stop', 'crypto-trend-basket-atr-stop',
                                 'etf-sma-trend-volmanaged'})
        # ADR 0027 (2026-10-25) rescored two seen PASS verdicts to FAIL on returns above T-bills
        self.assertEqual({n for n, r in excluded.items() if r == ['rescored']}, {'etf-tsmom-ls', 'sma-trend-broad-replication'})
        # Correction 10: a card for each gated backtest. A PASS/INCUBATE whose one holdout look came after the
        # roster's registration is a later cohort's question, not an exclusion here (PROTOCOL.md section 2), but
        # explore.card_problems still wants its card: etf-tsmom-ls-presample-replication (PASS 2026-10-07, #617).
        registered = explore._date(ROSTER['registered'])
        later_gated = {n for n, v in explore.admission().items() if v['reasons'] == ['gated'] and (
            seen := explore._date(((explore._results(n, explore.RESULTS) or {}).get('holdout') or {}).get('at')))
            and seen > registered}
        self.assertEqual(later_gated & set(excluded), set())
        self.assertEqual({s['experiment'] for s in CARDS['sleeve']}, gated | later_gated)
        # 8 studies at registration, plus ai-intraday-news (W6a, a forward study pre-registered after the roster) and
        # discovery-null-calibration (D1, #615, a synthetic gate study pre-registered after the roster) and
        # crypto-funding-carry-xs (#908, a carry study pre-registered after the roster) and perp-funding-carry-hl1
        # (#971, a forward-only Hyperliquid carry shadow pre-registered after the roster) and okx-futures-basis-carry
        # (queue row 12, a dated-futures carry study pre-registered after the roster), and the three 2026-10-23 Kalshi
        # studies (queue rows 19-21) and their forward shadow (row 22, ADR 0023), and binance-quarterly-basis-carry
        # (queue row 14, row 12's study on the Binance archive), and polymarket-smart-money-follow (row 23), and
        # crypto-intraday-momentum (row 27, an intraday study), and the two Polymarket studies of ADR 0026 (rows 58-59),
        # and gemini-8k-earnings-surprise (#1764, row 68), and fed-implied-etf-timing (#1847), and kalshi-range-density (#2258),
        # and overnight-perp-lead (row 76, #2474), overnight-perp-session and perp-premarket-lead (rows 77-78, #2533),
        # and the three Kalshi tape studies of #2630 (rows 79-81), and tokenized-gap-live-rule (row 83, #2723), and
        # desk-reality-check (E2, #2797, a report-only gate study of the recorded holdout looks), and combined-book
        # (E3, #2798, a report-only backtest of the live book), and cpcv-gate-check-2026-11 (#2886, the CPCV gate check on
        # the PASS/INCUBATE experiments added since 2026-09-26), and kalshi-polymarket-parity-scorecard (row 72, #2944),
        # and the four studies of #2945 (rows 86-89), and polymarket-negrisk-sum-arb (row 73, #2199)
        # and polymarket-ladder-monotonicity-arb (row 74, #2953), and stock-trend-247-price (row 91, #2926),
        # and perp-crowding-funding-oi (row 94, #3254),
        # and perp-liquidation-reversion (row 95, #3255),
        # and kalshi-hourly-spot-lag-post-cutoff (row 79 re-registered, #2958),
        # and kalshi-maker-queue-forward (row 96, #3499)
        self.assertEqual(len([n for n, r in excluded.items() if r == ['study']]), 52)

    def test_config_hypothesis_holdout_and_traded_inputs_are_copied_verbatim(self):
        for m in ROSTER['member'] + CARDS['sleeve']:
            state = json.loads((explore.RESULTS / f"{m['experiment']}.json").read_text(encoding='utf-8'))
            self.assertEqual(json.dumps(m['config'], sort_keys=True), json.dumps(state['selected'], sort_keys=True))
            self.assertEqual(m['hypothesis'], state['hypothesis'])
            self.assertEqual(m['holdout']['sharpe'], state['holdout']['stress']['sharpe'])
        for m in ROSTER['member']:
            spec = explore._spec(m['experiment'], explore.EXPERIMENTS)
            self.assertEqual({k: m[k] for k in explore.FROZEN_SPEC}, explore.frozen_spec(spec))

    def test_member_config_is_the_frozen_config_and_the_spec_blob_is_recorded(self):
        for m in ROSTER['member']:
            config = explore.member_config(m)
            self.assertEqual(config, m['config'])
            self.assertIsNot(config, m['config'])
            spec = explore.EXPERIMENTS / f"{m['experiment']}.toml"
            self.assertEqual(m['spec_blob'], explore.blob_sha(spec.read_bytes()))

    def test_the_live_only_re_pins_rebuild_their_first_blob_and_leave_the_trader_plan_alone(self):
        """#2913: the 14 re-pins of #2880 each rebuild their registered blob from the spec by undoing one `live` line,
        and the field changes nothing the explore trader reads (valid roster, same members, sizes and configs)."""
        repinned = [m for m in ROSTER['member'] if 'first_spec_blob' in m]
        self.assertEqual(len(repinned), 14)
        for m in repinned:
            data = (explore.EXPERIMENTS / f"{m['experiment']}.toml").read_bytes()
            self.assertNotEqual(m['first_spec_blob'], m['spec_blob'])
            self.assertIsNotNone(explore.live_only_origin(data, m['first_spec_blob']), m['experiment'])
        self.assertEqual(explore.problems(ROSTER, **snapshot()), [])
        stripped = roster()
        for m in stripped['member']:
            m.pop('first_spec_blob', None)
        self.assertEqual([m['experiment'] for m in explore.tradeable(ROSTER)],
                         [m['experiment'] for m in explore.tradeable(stripped)])
        self.assertEqual(explore.cohort_sizes(ROSTER), explore.cohort_sizes(stripped))
        self.assertEqual([explore.member_config(m) for m in ROSTER['member']],
                         [explore.member_config(m) for m in stripped['member']])

    def test_close_executed_members_are_labelled_early_signal(self):
        close = {m['experiment'] for m in ROSTER['member'] if m['execution'] == 'close'}
        self.assertEqual(close, CLOSE_MEMBERS)
        for m in ROSTER['member']:
            self.assertEqual(m['signal'], explore.EARLY_SIGNAL if m['execution'] == 'close' else explore.COMPLETED_BARS)
        ibs = member(ROSTER, 'ibs-reversion')
        self.assertLess(ibs['expected_early']['sharpe'], ibs['expected']['sharpe'])  # the 15:30 decay is shown

    def test_readiness_marks_the_members_that_cannot_trade_yet(self):
        self.assertEqual({m['experiment']: m['not_ready'] for m in ROSTER['member'] if not m['ready']}, NOT_READY)
        tradeable = {m['experiment'] for m in explore.tradeable(ROSTER)}
        self.assertEqual(len(tradeable), 20)
        self.assertFalse(tradeable & set(NOT_READY))

    def test_the_start_is_unset_so_no_order_can_go_out(self):
        self.assertEqual((ROSTER['start'], ROSTER['review']), ('', ''))
        self.assertTrue(any('start is unset' in p for p in explore.problems(roster(), trading=True)))
        with self.assertRaises(explore.RosterError):
            explore.validate(roster(), trading=True)

    def test_sizes_are_the_decided_rule_and_the_account_is_partitioned(self):
        sizes = explore.cohort_sizes(ROSTER)
        self.assertEqual({m['experiment']: m['size'] for m in ROSTER['member']}, sizes)
        alpaca = [m for m in ROSTER['member'] if m['venue'] == 'alpaca-explore']
        long = sum(m['size'] * explore.max_long_gross(m['strategy'], m['config']) for m in alpaca)
        self.assertLessEqual(long, 0.95)
        self.assertLessEqual(long + ROSTER['budgets']['alpaca-explore']['reserved']['ai-same-day'], 1.0)
        self.assertGreater(long, 0.94)
        self.assertEqual(member(ROSTER, 'pre-fomc')['size'], 0.1)  # the one member at the 10% cap
        self.assertEqual({m['kill'] for m in ROSTER['member']}, {ROSTER['rules']['member_kill']})

    def test_planned_cohort_two_names_every_source_owner_asked_about(self):
        sources = ' '.join(p['source'] for p in ROSTER['planned']).lower()
        for word in ('crypto', 'movers', 'meme', 'insider', 'congress', 'candle', 'vwap'):
            self.assertIn(word, sources)
        self.assertEqual({p['roster_by'] for p in ROSTER['planned']}, {'2026-11-02'})

    def test_nothing_under_lab_results_is_written_and_nothing_online_is_imported(self):
        before = digest(explore.RESULTS)
        explore.problems(roster(), trading=True)
        explore.card_problems(copy.deepcopy(CARDS))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(explore.main(), 0)
        self.assertIn('valid (exploration, not evidence)', out.getvalue())
        self.assertEqual(digest(explore.RESULTS), before)
        tree = ast.parse((ROOT / 'lab' / 'explore' / 'roster.py').read_text(encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split('.')[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {(node.module or '').split('.')[0]} | {a.name for a in node.names}
        self.assertFalse(imported & {'registry', 'live', 'urllib', 'requests', 'http', 'socket', 'time', 'os'})
        calls = {ast.unparse(n.func).split('.')[-1] for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.assertFalse(calls & {'open', 'write_text', 'write_bytes', 'unlink', 'mkdir', 'now', 'today', 'time'})


class Refusals(unittest.TestCase):
    def refused(self, r, needle, trading=False, **dirs):
        dirs = dirs or snapshot()
        found = explore.problems(r, trading=trading, **dirs)
        self.assertTrue(any(needle in p for p in found), f'{needle!r} not in {found}')
        with self.assertRaises(explore.RosterError):
            explore.validate(r, trading=trading, **dirs)

    def test_a_config_that_differs_from_its_results_json(self):
        for change in (lambda c: c.update(threshold=0.9), lambda c: c.update(smooth=1.0),  # value, then int -> float
                       lambda c: c.update(extra=1), lambda c: c.pop('off')):
            r = roster()
            change(member(r, 'vix-term-regime-ls')['config'])
            self.refused(r, 'config differs from its results json')

    def test_copied_fields_that_drift(self):
        for field, value in (('hypothesis', 'something else'), ('verdict', 'PASS'), ('strategy', 'sma_trend'),
                             ('gate_reasons', [])):
            r = roster()
            member(r, 'ibs-reversion')[field] = value
            self.refused(r, f'{field} differs')
        r = roster()
        member(r, 'ibs-reversion')['holdout']['sharpe'] += 0.01
        self.refused(r, 'holdout block differs')

    def test_traded_inputs_that_drift_in_the_roster_or_the_spec(self):
        for name, key, value in (('ibs-reversion', 'universe', ['SPY', 'QQQ', 'IWM', 'DIA', 'TQQQ']),
                                 ('vix-term-regime-ls', 'signal_symbols', ['^VIX']),
                                 ('crypto-trend-ls-etf', 'proxies', {}),
                                 ('etf-tsmom', 'instrument', 'perp')):
            r = roster()
            member(r, name)[key] = value
            self.refused(r, f'{key} differs from its spec')
        experiments, results = copy_lab(self)  # the spec edited under a frozen roster
        path = experiments / 'crypto-xsmom.toml'
        path.write_text(path.read_text(encoding='utf-8').replace('"YFI/USD"', '"YFI/USD", "PAXG/USD"'), encoding='utf-8')
        self.refused(roster(), 'universe differs from its spec', experiments_dir=experiments, results_dir=results)

    def test_the_spec_is_frozen_by_its_blob_and_its_fixed_table(self):
        """QA D4 of #507: any spec edit needs a roster edit, a spec [fixed] key cannot change the rule, and the results
        json anchors the universe."""
        cases = [('vix-term-regime-ls', ('"^VIX3M"', '"^VIX9D"'), {'signal_symbols': ['^VIX', '^VIX9D']}),
                 ('crypto-trend-ls-etf', ('IBIT = "BTC/USD"', 'IBIT = "SOL/USD"'),
                  {'proxies': {'IBIT': 'SOL/USD', 'ETHA': 'ETH/USD'}}),
                 ('halloween', ('hypothesis = "', '# an edited comment\nhypothesis = "'), {})]  # even a comment
        for name, (old, new), change in cases:  # spec and roster edited together
            experiments, results = copy_lab(self)
            path = experiments / f'{name}.toml'
            self.assertIn(old, path.read_text(encoding='utf-8'))
            path.write_text(path.read_text(encoding='utf-8').replace(old, new), encoding='utf-8')
            r = roster()
            member(r, name).update(change)
            self.refused(r, 'is not the registered one', experiments_dir=experiments, results_dir=results)
        r = roster()
        member(r, 'halloween')['spec_blob'] = '0' * 40
        self.refused(r, 'is not the registered one')
        edits = (('sector-rs-ls', ('', '\n[fixed]\nlong_only = true\n'),
                  'spec [fixed] long_only = true is not in the frozen config'),  # a half book made long-only
                 ('stock-52w-high-ls', ('[fixed]\n', '[fixed]\ntarget_vol = 0.1\n'), 'spec [fixed] target_vol'),
                 ('vix-term-regime-ls', ('assets = ["SPY", "QQQ"]', 'assets = ["SPY", "QQQ", "TQQQ"]'),
                  'spec [fixed] assets'))
        for name, (old, new), needle in edits:
            experiments, results = copy_lab(self)
            path = experiments / f'{name}.toml'
            before = path.read_text(encoding='utf-8')
            path.write_text(before.replace(old, new, 1) if old else before + new, encoding='utf-8')
            self.assertNotEqual(path.read_text(encoding='utf-8'), before)
            r = roster()
            member(r, name)['spec_blob'] = explore.blob_sha(path.read_bytes())  # so only the [fixed] rule speaks
            self.refused(r, needle, experiments_dir=experiments, results_dir=results)
        experiments, results = copy_lab(self)  # the results json's universe, with the spec and roster agreeing
        state = json.loads((results / 'ibs-reversion.json').read_text(encoding='utf-8'))
        state['universe'] = state['universe'] + ['TQQQ']
        (results / 'ibs-reversion.json').write_text(json.dumps(state), encoding='utf-8')
        self.refused(roster(), 'universe differs from its results json', experiments_dir=experiments,
                     results_dir=results)

    def test_a_re_pin_may_change_only_the_live_switch(self):
        """#2913 (PROTOCOL.md section 3): a re-pinned spec_blob passes only when the spec is its first blob with one
        `live` line changed; anything more, an unknown first blob or a malformed one is refused (fail closed)."""
        def repin(name, edit, first=None):
            experiments, results = copy_lab(self)
            path = experiments / f'{name}.toml'
            before = path.read_bytes()
            path.write_bytes(edit(before))
            self.assertNotEqual(path.read_bytes(), before)
            r = roster()
            m = member(r, name)
            m.setdefault('first_spec_blob', m['spec_blob'])
            if first is not None:
                m['first_spec_blob'] = first
            m['spec_blob'] = explore.blob_sha(path.read_bytes())
            return r, {'experiments_dir': experiments, 'results_dir': results}

        flip = lambda b: b.replace(b'live = false', b'live = true', 1)  # noqa: E731
        for name in ('vix-term-regime-ls',  # re-pinned twice: live = true -> false (#2880) -> true
                     'halloween',  # live = false added in #2880, then flipped
                     'ibs-reversion'):  # a first re-pin of an as-registered spec
            r, dirs = repin(name, flip)
            self.assertEqual(explore.problems(r, **dirs), [], name)
        changed = lambda b: flip(b).replace(b'safe = ["IEF"', b'safe = ["TLT"', 1)  # noqa: E731
        self.assertIn(b'safe = ["IEF"', (explore.EXPERIMENTS / 'halloween.toml').read_bytes())
        r, dirs = repin('halloween', changed)  # live and a config value together
        self.refused(r, 'is not its first blob', **dirs)
        r, dirs = repin('halloween', lambda b: flip(b) + b'# a comment\n')  # even a comment
        self.refused(r, 'is not its first blob', **dirs)
        r, dirs = repin('halloween', flip, first='0' * 40)  # an old blob that cannot be found
        self.refused(r, 'old blob not rebuilt without git', **dirs)
        r, dirs = repin('halloween', flip, first='was 4282c94')
        self.refused(r, 'first_spec_blob must be a 40-hex git blob id', **dirs)
        nested = b'\n[extra]\nlive = false\n'  # a `live` key inside a table is not the switch
        original = (explore.EXPERIMENTS / 'halloween.toml').read_bytes()
        r, dirs = repin('halloween', lambda b: b + nested.replace(b'false', b'true'),
                        first=explore.blob_sha(original + nested))
        self.refused(r, 'changes more than `live`', **dirs)

    def test_a_holdout_long_exposure_above_the_code_bound(self):
        experiments, results = copy_lab(self)
        state = json.loads((results / 'sector-rs-ls.json').read_text(encoding='utf-8'))
        state['holdout']['stress']['avg_long'] = 0.9  # a half book holds at most 0.5 long
        (results / 'sector-rs-ls.json').write_text(json.dumps(state), encoding='utf-8')
        self.refused(roster(), 'holdout average long exposure 0.9 is above the code bound 0.5',
                     experiments_dir=experiments, results_dir=results)

    def test_duplicate_members_and_ids(self):
        r = roster()
        dup = copy.deepcopy(r['member'][0])
        dup['id'] = 'X99'
        r['member'].append(dup)
        self.refused(r, 'duplicate member')
        r = roster()
        r['member'][1]['id'] = r['member'][0]['id']
        self.refused(r, 'missing or duplicate id')

    def test_a_missing_or_empty_card_field(self):
        for field in explore.CARD_FIELDS:
            r = roster()
            del member(r, 'halloween')['card'][field]
            self.refused(r, f'card field {field} missing')
            r = roster()
            member(r, 'halloween')['card'][field] = '' if field != 'role' else []
            self.refused(r, f'card field {field} missing')
        r = roster()
        member(r, 'halloween')['card']['role'] = ['vibes']
        self.refused(r, 'card role')
        r = roster()
        del member(r, 'halloween')['card']
        self.refused(r, 'card missing')
        cards = copy.deepcopy(CARDS)
        del cards['sleeve'][0]['card']['learn']
        self.assertTrue(any('card field learn missing' in p for p in explore.card_problems(cards)))

    def test_sizes_are_recomputed_not_trusted(self):
        r = roster()
        member(r, 'etf-tsmom')['size'] = 0.0961  # +5%: worst-case long 99.9% of the account, over the cohort's 95%
        self.refused(r, 'differs from the equal-risk rule')
        self.refused(r, 'worst-case long exposure')
        r = roster()
        member(r, 'pre-fomc')['size'] = 0.11
        self.refused(r, 'above the venue member cap')
        r = roster()
        member(r, 'vol-carry')['max_long_gross'] = 0.2  # a self-declared bound below the code's 0.4
        self.refused(r, 'max_long_gross must be 0.4, read from its strategy code')
        r = roster()  # all 25 stock members at the cap with a tiny declared bound: sizes are recomputed anyway
        for m in r['member']:
            if m['venue'] == 'alpaca-explore':
                m['size'], m['max_long_gross'] = 0.1, 0.04
        self.refused(r, 'worst-case long exposure')

    def test_readiness_cannot_be_declared(self):
        r = roster()
        member(r, 'news-drift-big-names').update(ready=True, not_ready=[])
        self.refused(r, 'ready must be False')
        r = roster()
        member(r, 'halloween').update(ready=False, not_ready=['alt-data'])
        self.refused(r, 'ready must be True')

    def test_tampered_model_estimates(self):
        for key, field, value in (('expected', 'p_loss', 0.1), ('expected', 'p_kill', 0.0),
                                  ('expected', 'model', 'normal'), ('expected_early', 'sharpe', 1.2)):
            r = roster()
            member(r, 'ibs-reversion')[key][field] = value
            self.refused(r, key)

    def test_membership_must_follow_the_admission_rule(self):
        r = roster()
        extra = copy.deepcopy(member(r, 'halloween'))
        extra.update(id='X98', experiment='overnight-drift')
        r['member'].append(extra)
        r['excluded'] = [e for e in r['excluded'] if e['experiment'] != 'overnight-drift']
        self.refused(r, 'not admitted by mechanical-v1')
        r = roster()
        r['member'] = [m for m in r['member'] if m['experiment'] != 'rsi2-pullback']  # a hand-picked drop
        self.refused(r, 'rsi2-pullback: holdout seen by registration but neither a member nor excluded')
        r = roster()
        r['excluded'].append({'experiment': 'rsi2-pullback', 'reasons': ['legs'], 'why': 'dropped by hand'})
        self.refused(r, 'admits it')
        r = roster()
        next(e for e in r['excluded'] if e['experiment'] == 'overnight-drift')['reasons'] = ['study']
        self.refused(r, 'differ from mechanical-v1')

    def test_rules_signal_venue_kill_and_comparator(self):
        cases = [('ibs-reversion', 'signal', explore.COMPLETED_BARS, 'signal must be'),
                 ('vix-term-regime-ls', 'signal', explore.EARLY_SIGNAL, 'signal must be'),
                 ('crypto-xsmom', 'venue', 'alpaca-explore', 'venue must be'),
                 ('etf-tsmom', 'venue', 'tokenized', 'venue must be'),
                 ('etf-tsmom', 'kill', -0.3, 'kill must be the cohort rule'),
                 ('etf-tsmom', 'execution', 'legs', 'execution must be'),
                 ('crypto-xsmom', 'comparator', 'spy', 'does not match its asset class'),
                 ('etf-tsmom', 'comparator', 'passive-crypto', 'does not match its asset class'),
                 ('etf-tsmom', 'comparator', 'btc', 'comparator must be one of')]
        for name, field, value, needle in cases:
            r = roster()
            member(r, name)[field] = value
            self.refused(r, needle)

    def test_cohort_level_fields(self):
        for key, value, needle in (('label', 'evidence', 'label must be'), ('schema', 2, 'schema must be'),
                                   ('admission', 'hand-picked', 'admission must be'),
                                   ('box_sessions', 252, 'box_sessions must be')):
            r = roster()
            r[key] = value
            self.refused(r, needle)
        r = roster()
        del r['comparators']['passive-6040']
        self.refused(r, 'comparators must be exactly')


class UserDecisions(unittest.TestCase):
    """The owner's 2026-09-28 decisions on #507: the roster encodes them and the validator refuses any other value."""

    def refused(self, r, needle):
        found = explore.problems(r, **snapshot())
        self.assertTrue(any(needle in p for p in found), f'{needle!r} not in {found}')

    def test_the_roster_records_the_decided_values(self):
        rules, budgets, promotion = ROSTER['rules'], ROSTER['budgets'], ROSTER['promotion']
        self.assertEqual((rules['member_kill'], rules['tier_pause'], rules['sizing'], rules['decided'], rules['by']),
                         (-0.2, -0.1, 'equal-risk', '2026-09-28', 'user'))
        self.assertEqual(ROSTER['box_sessions'], 126)
        alpaca = budgets['alpaca-explore']
        self.assertEqual((alpaca['member_cap'], alpaca['max_long_gross'], alpaca['reserved']),
                         (0.1, 0.95, {'ai-same-day': 0.05}))
        self.assertEqual((budgets['crypto-demo']['budget_env'], budgets['crypto-demo']['budget_usd']),
                         ('EXPLORE_CRYPTO_BUDGET_USD', 5000))
        self.assertEqual((promotion['tier'], promotion['min_forward_sessions']), ('INCUBATE', 126))
        # #2322: INCUBATE is the rule in force (AGENTS.md, ADR 0007), not a reading awaiting confirmation, so no
        # stale confirmation flag stays in the code or the roster
        self.assertFalse(hasattr(explore, 'PROMOTION_TIER_CONFIRMED'))
        self.assertNotIn('tier_confirmed', promotion)
        self.assertEqual(promotion['override'],
                         {'min_holdout_days': 126, 'min_holdout_alpha_t': math.inf, 'min_holdout_t': 3.15})
        self.assertEqual(promotion['override'], explore.promotion_override(27))
        self.assertEqual((promotion['cohort_n'], promotion['fwer']), (27, 0.05))

    def test_other_values_are_refused(self):
        cases = [(('rules', 'member_kill'), -0.25, 'rules.member_kill'),
                 (('rules', 'tier_pause'), -0.15, 'rules.tier_pause'),
                 (('rules', 'sizing'), 'equal-weight', 'rules.sizing'),
                 (('rules', 'decided'), '2026-09-27', 'rules must record'),
                 (('rules', 'by'), 'agent', 'rules must record'),
                 (('budgets', 'alpaca-explore', 'member_cap'), 0.15, 'member_cap must be 0.1'),
                 (('budgets', 'alpaca-explore', 'max_long_gross'), 1.0, 'cohort long exposure plus reserved'),
                 (('budgets', 'alpaca-explore', 'max_long_gross'), 1.0, 'max_long_gross must be 0.95'),
                 (('budgets', 'alpaca-explore', 'reserved'), {}, 'max_long_gross must be 0.95'),
                 (('budgets', 'crypto-demo', 'budget_usd'), 10000, 'EXPLORE_CRYPTO_BUDGET_USD = 5000'),
                 (('budgets', 'crypto-demo', 'budget_env'), 'PERPS_BUDGET_USD', 'EXPLORE_CRYPTO_BUDGET_USD = 5000'),
                 (('promotion', 'tier'), 'PASS', 'promotion must be tier "INCUBATE"'),
                 (('promotion', 'min_forward_sessions'), 250, 'promotion must be tier'),
                 (('promotion', 'decided'), '2026-09-27', 'promotion must be tier'),
                 (('promotion', 'by'), 'agent', 'promotion must be tier'),
                 (('promotion', 'pass_route'), '', 'promotion.pass_route'),
                 (('promotion', 'override'), {'min_holdout_days': 126, 'min_holdout_alpha_t': math.inf},
                  'promotion.override must be exactly'),  # round 2's override, without the t bar
                 (('promotion', 'override'), {'min_holdout_days': 126, 'min_holdout_alpha_t': math.inf,
                                              'min_holdout_t': 2.8946}, 'promotion.override must be exactly'),
                 (('promotion', 'override'), {'min_holdout_days': 126.0, 'min_holdout_alpha_t': math.inf,
                                              'min_holdout_t': 3.15}, 'promotion.override must be exactly'),
                 (('promotion', 'cohort_n'), 12, 'cohort_n = 27'),
                 (('promotion', 'fwer'), 0.5, 'fwer = 0.05')]
        for path, value, needle in cases:
            r = roster()
            node = r
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            self.refused(r, needle)
        r = roster()
        del r['promotion']
        self.refused(r, 'promotion must be tier')


VIX_CONFIG = member(ROSTER, 'vix-term-regime-ls')['config']
OVERRIDE = '[promotion]\nmin_holdout_days = 126\nmin_holdout_alpha_t = inf\nmin_holdout_t = 3.15\n'
END = '2027-04-20'  # session 126 from START: the pinned end of the one look


def promotion_toml(first=START, end=END, universe='["SPY", "QQQ"]', strategy='vix_regime_ls', fixed=None,
                   override=OVERRIDE, signals='["^VIX", "^VIX3M"]') -> str:
    """A promotion experiment of vix-term-regime-ls: its frozen strategy, config ([fixed], no grid) and inputs, with a
    pinned holdout window."""
    params = ''.join(f'{k} = {json.dumps(v)}\n' for k, v in sorted((VIX_CONFIG if fixed is None else fixed).items()))
    window = json.dumps([first] + ([end] if end else []))
    return (f'hypothesis = "Forward holdout of the frozen vix-term-regime-ls rule (test fixture)."\n'
            f'strategy = "{strategy}"\nuniverse = {universe}\nsignal_symbols = {signals}\n'
            f'benchmark = "SPY"\ndev = ["2007-06-01", "2017-12-29"]\nholdout = {window}\n\n[fixed]\n{params}\n'
            + override)  # JSON strings, numbers and lists of strings are valid TOML


def started(r=None):
    r = roster() if r is None else r
    r['start'], r['review'] = START, explore.review_date(date.fromisoformat(START)).isoformat()
    return r


def registration(path: Path, name: str) -> dict:
    """A member's promotion table as registered in the PR that adds the toml (before any merge or result)."""
    return {'tier': 'INCUBATE', 'experiment': name, 'toml_pr': 601, 'toml_blob': explore.blob_sha(path.read_bytes())}


def result(verdict='INCUBATE', days=126, t=4.0, looks=1, end=END, config=None) -> str:
    return json.dumps({'verdict': verdict, 'selected': VIX_CONFIG if config is None else config,
                       'holdout': {'at': '2027-05-01T00:00:00+00:00', 'looks': looks,
                                   'stress': {'start': START, 'end': end, 'days': days, 't_stat': t}}})


class PromotionGate(unittest.TestCase):
    """registry.verdict, which live.passing reads, enforces the promotion toml's [promotion] table itself: the days, the
    INCUBATE cap and the cohort's t bar. The roster registration is a record (QA D1 of #507)."""

    def test_the_registry_enforces_the_override(self):
        from lab.research import registry
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(_rmtree, tmp)
        (tmp / 'vix-fwd.toml').write_text(promotion_toml())
        with patch.object(registry, 'EXPERIMENTS', tmp):
            exp = registry.Experiment.load('vix-fwd')
        self.assertEqual(exp.promotion, {**registry.DEFAULT_PROMOTION, **explore.promotion_override(27)})
        self.assertEqual(exp.holdout, (START, END))  # the registry evaluates the pinned window only
        strong = {'sharpe': 1.5, 't_stat': 3.5, 'max_dd': -0.05, 'days': 130, 'alpha_t': 3.0, 'beta': 0.1}

        def verdict(**holdout):
            state = {'dev_dsr': 0.95, 'trials': 1, 'holdout': {'looks': 1, 'stress': {**strong, **holdout}}}
            return registry.verdict(exp, state)[0]

        self.assertEqual(verdict(), 'INCUBATE')
        self.assertEqual(verdict(t_stat=2.5), 'FAIL')      # 130 sessions, below the cohort bar
        self.assertEqual(verdict(t_stat=3.15), 'INCUBATE')  # exactly the published bar clears it
        self.assertEqual(verdict(t_stat=3.1499), 'FAIL')
        self.assertEqual(verdict(sharpe=1.2, t_stat=1.2, alpha_t=0.6, days=126), 'FAIL')  # QA's round-3 case
        self.assertEqual(verdict(sharpe=9.0, t_stat=50.0, alpha_t=50.0, days=500), 'INCUBATE')  # never PASS
        self.assertEqual(verdict(days=125), 'FAIL')
        self.assertEqual(verdict(alpha_t=0.4), 'FAIL')  # INCUBATION's own alpha t 0.5 still binds
        self.assertEqual((registry.DEFAULT_PROMOTION['min_holdout_days'], registry.DEFAULT_PROMOTION['min_holdout_t']),
                         (250, 1.0))  # the default bars are untouched
        self.assertEqual((explore.DEFAULT_HOLDOUT_DAYS, explore.DEFAULT_HOLDOUT_T),
                         (registry.DEFAULT_PROMOTION['min_holdout_days'], registry.DEFAULT_PROMOTION['min_holdout_t']))


class PromotionClaims(unittest.TestCase):
    """A member's promotion table registers its one promotion experiment and records its one look:

    - registered in the PR that adds the toml: the exact [promotion] override and a pinned holdout window;
    - once there is a result: the merge into develop (GitHub's merged_at and merge commit) before the holdout, one look
      ending at the pinned end, INCUBATE (at or above the cohort bar) or FAIL, never PASS.
    """
    NAME = 'vix-term-regime-fwd'
    BASE = '2026-10-10T12:00:00+00:00'       # develop's commit before the promotion branch
    COMMITTED = '2026-10-15T12:00:00+00:00'  # the promotion toml's first commit, on its branch
    MERGED = '2026-10-16T12:00:00+00:00'     # its PR's merge commit on develop

    def git(self, *args, at=None):
        env = {**os.environ, 'GIT_AUTHOR_DATE': at or self.COMMITTED, 'GIT_COMMITTER_DATE': at or self.COMMITTED,
               'GIT_TERMINAL_PROMPT': '0'}
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=explore-test', '-c',
                               'user.email=explore-test@example.invalid', '-c', 'commit.gpgsign=false',
                               '-c', 'core.pager=cat', '-c', 'core.autocrlf=false', *args],
                              check=True, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL).stdout.strip()

    def fixture(self, commit=True, at=None, merged=None, outcome=True, record=True, verdict='INCUBATE', days=126,
                t=4.0, looks=1, result_end=END, config=None, **toml):
        experiments, results = copy_lab(self)
        self.repo = experiments.parent
        self.git('init', '-q', '-b', 'develop')
        (self.repo / 'README').write_bytes(b'explore promotion test repository\n')
        self.git('add', 'README')
        self.git('commit', '-q', '-m', 'base', at=self.BASE)
        path = experiments / f'{self.NAME}.toml'
        path.write_bytes(promotion_toml(**toml).encode('utf-8'))
        claim = registration(path, self.NAME)
        if commit:
            self.git('checkout', '-q', '-b', 'research/vix-fwd')
            self.git('add', f'experiments/{self.NAME}.toml')
            self.git('commit', '-q', '-m', 'pre-register the promotion experiment', at=at)
            sha, when = self.git('log', '-1', '--format=%H %cI').split(' ')
            self.git('checkout', '-q', 'develop')
            self.git('merge', '-q', '--no-ff', '--no-edit', '-m', 'Merge #601', 'research/vix-fwd',
                     at=merged or self.MERGED)
            merge, merged_at = self.git('log', '-1', '--format=%H %cI').split(' ')
        else:
            sha, when, merge, merged_at = '0' * 40, self.COMMITTED, '0' * 40, self.MERGED
        if outcome == 'develop':  # develop ran on the dev window; no look yet
            (results / f'{self.NAME}.json').write_text(json.dumps({'selected': config or VIX_CONFIG}))
        elif outcome:  # the look has happened, so the record carries the merge
            if record:
                claim.update(toml_first_commit=sha, toml_first_commit_at=when, toml_merge_commit=merge,
                             toml_merged_at=merged_at)
            (results / f'{self.NAME}.json').write_text(result(verdict, days, t, looks, result_end, config))
        r = started()
        member(r, 'vix-term-regime-ls')['promotion'] = claim
        return r, {'experiments_dir': experiments, 'results_dir': results}

    def found(self, r, dirs, **claim):
        member(r, 'vix-term-regime-ls')['promotion'].update(claim)
        for key in [k for k, v in claim.items() if v is ...]:
            del member(r, 'vix-term-regime-ls')['promotion'][key]
        return explore.problems(r, trading=True, **dirs)

    def assert_refused(self, found, needle):
        self.assertTrue(any(needle in p for p in found), f'{needle!r} not in {found}')

    def test_a_registration_and_its_record_that_follow_the_rule_are_accepted(self):
        r, dirs = self.fixture()
        status, history = explore.first_commit(dirs['experiments_dir'] / f'{self.NAME}.toml')
        self.assertEqual(status, 'ok')
        self.assertEqual([explore._instant(at) for at in history['parents_at']], [explore._instant(self.BASE)])
        self.assertEqual(explore.problems(r, trading=True, **dirs), [])
        for fixture in ({'t': 3.15},                     # exactly the published bar
                        {'verdict': 'FAIL', 't': 1.2},   # a failed promotion is a valid record
                        {'outcome': False},              # registered with its toml, no look yet
                        {'outcome': 'develop'},          # develop ran on the dev window
                        {'outcome': False, 'commit': False},
                        {'end': '2027-10-19', 'result_end': '2027-10-19', 'days': 252},  # a longer pinned window
                        {'merged': '2026-10-19T01:00:00+05:00'}):  # 2026-10-18 20:00 UTC: before the start
            r, dirs = self.fixture(**fixture)
            self.assertEqual(explore.problems(r, trading=True, **dirs), [], fixture)

    def test_registrations_and_records_that_skip_the_rule_are_refused(self):
        vix = dict(VIX_CONFIG)
        exact = f'{self.NAME} [promotion] must be exactly'
        frozen = "must test the member's frozen strategy"
        cases = [({}, {'tier': 'PASS'}, 'skips the rule'),
                 ({}, {'experiment': 'vix-term-regime-ls'}, 'new pre-registered experiment'),
                 ({}, {'experiment': 'not-committed'}, 'is not committed'),
                 ({'verdict': 'PASS'}, {}, 'it must be one look, INCUBATE or FAIL'),
                 ({'verdict': 'DEVELOPED'}, {}, 'it must be one look, INCUBATE or FAIL'),
                 ({'looks': 2}, {}, 'it must be one look, INCUBATE or FAIL'),
                 ({'days': 125}, {}, 'INCUBATE needs at least 126 forward'),
                 ({'t': 3.149}, {}, 'below the cohort bar 3.15'),
                 ({'t': 2.8946}, {}, 'below the cohort bar 3.15'),  # the round-2 Šidák-normal bar
                 ({'result_end': '2027-03-31'}, {}, 'not at the pinned end 2027-04-20'),  # an early look
                 ({'result_end': '2027-05-28'}, {}, 'not at the pinned end 2027-04-20'),
                 ({'end': None}, {}, 'must pin its holdout end'),
                 ({'end': '2027-04-19'}, {}, 'at least 126 sessions from 2026-10-19'),  # session 125
                 ({'end': '2027-04-24', 'result_end': '2027-04-24'}, {}, 'must be an NYSE session'),  # a Saturday
                 ({'first': '2026-10-24', 'end': '2027-04-27'}, {}, 'holdout start 2026-10-24 is not a covered'),
                 ({'first': '2026-10-14', 'end': '2027-04-14', 'at': '2026-10-12T12:00:00+00:00',
                   'merged': '2026-10-13T12:00:00+00:00'}, {}, 'forward window starting on or after the cohort start'),
                 ({'config': {**vix, 'threshold': 1.0}}, {}, "not the member's frozen config"),  # results selected
                 ({'outcome': 'develop', 'config': {**vix, 'threshold': 1.0}}, {}, "not the member's frozen config"),
                 ({'fixed': {**vix, 'off': 'short'}}, {}, frozen),      # the toml's config differs
                 ({'fixed': {**vix, 'smooth': 1.0}}, {}, frozen),       # int -> float: exactly, types included
                 ({'strategy': 'sma_trend'}, {}, frozen),               # same config, other strategy
                 ({'universe': '["TQQQ", "SOXL"]'}, {}, frozen),
                 ({'universe': '["QQQ", "SPY"]'}, {}, frozen),          # reordered: exactly, order included
                 ({'override': '[grid]\nthreshold = [0.95, 1.0]\n\n' + OVERRIDE}, {}, frozen),  # a search, not one rule
                 ({'override': ''}, {}, exact),
                 ({'override': '[promotion]\nmin_holdout_days = 126\nmin_holdout_alpha_t = inf\n'}, {}, exact),
                 ({'override': OVERRIDE.replace('3.15', '2.8946')}, {}, exact),
                 ({'override': OVERRIDE + 'min_holdout_sharpe = 0.3\n'}, {}, exact),
                 ({'override': OVERRIDE.replace('126', '100')}, {}, exact),
                 ({'at': '2026-10-19T12:00:00+00:00', 'merged': '2026-10-19T13:00:00+00:00'}, {},
                  'merged into develop before its holdout starts'),
                 ({'merged': '2026-10-19T12:00:00+00:00'}, {}, 'merged into develop before its holdout starts'),
                 ({'merged': '2026-10-20T12:00:00+00:00'}, {'toml_merged_at': self.MERGED},
                  'is dated 2026-10-20 12:00:00+00:00, not before the holdout start'),  # a forged merged_at
                 ({'at': '2026-10-05T12:00:00+00:00'}, {}, 'looks backdated'),  # dated before its parent
                 ({}, {'toml_first_commit': 'f' * 40}, 'git history disagrees'),
                 ({}, {'toml_first_commit_at': '2026-10-01T00:00:00+00:00'}, 'git history disagrees'),
                 ({}, {'toml_merge_commit': 'e' * 40}, 'is not in this history with'),
                 ({}, {'toml_merged_at': '2026-10-14T00:00:00+00:00'}, 'is before the first commit'),
                 ({}, {'toml_first_commit': 'not-a-sha'}, 'the record must carry'),
                 ({}, {'toml_merge_commit': ...}, 'the record must carry'),        # a result without the merge
                 ({'record': False}, {}, 'the record must carry'),                 # a result with no record at all
                 ({}, {'toml_merged_at': '2026-10-16'}, 'the record must carry'),  # no zone
                 ({'outcome': False}, {'toml_merged_at': 'soon'}, 'the record must carry'),
                 ({}, {'toml_pr': None}, 'must record toml_pr'),
                 ({}, {'toml_pr': 0}, 'must record toml_pr'),
                 ({}, {'toml_pr': '601'}, 'must record toml_pr'),
                 ({}, {'toml_blob': 'nope'}, 'must record toml_pr'),
                 ({'commit': False}, {}, 'has no commit in this history')]
        for fixture, claim, needle in cases:
            r, dirs = self.fixture(**fixture)
            self.assert_refused(self.found(r, dirs, **claim), needle)
        r, dirs = self.fixture()
        member(r, 'vix-term-regime-ls')['promotion'] = 'INCUBATE please'
        self.assert_refused(explore.problems(r, **dirs), 'promotion registration must be a table')

    def test_an_override_edited_after_registration_is_refused(self):
        r, dirs = self.fixture(override='')  # first committed without the override
        path = dirs['experiments_dir'] / f'{self.NAME}.toml'
        path.write_text(path.read_text(encoding='utf-8') + OVERRIDE, encoding='utf-8')  # added after the fact
        self.assert_refused(self.found(r, dirs), 'changed since it was registered')
        claim = member(r, 'vix-term-regime-ls')['promotion']
        claim['toml_blob'] = explore.blob_sha(path.read_bytes())  # a recorded blob of the edited file
        self.assert_refused(explore.problems(r, **dirs), 'git history disagrees')

    def test_without_history_the_record_is_not_proof_and_github_anchors_it(self):
        """In a shallow clone (CI) or the production image, the recorded blob catches an accidental edit but not an edit
        with a matching record; GitHub's own record of the merge (fetched by W5c's release check or QA) does."""
        r, dirs = self.fixture()
        path = dirs['experiments_dir'] / f'{self.NAME}.toml'
        claim = member(r, 'vix-term-regime-ls')['promotion']
        pull = {'number': 601, 'base': {'ref': 'develop'}, 'merged_at': '2026-10-16T12:00:00Z',
                'merge_commit_sha': claim['toml_merge_commit']}
        merged = {'sha': claim['toml_blob']}  # GitHub's contents API at the merge commit
        self.assertEqual(explore.merge_anchor_problems(claim, pull, merged, dirs['experiments_dir']), [])
        with patch.object(explore, '_git', return_value=None):
            self.assertEqual(explore.first_commit(path), ('unavailable', None))
            self.assertEqual(explore.problems(r, trading=True, **dirs), [])
            path.write_text(path.read_text(encoding='utf-8').replace('"2027-04-20"', '"2027-05-28"'), encoding='utf-8')  # a longer window, post hoc
            self.assert_refused(explore.problems(r, **dirs), 'changed since it was registered')
            claim['toml_blob'] = explore.blob_sha(path.read_bytes())  # with a matching record
            (dirs['results_dir'] / f'{self.NAME}.json').write_text(result(end='2027-05-28', days=153))
            self.assertEqual(explore.problems(r, trading=True, **dirs), [])  # recorded, not proven
        self.assertTrue(any('the claim records' in p
                            for p in explore.merge_anchor_problems(claim, pull, merged, dirs['experiments_dir'])))

    def test_the_merge_anchor_checks_githubs_record(self):
        r, dirs = self.fixture()
        claim = member(r, 'vix-term-regime-ls')['promotion']
        pull = {'number': 601, 'base': {'ref': 'develop'}, 'merged_at': '2026-10-16T12:00:00Z',
                'merge_commit_sha': claim['toml_merge_commit']}
        merged = {'sha': claim['toml_blob']}
        for change, needle in (({'number': 602}, 'is not the recorded toml_pr'),
                               ({'base': {'ref': 'main'}}, 'into develop'),
                               ({'merged_at': None}, 'not before its holdout start'),
                               ({'merged_at': '2026-10-17T12:00:00Z'}, 'the claim records'),  # a forged merged_at
                               ({'merged_at': '2026-10-19T12:00:00Z'}, 'not before its holdout start'),
                               ({'merge_commit_sha': 'e' * 40}, 'the claim records')):
            found = explore.merge_anchor_problems(claim, {**pull, **change}, merged, dirs['experiments_dir'])
            self.assertTrue(any(needle in p for p in found), (change, found))
        found = explore.merge_anchor_problems(claim, pull, {'sha': 'd' * 40}, dirs['experiments_dir'])
        self.assertTrue(any('at the merge commit as blob' in p for p in found), found)


class PromotionExperiments(unittest.TestCase):
    """Every committed promotion-shaped spec, registered or not, since registry.verdict scores it whatever the roster
    says: it must be registered by one member's promotion table (QA M1 of #507)."""

    def refused(self, r, dirs, needle):
        found = explore.problems(r, **dirs)
        self.assertTrue(any(needle in p for p in found), f'{needle!r} not in {found}')

    def lab(self, **files):
        experiments, results = copy_lab(self)
        for name, text in files.items():
            (experiments / f'{name}.toml').write_text(text)
        return {'experiments_dir': experiments, 'results_dir': results}

    def registered(self, dirs, name, r=None):
        r = started(r)
        member(r, 'vix-term-regime-ls')['promotion'] = registration(dirs['experiments_dir'] / f'{name}.toml', name)
        return r

    def test_a_registered_promotion_experiment_is_accepted_and_an_unregistered_one_refused(self):
        dirs = self.lab(**{'vix-fwd-a': promotion_toml()})
        self.assertEqual(explore.problems(self.registered(dirs, 'vix-fwd-a'), **dirs), [])
        self.refused(started(), dirs, 'vix-fwd-a: runs a member\'s frozen rule and carries the explore alpha cap and '
                                      'lowers the holdout days')
        self.refused(started(), dirs, "no member's promotion table registers it")
        (dirs['experiments_dir'] / 'vix-fwd-b.toml').write_text(promotion_toml(first='2026-11-02', end='2027-05-05'))
        self.refused(self.registered(dirs, 'vix-fwd-a'), dirs, "vix-fwd-b: runs a member's frozen rule")  # a second one

    def test_an_unregistered_one_with_a_result_is_refused(self):
        """QA's M1 probe: the exact table, a start picked afterwards, an INCUBATE result, no registration."""
        dirs = self.lab(**{'vix-fwd': promotion_toml(first='2026-12-01', end=None)})
        (dirs['results_dir'] / 'vix-fwd.json').write_text(result(days=140, t=3.3, end='2027-06-21'))
        self.refused(started(), dirs, "promotion experiment vix-fwd: runs a member's frozen rule")
        self.refused(started(), dirs, 'vix-fwd: has a holdout result without a registration; it cannot count')

    def test_the_member_rule_is_recognised_however_it_is_spelled(self):
        for text in (promotion_toml(universe='["QQQ", "SPY"]', override=''),
                     promotion_toml(signals='["^VIX3M", "^VIX"]', override=''),
                     promotion_toml(fixed={**VIX_CONFIG, 'smooth': 1.0}, override=''),
                     promotion_toml(fixed={**VIX_CONFIG, 'assets': ['QQQ', 'SPY']}, override=''),
                     promotion_toml(universe='["QQQ", "SPY"]', override='[promotion]\nmin_holdout_days = 250\n')):
            self.refused(started(), self.lab(**{'vix-fwd': text}), "vix-fwd: runs a member's frozen rule")

    def test_any_spec_that_lowers_the_days_or_t_bar_is_a_promotion_experiment(self):
        for other in (promotion_toml(universe='["SPY", "IWM"]', override=''),  # not a member's rule
                      promotion_toml(strategy='vix_regime', override='')):  # the member's inputs, another strategy
            self.assertEqual(explore.problems(started(), **self.lab(**{'other': other})), [])
        for table, needle in (('min_holdout_days = 126\n', 'lowers the holdout days or t'),
                              ('min_holdout_t = 0.5\n', 'lowers the holdout days or t'),
                              ('min_holdout_days = "126"\n', 'lowers the holdout days or t'),
                              ('min_holdout_days = 126\nmin_holdout_alpha_t = 1e300\nmin_holdout_t = 1.0\n',
                               'lowers the holdout days or t'),
                              ('min_holdout_alpha_t = inf\n', 'carries the explore alpha cap')):
            dirs = self.lab(**{'other': promotion_toml(universe='["SPY", "IWM"]', override='[promotion]\n' + table)})
            self.refused(started(), dirs, f'promotion experiment other: {needle}')
        for table in ('max_holdout_dd = -0.45\n', 'min_holdout_days = 300\nmin_holdout_t = 2.0\n'):  # not lower
            dirs = self.lab(**{'other': promotion_toml(universe='["SPY", "IWM"]', override='[promotion]\n' + table)})
            self.assertEqual(explore.problems(started(), **dirs), [], table)

    def test_a_promotion_experiment_is_registered_by_one_member(self):
        dirs = self.lab(**{'vix-fwd': promotion_toml()})
        r = self.registered(dirs, 'vix-fwd')
        member(r, 'halloween')['promotion'] = dict(member(r, 'vix-term-regime-ls')['promotion'])
        self.refused(r, dirs, 'promotion experiment vix-fwd: registered by 2 members')

    def test_a_search_over_the_member_is_not_a_promotion_experiment(self):
        dirs = self.lab(**{'vix-grid': promotion_toml(override='[grid]\nthreshold = [0.95, 1.0]\n')})
        self.assertEqual(explore.problems(started(), **dirs), [])  # another rule under the normal gate


class PromotionBar(unittest.TestCase):
    """The cohort bar is a simulated critical value of the registry's own holdout statistic (QA D2 of #507)."""

    def test_the_vectorized_statistic_is_lab_metrics_newey_west_t(self):
        from lab.research.metrics import newey_west_t
        rng = np.random.default_rng(3)
        for n in (19, 20, 126, 273, 500, 1000):  # 0 below 20 returns, then lags 2, 4, 5, 5, 6
            x = rng.normal(0.001, 0.01, (6, n))
            want = [newey_west_t(pd.Series(row)) for row in x]
            np.testing.assert_allclose(explore.hac_t_rows(x), want, rtol=1e-9, atol=1e-12)
        self.assertEqual(explore.hac_t_rows(np.ones((2, 126))).tolist(), [0.0, 0.0])  # zero variance

    def test_the_simulation_is_seeded_and_chunk_free(self):
        a = explore.simulate_zero_edge_t(126, 5_000, 11, chunk=1_000)
        b = explore.simulate_zero_edge_t(126, 5_000, 11, chunk=5_000)
        self.assertTrue(np.array_equal(a, b))
        self.assertFalse(np.array_equal(a, explore.simulate_zero_edge_t(126, 5_000, 12)))
        small = explore.simulated_t_bars([1, 27], draws=20_000, seed=5)
        for row in small.values():
            self.assertTrue(row['lo'] <= row['estimate'] <= row['hi'] <= row['bar'])
            self.assertEqual(round(row['bar'] * 100, 9) % 1, 0)       # rounded up to 0.01
            self.assertLessEqual(row['fwer_at_bar'], 0.05 + 1e-12)   # at or under 5% in its own draws

    def test_the_published_bars_match_an_independent_simulation(self):
        self.assertEqual(len(explore.T_BARS), 50)
        self.assertEqual(list(explore.T_BARS), sorted(explore.T_BARS))
        self.assertEqual(explore.promotion_t_bar(27), 3.15)
        check = explore.simulated_t_bars([1, 5, 27, 50], draws=400_000, seed=20261019)  # another seed, fewer draws
        for n, row in check.items():
            bar = explore.promotion_t_bar(n)
            self.assertLess(abs(bar - row['estimate']), 5 * row['se'] + 0.01, n)
            self.assertGreater(bar, explore.max_quantile(n))  # heavier than the normal tail it replaces
        for bad in (0, 51):
            with self.assertRaises(ValueError):
                explore.promotion_t_bar(bad)
        r = roster()
        r['member'] += [dict(member(r, 'halloween'), id=f'X{i}', experiment=f'extra-{i}') for i in range(24)]
        self.assertTrue(any('no simulated promotion bar for a cohort of 51' in p for p in explore.problems(r, **snapshot())))


class StartDate(unittest.TestCase):
    def with_start(self, start, review=None):
        r = roster()
        r['start'] = start
        r['review'] = review if review is not None else explore.review_date(date.fromisoformat(start)).isoformat()
        return r

    def test_review_is_session_126_on_the_nyse_calendar(self):
        want = np.busday_offset(START, explore.BOX_SESSIONS - 1, roll='forward',
                                holidays=sorted(nyse_calendar.HOLIDAYS))  # an independent count
        self.assertEqual(explore.review_date(date.fromisoformat(START)).isoformat(), str(want))
        self.assertEqual(str(want), '2027-04-20')  # 132 weekdays less 6 NYSE holidays

    def test_a_set_start_and_review_pass_the_trading_check(self):
        self.assertEqual(explore.problems(self.with_start(START), trading=True, **snapshot()), [])

    def test_bad_starts_are_refused_even_outside_trading(self):
        for start, review, needle in (
                ('2026-09-28', '', 'must be after registration'),          # the registration day itself
                ('2026-11-26', '', 'not a covered NYSE session'),          # Thanksgiving
                ('2026-10-17', '', 'not a covered NYSE session'),          # a Saturday
                ('2027-12-01', '', 'ends before session 126'),             # the box runs past the calendar
                ('19 Oct', '', 'not an ISO date')):
            r = roster()
            r['start'], r['review'] = start, review
            found = explore.problems(r, **snapshot())
            self.assertTrue(any(needle in p for p in found), (start, found))
        r = self.with_start(START, review='2027-04-21')
        self.assertTrue(any('review must be 2027-04-20' in p for p in explore.problems(r, **snapshot())))
        r = roster()
        r['review'] = '2027-04-20'  # a review without a start
        self.assertTrue(any('start is unset' in p for p in explore.problems(r, **snapshot())))


class ForwardOnly(unittest.TestCase):
    def forward(self, **change):
        m = {'id': 'F01', 'experiment': 'congress-ptr-copy', 'source': 'forward-only', 'strategy': 'sma_trend',
             'execution': 'next_open', 'signal': explore.COMPLETED_BARS, 'venue': 'alpaca-explore', 'ready': True,
             'not_ready': [], 'universe': ['SPY', 'IEF'], 'frozen': '2026-09-28', 'max_long_gross': 1.0,
             'kill': -0.2, 'comparator': 'spy', 'hypothesis': 'A frozen forward-only rule (test fixture).',
             'config': {'window': 150, 'band': 0.02, 'rebalance': 21},
             'prior': {'sharpe': 0.0, 'vol': 0.15, 'source': 'fixture'},
             'expected': {'model': explore.MODEL, **explore.forward_expectation(0.0, 0.15)},
             'card': copy.deepcopy(member(ROSTER, 'halloween')['card'])}
        m.update(change)
        r = roster()
        r['member'].append(m)
        r['promotion']['cohort_n'] = 28
        r['promotion']['override'] = explore.promotion_override(28)  # the bar is per cohort size: 3.17 for 28
        return resize(r)

    def test_frozen_params_without_a_results_json_are_accepted(self):
        self.assertEqual(explore.problems(self.forward(), **snapshot()), [])

    def test_forward_only_breaches(self):
        for change, needle in (({'experiment': 'overnight-drift'}, 'has a results json holdout'),
                               ({'config': {}}, 'freezes a non-empty config'),
                               ({'strategy': 'astrology'}, 'not registered in the daily engine'),
                               ({'frozen': ''}, 'frozen (the date'),
                               ({'prior': {'sharpe': 0.5, 'vol': 0.15, 'source': 'x'}}, 'zero edge'),
                               ({'universe': ['SPY', 'BTC/USD']}, 'does not route'),
                               ({'hypothesis': ' '}, 'hypothesis missing')):
            r = self.forward(**change)
            if change.get('experiment') == 'overnight-drift':
                r['excluded'] = [e for e in r['excluded'] if e['experiment'] != 'overnight-drift']
            found = explore.problems(r, **snapshot())
            self.assertTrue(any(needle in p for p in found), (change, found))


class LuckBenchmark(unittest.TestCase):
    def test_expected_max_of_standard_normals(self):
        self.assertAlmostEqual(explore.expected_max(1), 0.0, places=9)
        self.assertAlmostEqual(explore.expected_max(2), 1 / math.sqrt(math.pi), places=9)
        self.assertAlmostEqual(explore.expected_max(3), 3 / (2 * math.sqrt(math.pi)), places=9)
        for n, want in ((5, 1.16296), (10, 1.53875), (12, 1.62923), (20, 1.86748)):  # tabulated values
            self.assertAlmostEqual(explore.expected_max(n), want, places=4)
        values = [explore.expected_max(n) for n in range(1, 31)]
        self.assertEqual(values, sorted(values))
        with self.assertRaises(ValueError):
            explore.expected_max(0)

    def test_the_95th_percentile_of_the_max(self):
        normal = NormalDist()
        self.assertAlmostEqual(explore.max_quantile(1), normal.inv_cdf(0.95), places=12)
        for n in (5, 12, 27):
            self.assertAlmostEqual(normal.cdf(explore.max_quantile(n)) ** n, 0.95, places=12)
        q = explore.max_quantile(27)
        self.assertAlmostEqual(1 - normal.cdf(q) ** 27, 0.05, places=12)  # the normal approximation's 5%
        self.assertGreater(q, explore.expected_max(27))

    def test_table_rows_and_sharpe_conversion(self):
        table = explore.luck_table()
        self.assertEqual([row['n'] for row in table], list(range(5, 21)))
        for row in table:
            self.assertEqual(set(row['sharpe']), {63, 126, 252})
            self.assertAlmostEqual(row['sharpe'][252], row['expected_t'])
            self.assertAlmostEqual(row['sharpe'][126], row['expected_t'] * math.sqrt(2))
            self.assertAlmostEqual(row['sharpe'][63], row['expected_t'] * 2)
        self.assertEqual(explore.luck_table(), table)  # deterministic

    def test_protocol_table_matches_the_code(self):
        text = (explore.EXPLORE / 'PROTOCOL.md').read_text(encoding='utf-8')
        rows = re.findall(r'^\| (\d+)(?: \(cohort 1\))? \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \|$',
                          text, re.M)
        want = {row['n']: row for row in explore.luck_table(list(range(5, 21)) + [len(ROSTER['member'])])}
        self.assertEqual(sorted(int(r[0]) for r in rows), sorted(want))
        for n, e, q, s63, s126, s252 in rows:
            row = want[int(n)]
            got = [row['expected_t'], row['q95_t'], row['sharpe'][63], row['sharpe'][126], row['sharpe'][252]]
            self.assertEqual([f'{x:.2f}' for x in got], [e, q, s63, s126, s252], n)


class CardNumbers(unittest.TestCase):
    def test_volatility_drag_in_p_loss_and_the_band(self):
        e = explore.forward_expectation(0.0, 0.2)
        self.assertEqual(e['p_loss'], round(NormalDist().cdf(0.1 * math.sqrt(0.5)), 4))  # zero edge loses > half
        self.assertGreater(e['p_loss'], 0.5)
        self.assertEqual(explore.forward_expectation(0.1, 0.2)['p_loss'], 0.5)  # S = σ/2: median return zero
        centre, sd = -0.02 * 0.5, 0.2 * math.sqrt(0.5)
        z = NormalDist().inv_cdf(0.95)
        self.assertEqual((e['median'], e['band_lo'], e['band_hi'], e['mean']),
                         (round(math.expm1(centre), 4), round(math.expm1(centre - z * sd), 4),
                          round(math.expm1(centre + z * sd), 4), 0.0))

    def test_p_kill_is_from_the_peak_and_matches_a_seeded_simulation(self):
        rng = np.random.default_rng(20260928)
        for sharpe, vol, steps in ((1.1596, 0.4876, 183), (0.1785, 0.4063, 126), (-0.5887, 0.1305, 126)):
            dt = 0.5 / steps
            x = np.cumsum(rng.normal((sharpe * vol - vol * vol / 2) * dt, vol * math.sqrt(dt), (40000, steps)), axis=1)
            peak = np.maximum.accumulate(np.maximum(x, 0.0), axis=1)
            simulated = float(((peak - x) >= -math.log(0.8)).any(axis=1).mean())
            self.assertAlmostEqual(explore.p_kill(sharpe, vol, 0.5, -0.2, steps), simulated, delta=0.01)

    def test_p_kill_converges_and_orders(self):
        with patch.object(explore, 'KILL_GRID', 1600):
            fine = explore.p_kill.__wrapped__(0.5917, 0.6668, 0.5, -0.2, 183)
        self.assertAlmostEqual(explore.p_kill.__wrapped__(0.5917, 0.6668, 0.5, -0.2, 183), fine, places=4)
        self.assertLess(explore.p_kill(0.5, 0.1), explore.p_kill(0.5, 0.6))
        self.assertGreater(explore.p_kill(-1.0, 0.3), explore.p_kill(1.0, 0.3))
        self.assertLess(explore.p_kill(3.0, 0.01), 1e-12)  # a 1% vol member never falls 20%
        for bad in ((0.5, 0.0), (0.5, -0.1)):
            with self.assertRaises(ValueError):
                explore.forward_expectation(*bad)


class Sizing(unittest.TestCase):
    def test_equal_risk_without_a_binding_cap(self):
        vols = {'a': 0.1, 'b': 0.2, 'c': 0.4}
        sizes = explore.equal_risk_sizes(vols, {k: 1.0 for k in vols})
        risks = [sizes[k] * vols[k] for k in vols]
        self.assertLess(max(risks) - min(risks), 1e-4 * 0.4)
        self.assertLessEqual(sum(sizes.values()), 1.0)
        self.assertGreater(sum(sizes.values()), 0.999)

    def test_the_cap_binds_on_a_low_vol_member_and_frees_room(self):
        vols = {'calm': 0.01, 'b': 0.2, 'c': 0.2}
        sizes = explore.equal_risk_sizes(vols, {k: 1.0 for k in vols}, cap=0.5)
        self.assertEqual(sizes, {'calm': 0.5, 'b': 0.25, 'c': 0.25})
        half = explore.equal_risk_sizes({'x': 0.1, 'y': 0.1}, {'x': 0.5, 'y': 1.0})
        self.assertEqual(half, {'x': 0.6666, 'y': 0.6666})  # long gross 0.5 * x + y = 1, floored
        self.assertEqual(explore.equal_risk_sizes({}, {}), {})

    def test_long_bounds_are_read_from_the_config(self):
        self.assertEqual(explore.max_long_gross('sector_rs_ls', {}), 0.5)
        self.assertEqual(explore.max_long_gross('sector_rs_ls', {'long_only': True}), 1.0)  # a long-only half book
        self.assertEqual(explore.max_long_gross('high52_ls', {'long_only': False}), 0.5)
        self.assertEqual(explore.max_long_gross('vol_carry', {'weight': 0.4}), 0.4)
        self.assertEqual(explore.max_long_gross('tsmom', {}), 1.0)

    def test_the_code_derived_long_bounds_hold_on_synthetic_prices(self):
        """Each price-driven member's strategy, run on random prices, never goes longer (or grosser) than the bound
        the sizing rule assumes; the dollar-neutral books do reach their 0.5 long side."""
        from lab.strategies.library import STRATEGIES
        rng = np.random.default_rng(7)
        idx = pd.bdate_range('2020-01-01', periods=700)
        fomc = [str(d.date()) for d in idx[::30]]  # pre_fomc's calendar, stubbed: the real one may download
        with patch('lab.calendars.events.fomc_announcements', return_value=fomc):
            self._check_bounds(STRATEGIES, rng, idx)

    def _check_bounds(self, STRATEGIES, rng, idx):
        for m in ROSTER['member']:
            if m['strategy'] in explore.ALT_DATA_STRATEGIES:
                continue  # needs news or fundamentals panels: long weights sum to <= 1 by construction
            symbols = list(dict.fromkeys(m['universe'] + m['signal_symbols']))
            rets = rng.normal(0.0003, 0.015, (len(idx), len(symbols)))
            close = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=idx, columns=symbols)
            for vix in ('^VIX', '^VIX3M'):
                if vix in close:
                    close[vix] = 20 + 6 * np.sin(np.arange(len(idx)) / (15 if vix == '^VIX' else 25))
            noise = np.abs(rng.normal(0, 0.005, close.shape))
            prices = {'close': close, 'open': close.shift(1).fillna(close), 'volume': close * 0 + 1e6,
                      'high': close * (1 + noise), 'low': close * (1 - noise)}
            config = {k: v for k, v in m['config'].items() if k not in explore.EXIT_KEYS}
            fn = STRATEGIES[m['strategy']]
            w = fn(prices if m['signal_symbols'] else {k: v[m['universe']] for k, v in prices.items()}, **config)
            w = w.reindex(columns=m['universe']).fillna(0)
            self.assertLessEqual(float(w.clip(lower=0).sum(axis=1).max()), m['max_long_gross'] + 1e-9, m['experiment'])
            self.assertLessEqual(float(w.abs().sum(axis=1).max()),
                                 explore.max_gross(m['strategy'], m['config']) + 1e-9, m['experiment'])
            if m['max_long_gross'] == 0.5 and not m['config'].get('target_vol'):  # unscaled books reach the bound
                self.assertAlmostEqual(float(w.clip(lower=0).sum(axis=1).max()), 0.5, places=9, msg=m['experiment'])


if __name__ == '__main__':
    unittest.main()
