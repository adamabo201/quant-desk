"""ops/github/prune_branches.py on a throwaway git origin and a fake ``gh``: each class, the dry run deletes nothing, and
``--execute`` deletes only finished branches (stale ones only with ``--include-stale``) or, with ``--worktrees``,
finished worktrees of the temp clone. Nothing reaches GitHub or the real repo."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
import prune_branches as P  # noqa: E402
from ops.tests import gitquiet  # noqa: E402

OLD = '2026-08-01T12:00:00+00:00'


def run(cwd, *args, env=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, env={**os.environ, **(env or {})})


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='prune-'))
        self.origin, self.work = self.tmp / 'origin.git', self.tmp / 'work'
        cfg = self.tmp / 'gitconfig'  # no background gc or maintenance in the temp repos (#559)
        cfg.write_text('[user]\n\temail = t@t\n\tname = t\n[init]\n\tdefaultBranch = main\n' + gitquiet.GITCONFIG)
        self.cfg_env = mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': str(cfg), 'GIT_CONFIG_NOSYSTEM': '1'})
        self.cfg_env.start()
        run(self.tmp, 'git', 'init', '-q', '--bare', '-b', 'main', str(self.origin))
        run(self.tmp, 'git', 'clone', '-q', str(self.origin), str(self.work))
        w = self.work

        def commit(msg, date=None):
            (w / 'f').write_text(msg)
            run(w, 'git', 'add', 'f')
            env = {'GIT_COMMITTER_DATE': date, 'GIT_AUTHOR_DATE': date} if date else None
            run(w, 'git', 'commit', '-q', '-m', msg, env=env)

        commit('base')
        run(w, 'git', 'push', '-q', 'origin', 'main')
        run(w, 'git', 'checkout', '-q', '-b', 'develop')
        run(w, 'git', 'push', '-q', 'origin', 'develop')
        for name in ('done-merged', 'agy/theirs', 'data'):
            run(w, 'git', 'push', '-q', 'origin', f'develop:refs/heads/{name}')
        run(w, 'git', 'checkout', '-q', '-b', 'squashed', 'develop')
        commit('squashed work')
        self.squashed_sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=w, capture_output=True, text=True).stdout.strip()
        run(w, 'git', 'push', '-q', 'origin', 'squashed')
        run(w, 'git', 'checkout', '-q', '-b', 'in-review', 'develop')
        commit('open work')
        run(w, 'git', 'push', '-q', 'origin', 'in-review')
        run(w, 'git', 'checkout', '-q', '-b', 'old-idea', 'develop')
        commit('abandoned', OLD)
        run(w, 'git', 'push', '-q', 'origin', 'old-idea')
        run(w, 'git', 'checkout', '-q', '-b', 'fresh', 'develop')
        commit('new work')
        run(w, 'git', 'push', '-q', 'origin', 'fresh')
        run(w, 'git', 'checkout', '-q', 'develop')
        run(w, 'git', 'fetch', '-q', 'origin')
        pulls = {'open': [{'head': {'ref': 'in-review', 'sha': 'x', 'repo': {'full_name': 'o/r'}}}],
                 'closed': [{'head': {'ref': 'squashed', 'sha': self.squashed_sha, 'repo': {'full_name': 'o/r'}},
                             'merged_at': '2026-10-20T00:00:00Z'},
                            {'head': {'ref': 'old-idea', 'sha': 'y', 'repo': {'full_name': 'o/r'}}, 'merged_at': None,
                             'number': 7}]}
        fake = self.tmp / 'gh.py'
        fake.write_text('#!/usr/bin/env python3\nimport json, sys\nP = json.loads(' + repr(json.dumps(pulls)) + ')\n'
                        "path = sys.argv[2]\nstate = 'open' if 'state=open' in path else 'closed'\n"
                        "print(json.dumps(P[state] if 'page=1' in path else []))\n")
        fake.chmod(0o755)
        self.env = mock.patch.dict(os.environ, {'PRUNE_GH': str(fake)})
        self.env.start()
        self.cwd = os.getcwd()
        os.chdir(w)

    def tearDown(self):
        os.chdir(self.cwd)
        self.env.stop()
        self.cfg_env.stop()
        subprocess.run(['rm', '-rf', str(self.tmp)])


class Prune(Repo):
    def classes(self):
        p = P.plan('o/r', stale_days=30)
        return {r['branch']: r['class'] for r in p['branches']}

    def test_classes(self):
        self.assertEqual(self.classes(), {'agy/theirs': 'protected', 'data': 'protected', 'develop': 'protected',
                                          'main': 'protected', 'done-merged': 'merged', 'squashed': 'pr_done',
                                          'in-review': 'open_pr', 'old-idea': 'stale', 'fresh': 'active'})

    def test_extra_protect(self):
        p = P.plan('o/r', protect=('fresh', 'old-*'))
        self.assertEqual({r['branch'] for r in p['branches'] if r['class'] == 'protected'} & {'fresh', 'old-idea'},
                         {'fresh', 'old-idea'})

    def remote(self):
        out = subprocess.run(['git', 'ls-remote', '--heads', 'origin'], capture_output=True, text=True).stdout
        return {line.split('refs/heads/')[1] for line in out.splitlines()}

    def test_dry_run_deletes_nothing(self):
        before = self.remote()
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(P.main(['--repo', 'o/r']), 0)
        self.assertEqual(self.remote(), before)
        self.assertIn('dry run', out.getvalue())

    def test_execute_deletes_finished_branches_only(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(P.main(['--repo', 'o/r', '--execute']), 0)
        self.assertEqual(self.remote(), {'main', 'develop', 'data', 'agy/theirs', 'in-review', 'old-idea', 'fresh'})
        with redirect_stdout(io.StringIO()):
            P.main(['--repo', 'o/r', '--execute', '--include-stale'])
        self.assertNotIn('old-idea', self.remote())
        self.assertIn('fresh', self.remote())

    def test_json_plan(self):
        with redirect_stdout(io.StringIO()) as out:
            P.main(['--repo', 'o/r', '--json'])
        d = json.loads(out.getvalue())
        self.assertEqual(sorted(d['delete']), ['done-merged', 'squashed'])
        self.assertFalse(d['execute'])

    def test_partial_pr_list_refuses(self):
        with mock.patch.object(P, 'sh', return_value=json.dumps([{}] * 100)):
            with self.assertRaises(RuntimeError):
                P.gh_pages('repos/o/r/pulls?state=open', max_pages=2)



@unittest.skipIf(os.name == 'nt', 'maps Windows paths the way WSL sees them')
class Worktrees(Repo):
    """One worktree per class, one of them recorded with a Windows path the way Windows git writes it."""

    def setUp(self):
        super().setUp()
        w, t = self.work, self.tmp
        for name, ref in (('wt-merged', 'done-merged'), ('wt-closed', 'old-idea'), ('wt-open', 'in-review'),
                          ('wt-dirty', 'fresh')):
            run(w, 'git', 'worktree', 'add', '-q', str(t / name), ref)
        (t / 'wt-dirty' / 'scratch.txt').write_text('x')
        run(w, 'git', 'worktree', 'add', '-q', '-b', 'local-only', str(t / 'wt-unpushed'), 'develop')
        (t / 'wt-unpushed' / 'f').write_text('local')
        run(t / 'wt-unpushed', 'git', 'commit', '-q', '-am', 'local only')
        run(w, 'git', 'worktree', 'add', '-q', '--detach', str(t / 'wt-gone'), 'develop')
        subprocess.run(['rm', '-rf', str(t / 'wt-gone')])
        run(w, 'git', 'worktree', 'add', '-q', '--detach', str(t / 'wt-win'), 'develop')
        (w / '.git' / 'worktrees' / 'wt-win' / 'gitdir').write_text('C:/wt-win/.git\n')
        (t / 'mnt' / 'c').mkdir(parents=True)
        (t / 'mnt' / 'c' / 'wt-win').symlink_to(t / 'wt-win')
        (w / '.claude' / 'worktrees' / 'stray').mkdir(parents=True)
        self.root = mock.patch.object(P, 'WSL_ROOT', str(t / 'mnt'))
        self.root.start()

    def tearDown(self):
        self.root.stop()
        super().tearDown()

    def classes(self, **kw):
        return {Path(r['path']).name if r['class'] != 'main' else 'main': r['class'] for r in P.worktree_plan('o/r', **kw)}

    def listed(self):
        return subprocess.run(['git', 'worktree', 'list', '--porcelain'], capture_output=True, text=True).stdout

    def test_local_path(self):
        self.assertEqual(P.local_path('C:/Users/u/x'), f'{self.tmp}/mnt/c/Users/u/x')
        self.assertEqual(P.local_path('D:\\a\\b'), f'{self.tmp}/mnt/d/a/b')
        self.assertEqual(P.local_path('/mnt/c/Users'), '/mnt/c/Users')

    def test_classes(self):
        self.assertEqual(self.classes(now=time.time() + 30 * 86400), {
            'main': 'main', 'wt-merged': 'merged', 'wt-closed': 'pr_closed', 'wt-open': 'open_pr',
            'wt-dirty': 'dirty', 'wt-unpushed': 'unpushed', 'wt-gone': 'missing', 'wt-win': 'merged',
            'stray': 'orphan'})

    def test_recent_worktree_is_kept(self):
        self.assertEqual(self.classes()['wt-merged'], 'recent')

    def test_dry_run_removes_nothing(self):
        before = self.listed()
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(P.main(['--repo', 'o/r', '--worktrees', '--recent-hours', '0']), 0)
        self.assertEqual(self.listed(), before)
        self.assertTrue((self.tmp / 'wt-merged').is_dir())
        self.assertIn('4 to remove', out.getvalue())
        self.assertIn('dry run', out.getvalue())

    def test_execute_removes_finished_worktrees_only(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(P.main(['--repo', 'o/r', '--worktrees', '--recent-hours', '0', '--execute']), 0)
        left = self.listed()
        for gone in ('wt-merged', 'wt-closed', 'wt-gone'):
            self.assertNotIn(f'/{gone}\n', left)
        for kept in ('wt-open', 'wt-dirty', 'wt-unpushed'):
            self.assertTrue((self.tmp / kept).is_dir(), kept)
        self.assertIn('C:/wt-win', left)
        self.assertTrue((self.tmp / 'wt-win').is_dir())
        self.assertIn('skipped C:/wt-win', out.getvalue())
        self.assertTrue((self.work / '.claude' / 'worktrees' / 'stray').is_dir())


class WindowsHost(unittest.TestCase):
    """Under Windows git, a worktree WSL git registered (``/mnt/c/...``) is seen at ``C:/...``: never ``missing`` while
    its directory exists, and ``--execute`` leaves its removal to WSL (2026-11-14: five live ones read ``missing``)."""

    def setUp(self):
        self.win = mock.patch.object(P, 'WINDOWS', True)
        self.win.start()

    def tearDown(self):
        self.win.stop()

    def test_local_path(self):
        self.assertEqual(P.local_path('/mnt/c/Users/u/wt'), 'C:/Users/u/wt')
        self.assertEqual(P.local_path('C:/Users/u/wt'), 'C:/Users/u/wt')
        self.assertEqual(P.local_path('/mnt/cache/x'), '/mnt/cache/x')

    def test_wsl_registered_worktree_is_not_missing(self):
        w = {'path': '/mnt/c/Users/u/wt', 'head': 'abc', 'branch': 'b', 'locked': False}
        with mock.patch.object(P.os.path, 'isdir', side_effect=lambda p: p == 'C:/Users/u/wt'):
            cls, _ = P.classify_worktree(w, None, set(), {}, (), time.time(), 0)
        self.assertEqual(cls, 'unreadable')

    def test_execute_skips_a_wsl_path(self):
        row = {'path': '/mnt/c/Users/u/wt', 'head': 'abc', 'class': 'merged', 'admin': None}
        with mock.patch.object(P.subprocess, 'run') as run_, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(P.remove_worktrees([row]), 0)
        run_.assert_not_called()
        self.assertIn('run from WSL', out.getvalue())


if __name__ == '__main__':
    unittest.main()
