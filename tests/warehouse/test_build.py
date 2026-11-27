"""lab/warehouse (ADR 0039): the build copies the desk's SQLite files, the results and the bar cache into one DuckDB file,
every saved view runs on fixtures made by the desk's own schema code, and the CLI reads it back."""
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.accounting import ledger
from lab.core import desk_db
from lab.scanners import engine
from lab.warehouse import build as wh
from lab.warehouse.__main__ import main
from ops.jobs import common

try:
    import duckdb  # requirements-test.txt
    HAS_DUCKDB = True
except ImportError:
    HAS_DUCKDB = False

IDEA = {'schema': 1, 'type': 'shadow_idea', 'id': 'sh-2026-11-10-NVDA-long', 'decided_at': '2026-11-10T21:00:00+00:00',
        'symbol': 'NVDA', 'side': 'long', 'conviction': 0.7, 'verdict': 'ok', 'model': 'gemini:flash',
        'prompt_version': 'v3', 'thesis': 'drift after the beat'}
OPEN_IDEA = dict(IDEA, id='sh-2026-11-11-AMD-long', symbol='AMD', decided_at='2026-11-11T21:00:00+00:00')
SCORE = {'schema': 1, 'type': 'shadow_score', 'idea_id': IDEA['id'], 'scored_at': '2026-11-17T21:10:00+00:00',
         'return_pct': 2.5, 'excess_pct': 1.25, 'exit': {'reason': 'horizon'}}
BRIEF = {'kind': 'brief', 'at': '2026-11-12T12:00:00+00:00', 'regime': 'risk-on', 'receipt': {'lesson': 'do not chase gaps'}}


def _desk(root: Path) -> Path:
    """A restored-backup-shaped directory: lab-live/{desk,ledger,scanners}.sqlite made by the desk's own code."""
    live = root / 'lab-live'
    live.mkdir(parents=True)
    (live / 'shadow_ideas.jsonl').write_text(json.dumps(IDEA) + '\n' + json.dumps(OPEN_IDEA) + '\n')
    (live / 'shadow_idea_scores.jsonl').write_text(json.dumps(SCORE) + '\n')
    (live / 'analyst').mkdir()
    (live / 'analyst' / 'history.jsonl').write_text(json.dumps(BRIEF) + '\n')
    (live / 'reconciliation').mkdir()
    day = live / 'reconciliation' / '2026-11-12.json'
    day.write_text(json.dumps({'day': '2026-11-12', 'recorded_at': '2026-11-13T01:05:00Z', 'status': 'partial', 'clean': False}))
    desk_db.import_logs(live, live / 'desk.sqlite')
    # the day is judged again once its late evidence arrives: a second record of the same day (#2816)
    day.write_text(json.dumps({'day': '2026-11-12', 'recorded_at': '2026-11-14T01:05:00Z', 'status': 'complete', 'clean': True}))
    (live / 'reconciliation' / '2026-11-13.json').write_text(json.dumps(
        {'day': '2026-11-13', 'recorded_at': '2026-11-14T01:06:00Z', 'status': 'complete', 'clean': False}))
    desk_db.import_logs(live, live / 'desk.sqlite')
    con = common.connect(live / 'desk.sqlite')
    con.execute("INSERT INTO llm_prompts VALUES ('h1', 'desk_ideas', '2026-11-10', '2026-11-10', 11, 'sys', 'the prompt')")
    con.execute("INSERT INTO job_runs (job, started_at, day, status, triggers, model, tokens_in, tokens_out, cost_usd, "
                "output, prompt_hash) VALUES ('desk_ideas', '2026-11-10T21:00:00', '2026-11-10', 'llm', '[]', "
                "'gemini:flash', 1000, 200, 0.0123, '{}', 'h1'), ('desk_ideas', '2026-11-10T22:00:00', '2026-11-10', "
                "'skipped', '[]', NULL, 0, 0, 0, NULL, NULL)")
    con.commit()
    con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    con.execute('PRAGMA journal_mode=DELETE')
    con.close()
    with patch.object(ledger, 'DB', live / 'ledger.sqlite'):
        lc = ledger._db()
        lc.execute("INSERT INTO fills (id, venue, symbol, side, qty, price, fee, at, order_id, tag) VALUES "
                   "('f1', 'alpaca', 'SPY', 'buy', 10, 500.0, 0, '2026-11-10T14:31:00+00:00', 'o1', '')")
        lc.execute("INSERT INTO fill_alloc VALUES ('f1', 'etf-sma-trend', 0.6, 6, 'ok'), ('f1', 'ai-ideas', 0.4, 4, 'ok')")
        lc.commit()
        lc.close()
    with patch.object(engine, 'DB', live / 'scanners.sqlite'):
        sc = engine._db()
        sc.execute("INSERT INTO signals (id, scanner, created_at, market, side, price, edge, resolved_at, outcome, pnl) "
                   "VALUES ('s1', 'crypto_fair', '2026-11-01', 'K1', 'yes', 0.4, 0.05, '2026-11-02', 1, 0.6), "
                   "('s2', 'crypto_fair', '2026-11-03', 'K2', 'yes', 0.5, 0.03, NULL, NULL, NULL)")
        sc.commit()
        sc.execute('PRAGMA journal_mode=DELETE')
        sc.close()
    for side in live.glob('*-wal'):
        side.unlink()
    return root


def _results(root: Path) -> Path:
    res = root / 'results'
    res.mkdir()
    trials = [{'experiment': 'etf-sma-trend', 'at': '2026-09-25T06:59:08+00:00', 'sharpe': 0.7, 'max_dd': -0.16,
               'config': {'n': 200}},
              {'experiment': 'etf-sma-trend', 'at': '2026-09-26T06:59:08+00:00', 'sharpe': 0.5, 'max_dd': -0.2,
               'config': {'n': 100}}]
    (res / 'trials.jsonl').write_text(''.join(json.dumps(t) + '\n' for t in trials) + 'not json\n')
    (res / 'leaderboard.json').write_text(json.dumps({'experiments': [
        {'experiment': 'etf-sma-trend', 'verdict': 'PASS', 'holdout_t': 2.1, 'reasons': ['ok']},
        {'experiment': 'ibs', 'verdict': 'FAIL', 'holdout_t': None, 'reasons': []}]}))
    (res / 'study.json').write_text(json.dumps({'verdict': 'no edge'}))
    return res


def _cache(root: Path) -> Path:
    cache = root / 'cache'
    cache.mkdir()
    idx = pd.DatetimeIndex(pd.to_datetime(['2026-11-10', '2026-11-11', '2026-11-12']), name='date')
    pd.DataFrame({'open': [1.0, 2, 3], 'high': [1.0, 2, 3], 'low': [1.0, 2, 3], 'close': [100.0, 110.0, 99.0],
                  'volume': [1.0, 1, 1]}, index=idx).to_parquet(cache / 'SPY.parquet')
    return cache


@unittest.skipUnless(HAS_DUCKDB, 'duckdb is a test and PC dependency (requirements-test.txt)')
class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.desk, self.res, self.cache = _desk(self.root / 'desk'), _results(self.root), _cache(self.root)
        self.out = self.root / 'wh.duckdb'

    def tearDown(self):
        self.tmp.cleanup()

    def _build(self, **kw):
        args = dict(desk=self.desk, cache=self.cache, results=self.res, backup_key='volume/2026-11-14.tar.gz')
        args.update(kw)
        return wh.build(self.out, **args)

    def q(self, sql):
        con = duckdb.connect(str(self.out), read_only=True)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()

    def test_every_source_lands_with_its_rows(self):
        report = self._build()
        self.assertEqual(report['tables']['desk.job_runs'], 2)
        self.assertEqual(report['tables']['desk.records'], 7)
        self.assertEqual(report['tables']['ledger.fills'], 1)
        self.assertEqual(report['tables']['scanners.signals'], 2)
        self.assertEqual(report['tables']['research.trials'], 2)  # the line that is not JSON is left out
        self.assertEqual(report['tables']['research.leaderboard'], 2)
        self.assertEqual(report['tables']['research.results'], 2)
        self.assertEqual(report['skipped'], {})
        self.assertEqual(self.q('SELECT count(*) FROM market.bars'), [(3,)])
        self.assertEqual(self.q("SELECT backup_key FROM meta.sources WHERE name = 'desk'"), [('volume/2026-11-14.tar.gz',)])

    def test_every_saved_view_is_built_and_answers(self):
        report = self._build()
        self.assertEqual(sorted(report['views']), sorted(v['name'] for v in wh.views()))
        self.assertEqual(self.q('SELECT job, runs, llm_runs, tokens_in, cost_usd FROM ai.daily_cost'),
                         [('desk_ideas', 2, 1, 1000, 0.0123)])
        self.assertEqual(self.q('SELECT model, prompt, prompt_chars FROM ai.calls WHERE status = \'llm\''),
                         [('gemini:flash', 'the prompt', 11)])
        self.assertEqual(self.q('SELECT symbol, status, return_pct, excess_pct, exit_reason FROM ai.shadow_ideas '
                                'ORDER BY symbol'),
                         [('AMD', 'open', None, None, None), ('NVDA', 'scored', 2.5, 1.25, 'horizon')])
        self.assertEqual(self.q('SELECT kind, symbol, regime, text, return_pct FROM ai.recall_cases ORDER BY kind'),
                         [('idea', 'NVDA', None, 'drift after the beat', 2.5),  # the open AMD idea is no case
                          ('lesson', None, 'risk-on', 'do not chase gaps', None)])
        self.assertEqual(self.q('SELECT strategy, qty, notional_usd FROM trading.fills_by_strategy ORDER BY strategy'),
                         [('ai-ideas', 4.0, 2000.0), ('etf-sma-trend', 6.0, 3000.0)])
        self.assertEqual(self.q('SELECT scanner, signals, settled, wins, pnl FROM trading.scanner_record'),
                         [('crypto_fair', 2, 1, 1, 0.6)])
        self.assertEqual(self.q('SELECT experiment, trials, best_sharpe, worst_max_dd FROM research.trial_summary'),
                         [('etf-sma-trend', 2, 0.7, -0.2)])
        self.assertEqual(self.q('SELECT stream, rows FROM ops.record_streams ORDER BY stream'),
                         [('analyst/history', 1), ('reconciliation', 3), ('shadow_idea_scores', 1), ('shadow_ideas', 2)])
        # each day once, its newest verdict: the re-judged day is clean, not counted as a break and a clean day
        self.assertEqual(self.q('SELECT CAST(day AS VARCHAR), status, clean, versions FROM trading.reconciliation_days ORDER BY day'),
                         [('2026-11-12', 'complete', True, 2), ('2026-11-13', 'complete', False, 1)])
        rets = self.q("SELECT round(ret, 4) FROM market.daily_returns WHERE symbol = 'SPY' ORDER BY date")
        self.assertEqual(rets, [(None,), (0.1,), (-0.1,)])

    def test_empty_desk_tables_keep_their_types(self):
        """A copied table with no rows still has numeric columns, so a view's sum() works on the PC's empty files."""
        con = sqlite3.connect(self.desk / 'lab-live' / 'desk.sqlite')
        con.execute('DROP TRIGGER IF EXISTS job_runs_no_delete')
        con.execute('DELETE FROM job_runs')
        con.commit()
        con.close()
        self._build()
        self.assertEqual(self.q('SELECT count(*) FROM ai.daily_cost'), [(0,)])
        types = dict(self.q("SELECT column_name, data_type FROM information_schema.columns "
                            "WHERE table_schema = 'desk' AND table_name = 'job_runs'"))
        self.assertEqual((types['tokens_in'], types['cost_usd'], types['job']), ('BIGINT', 'DOUBLE', 'VARCHAR'))

    def test_without_a_desk_backup_the_desk_views_are_skipped_not_failed(self):
        report = self._build(desk=None)
        self.assertIn('ledger.fills', report['skipped']['trading.fills_by_strategy'])
        self.assertIn('research.trial_summary', report['views'])
        self.assertIn('market.daily_returns', report['views'])

    def test_a_view_that_no_longer_matches_its_tables_fails_the_build(self):
        views = self.root / 'views'
        views.mkdir()
        (views / 'ai.broken.sql').write_text('-- needs: desk.job_runs\nCREATE VIEW ai.broken AS SELECT no_such FROM desk.job_runs;\n')
        with self.assertRaises(duckdb.BinderException):
            self._build(views_dir=views)

    def test_a_failed_build_leaves_the_previous_warehouse(self):
        self._build()
        before = hashlib.sha256(self.out.read_bytes()).hexdigest()
        with patch.object(wh, '_apply_views', side_effect=RuntimeError('boom')), self.assertRaises(RuntimeError):
            self._build()
        self.assertEqual(hashlib.sha256(self.out.read_bytes()).hexdigest(), before)
        self.assertEqual([p.name for p in self.root.glob('wh.duckdb*')], ['wh.duckdb'])

    def test_the_sources_are_not_changed(self):
        files = sorted((self.desk / 'lab-live').glob('*.sqlite'))
        before = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
        self._build()
        self.assertEqual({f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}, before)
        self.assertEqual(sorted(p.name for p in (self.desk / 'lab-live').iterdir() if p.is_file() and p.suffix != '.jsonl'),
                         sorted(before))

    def test_schema_names_avoid_reserved_and_repeated_names(self):
        taken = set()
        self.assertEqual(wh._schema_name(Path('a/market.sqlite'), taken), 'src_market')
        self.assertEqual(wh._schema_name(Path('a/desk.sqlite'), taken), 'desk')
        self.assertEqual(wh._schema_name(Path('b/desk.sqlite'), taken), 'desk_2')
        self.assertEqual(wh._schema_name(Path('b/2-x.db'), taken), 'src_2_x')

    def test_cli_builds_and_queries(self):
        out = io.StringIO()
        real = wh.build
        with patch.object(wh, 'build', lambda out_, **kw: real(out_, cache=self.cache, results=self.res, **kw)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(main(['build', '--desk', str(self.desk), '--out', str(self.out)]), 0)
        self.assertIn('desk.job_runs', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(['q', 'SELECT job, runs FROM ai.daily_cost', '--db', str(self.out), '--csv']), 0)
        self.assertEqual(out.getvalue().splitlines(), ['job,runs', 'desk_ideas,2'])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(['q', 'SELECT nope', '--db', str(self.out)]), 1)
        self.assertIn('error:', err.getvalue())


class Pull(unittest.TestCase):
    def test_restores_the_newest_daily_once_and_reuses_a_finished_restore(self):
        tgt = object()
        days = [{'key': 'volume/2026-11-13.tar.gz'}, {'key': 'volume/2026-11-14.tar.gz'}]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)

            def fake_restore(to, key=None, tgt=None, force=False, recorders=True):
                fence = Path(to) / 'lab-live' / 'restore-fence.json'
                fence.parent.mkdir(parents=True, exist_ok=True)
                fence.write_text(json.dumps({'status': 'restored', 'key': key}))
                return {}

            with patch('lab.core.backup.dailies', return_value=days), \
                    patch('lab.core.backup.restore', side_effect=fake_restore) as restore:
                to, key = wh.pull(root, tgt=tgt)
                self.assertEqual((to, key), (root / '2026-11-14', 'volume/2026-11-14.tar.gz'))
                wh.pull(root, tgt=tgt)
                self.assertEqual(restore.call_count, 1)
                (to / 'lab-live' / 'restore-fence.json').write_text(json.dumps({'status': 'restoring', 'key': key}))
                wh.pull(root, tgt=tgt)
                self.assertEqual(restore.call_count, 2)
                self.assertTrue(restore.call_args.kwargs['force'])
                self.assertIs(restore.call_args.kwargs['recorders'], False)  # never the recorders' history (#3501)

    def test_no_target_says_what_to_export(self):
        with patch('lab.core.backup.target', return_value=None), self.assertRaisesRegex(Exception, 'BACKUP_GCS_BUCKET'):
            wh.pull(Path('/nonexistent'))


MOUNTS = """/dev/sdd / ext4 rw,relatime 0 0
C:\\134 /mnt/c 9p rw,noatime,aname=drvfs 0 0
/dev/sdd /mnt/c/Users/user/ram ext4 rw 0 0
"""


class RestoreRoot(unittest.TestCase):
    """#2891: on a Windows drive under WSL a rename changes the inode, so the restore refuses every file it writes."""

    def test_a_windows_drive_is_never_the_restore_target(self):
        with patch.dict('os.environ', {}, clear=False) as env:
            env.pop('WAREHOUSE_RESTORE_ROOT', None)
            self.assertEqual(wh.restore_root(Path('/mnt/c/Users/user/desk/data/prod'), MOUNTS),
                             Path.home() / 'desk-restore')
            self.assertEqual(wh.restore_root(Path('/home/owner/desk/data/prod'), MOUNTS), Path('/home/owner/desk/data/prod'))
            self.assertEqual(wh.restore_root(Path('/mnt/c/Users/user/ram/prod'), MOUNTS), Path('/mnt/c/Users/user/ram/prod'))

    def test_the_environment_names_it_outright(self):
        with patch.dict('os.environ', {'WAREHOUSE_RESTORE_ROOT': '/srv/restore'}):
            self.assertEqual(wh.restore_root(Path('/mnt/c/x'), MOUNTS), Path('/srv/restore'))

    def test_the_mount_is_the_longest_that_holds_the_path(self):
        self.assertEqual(wh.fs_type(Path('/mnt/c/a'), MOUNTS), '9p')
        self.assertEqual(wh.fs_type(Path('/mnt/cx/a'), MOUNTS), 'ext4')
        self.assertEqual(wh.fs_type(Path('/mnt/c/Users/user/ram/a'), MOUNTS), 'ext4')

    def test_pull_without_a_root_restores_where_restore_root_says(self):
        days = [{'key': 'volume/2026-11-14.tar.gz'}]
        with tempfile.TemporaryDirectory() as d, \
                patch.object(wh, 'restore_root', return_value=Path(d)), \
                patch('lab.core.backup.dailies', return_value=days), \
                patch('lab.core.backup.restore', return_value={}) as restore:
            to, _ = wh.pull(tgt=object())
        self.assertEqual(to, Path(d) / '2026-11-14')
        self.assertEqual(restore.call_args.args[0], Path(d) / '2026-11-14')


if __name__ == '__main__':
    unittest.main()
