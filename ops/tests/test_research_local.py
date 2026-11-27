"""ops/pc/research_local.sh refuses every form of a one-time look without its research-review link (ADR 0034).

A holdout is looked at once (AGENTS.md). The script used to guard only `holdout`; a study's own `--holdout`, any
prefix argparse accepts (`--hold`), and the forward-look studies' `--look` went through. The refusal happens before
any git or WSL step, so these tests run the script with HOLDOUT_REVIEW unset and need only bash. Inside WSL the script
runs natively (RunsNativelyInWsl): a throwaway worktree, a commit and a push from WSL, against a local bare origin.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lab.research import spent_windows  # noqa: E402
from ops.tests import gitquiet  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / 'pc' / 'research_local.sh'


@unittest.skipUnless(shutil.which('bash'), 'needs bash')
class OneTimeLooksNeedTheirReview(unittest.TestCase):
    def run_script(self, *args):
        env = {k: v for k, v in os.environ.items() if k != 'HOLDOUT_REVIEW'}
        return subprocess.run(['bash', str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)

    def test_every_form_of_a_look_is_refused_without_the_review(self):
        for args in (('holdout', 'x'), ('study', 'x', '--holdout'), ('study', 'x', '--holdo'), ('study', 'x', '--hol'),
                     ('study', 'x', '--ho'), ('study', 'x', '--h'), ('study', 'x', '--l'), ('study', 'x', '--look'), ('study', 'x', '--loo'), ('study', 'x', '--lo'),
                     ('ideas', '--holdout')):
            with self.subTest(args=args):
                out = self.run_script(*args)
                self.assertEqual(out.returncode, 3, out.stderr)
                self.assertIn('set HOLDOUT_REVIEW', out.stderr)

    def test_a_bad_command_prints_the_usage(self):
        out = self.run_script('bogus')
        self.assertEqual(out.returncode, 2)
        self.assertIn('usage:', out.stderr)


def git_env(tmp):
    """A throwaway global git config: an identity, and no auto gc or maintenance (ops/tests/gitquiet.py)."""
    cfg = tmp / 'gitconfig'
    cfg.write_text('[user]\n\tname = t\n\temail = t@t\n' + gitquiet.GITCONFIG, newline='\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return {**env, 'GIT_CONFIG_GLOBAL': str(cfg), 'GIT_CONFIG_NOSYSTEM': '1'}


def git(env, cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def init(env, path, *flags):
    git(env, path.parent, 'init', '-q', '-b', 'develop', *flags, str(path))


@unittest.skipIf(sys.platform == 'win32' or not shutil.which('git'), 'the native branch runs in WSL or Linux')
class RunsNativelyInWsl(unittest.TestCase):
    """Inside WSL the script runs in a throwaway worktree, commits there and pushes from there: no bundle."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = git_env(self.tmp)
        self.origin, self.repo = self.tmp / 'origin.git', self.tmp / 'desk'
        init(self.env, self.origin, '--bare')
        init(self.env, self.repo)
        (self.repo / 'ops' / 'pc').mkdir(parents=True)
        shutil.copy(SCRIPT, self.repo / 'ops' / 'pc' / 'research_local.sh')
        shutil.copy(SCRIPT.parent / 'trials_guard.py', self.repo / 'ops' / 'pc' / 'trials_guard.py')
        for req in ('requirements-research.lock',):
            (self.repo / req).write_text('', newline='\n')
        (self.repo / '.gitignore').write_text('.venv/\n', newline='\n')
        for folder in ('changelog.d', 'lab/experiments'):
            (self.repo / folder).mkdir(parents=True)
            (self.repo / folder / 'README.md').write_text('x\n', newline='\n')
        git(self.env, self.repo, 'add', '.')
        git(self.env, self.repo, 'commit', '-q', '-m', 'base')
        git(self.env, self.repo, 'remote', 'add', 'origin', str(self.origin))
        git(self.env, self.repo, 'push', '-q', 'origin', 'develop')
        self.bin = self.repo / '.venv' / 'bin'
        self.bin.mkdir(parents=True)
        self.tool('pip', 'exit 0')
        self.tool('python', 'mkdir -p lab/results && echo "$* cache=$LAB_CACHE" >> lab/results/trials.jsonl')
        self.path = self.tmp / 'path'
        self.path.mkdir()
        (self.path / 'gh').write_text(f'#!/bin/sh\necho "$*" > {self.tmp}/gh.args\n', newline='\n')
        (self.path / 'gh').chmod(0o755)

    def tool(self, name, body):
        (self.bin / name).write_text(f'#!/bin/sh\n{body}\n', newline='\n')
        (self.bin / name).chmod(0o755)

    def run_script(self, *args, cwd=None, **env):
        full = {k: v for k, v in self.env.items() if k not in ('HOLDOUT_REVIEW', 'NO_PR', 'LAB_CACHE')}
        full.update({'PATH': f'{self.path}:{os.environ["PATH"]}', 'DESK_VENV': str(self.repo / '.venv'), **env})
        return subprocess.run(['bash', 'ops/pc/research_local.sh', *args], cwd=cwd or self.repo, capture_output=True,
                              text=True, env=full, timeout=120)

    def branches(self, where):
        return git(self.env, where, 'for-each-ref', '--format=%(refname:short)', 'refs/heads/research/')

    def test_commits_on_a_new_branch_in_a_worktree_and_pushes_nothing_with_no_pr(self):
        out = self.run_script('develop', 'exp1', NO_PR='1')
        self.assertEqual(out.returncode, 0, out.stderr)
        branch = self.branches(self.repo)
        self.assertRegex(branch, r'^research/local-develop-exp1-\d{8}T\d{4}Z$')
        trials = git(self.env, self.repo, 'show', f'{branch}:lab/results/trials.jsonl')
        self.assertIn('-m lab develop exp1', trials)
        self.assertIn(f'cache={self.repo}/data/cache', trials, 'the worktree uses the main checkout data cache')
        # 2026-11-22: no fragment; the PR title is the CHANGELOG.md entry (ops/changelog.py --prs).
        self.assertNotIn('changelog.d/', git(self.env, self.repo, 'show', '--stat', '--format=', branch))
        self.assertEqual(git(self.env, self.repo, 'rev-parse', '--abbrev-ref', 'HEAD'), 'develop', 'the checkout is untouched')
        self.assertEqual(len(git(self.env, self.repo, 'worktree', 'list').splitlines()), 1, 'the worktree is removed')
        self.assertEqual(self.branches(self.origin), '')
        self.assertFalse((self.tmp / 'gh.args').exists())

    def test_a_branch_that_lacks_develops_commits_is_refused_before_anything_runs(self):
        # 2026-11-23: run from a checkout left on main, the results branched from an old release; trials.jsonl
        # conflicted with develop and the trials were pinned to stale code.
        git(self.env, self.repo, 'checkout', '-q', '-b', 'main')
        git(self.env, self.repo, 'checkout', '-q', 'develop')
        (self.repo / 'newer').write_text('x\n', newline='\n')
        git(self.env, self.repo, 'add', 'newer')
        git(self.env, self.repo, 'commit', '-q', '-m', 'develop moves on')
        git(self.env, self.repo, 'push', '-q', 'origin', 'develop')
        git(self.env, self.repo, 'checkout', '-q', 'main')
        out = self.run_script('develop', 'exp1', NO_PR='1')
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertIn('main does not contain origin/develop', out.stderr)
        self.assertEqual(self.branches(self.repo), '', 'no research branch, no run')
        git(self.env, self.repo, 'merge', '-q', 'develop')  # brought up to date: it runs, on its own branch
        out = self.run_script('develop', 'exp1', NO_PR='1')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(self.branches(self.repo), r'^research/local-develop-exp1-')

    def test_pushes_from_wsl_and_opens_the_pr(self):
        out = self.run_script('reassess')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(self.branches(self.origin), r'^research/local-reassess-')
        self.assertIn('pr create --base develop', (self.tmp / 'gh.args').read_text())

    def test_git_bash_is_refused_with_this_checkouts_wsl_path(self):
        # 2026-11-24: the hint named the old .../OneDrive/... checkout, gone since the PC rebuild.
        (self.path / 'cygpath').write_text('#!/bin/sh\necho "$2"\n', newline='\n')  # Git Bash: C:/x -> /c/x
        (self.path / 'cygpath').chmod(0o755)
        out = self.run_script('reassess', NO_PR='1')
        self.assertEqual(out.returncode, 2)
        self.assertIn(f"bash -lc 'cd /mnt{self.repo} && ops/pc/research_local.sh ...'", out.stderr)
        self.assertEqual(self.branches(self.repo), '')

    def test_runs_with_the_linux_venv_and_refuses_without_one(self):
        # The owner PC's repo .venv is a Windows venv: the run uses DESK_VENV, never <repo>/.venv by itself.
        out = self.run_script('reassess', NO_PR='1', DESK_VENV=str(self.tmp / 'no-venv'))
        self.assertEqual(out.returncode, 2)
        self.assertIn('no Linux venv', out.stderr)
        self.assertEqual(self.branches(self.repo), '')

    def test_no_result_leaves_no_branch_and_passes_the_exit_code_through(self):
        self.tool('python', 'exit 7')
        out = self.run_script('study', 'x', NO_PR='1')
        self.assertEqual(out.returncode, 7, out.stderr)
        self.assertIn('nothing to commit', out.stderr)
        self.assertEqual(self.branches(self.repo), '')

    def test_a_run_that_rewrites_a_trial_commits_nothing(self):
        # research.yml ran ops/pc/trials_guard.py before committing; retiring it (#1801) moved the guard here.
        (self.repo / 'lab' / 'results').mkdir(parents=True)
        (self.repo / 'lab' / 'results' / 'trials.jsonl').write_text('{"t": 1}\n{"t": 2}\n', newline='\n')
        git(self.env, self.repo, 'add', '.')
        git(self.env, self.repo, 'commit', '-q', '-m', 'trials')
        git(self.env, self.repo, 'push', '-q', 'origin', 'develop')
        self.tool('python', 'echo \'{"t": 2}\' > lab/results/trials.jsonl')
        out = self.run_script('develop', 'exp1')
        self.assertEqual(out.returncode, 4, out.stderr)
        self.assertIn('not append-only', out.stderr)
        self.assertEqual(self.branches(self.repo), '')
        self.assertEqual(self.branches(self.origin), '')
        self.assertFalse((self.tmp / 'gh.args').exists())
        self.assertEqual(len(git(self.env, self.repo, 'worktree', 'list').splitlines()), 1, 'the worktree is removed')

    def kept_worktree(self):
        """The one worktree besides the checkout, removed again at cleanup (it lives under mktemp, outside self.tmp)."""
        paths = [line.split(' ', 1)[1] for line in git(self.env, self.repo, 'worktree', 'list', '--porcelain').splitlines()
                 if line.startswith('worktree ')]
        self.assertEqual(len(paths), 2, 'the results worktree is kept')
        self.addCleanup(shutil.rmtree, Path(paths[1]).parent, True)
        return Path(paths[1])

    def test_a_failed_results_commit_keeps_the_worktree_and_branch_and_fails(self):
        # #3530: commit_results ran under ||, so a rejected commit read as "nothing changed": the worktree and branch
        # were force-removed and the run's own exit code returned, losing the trials (or a holdout look's record).
        hook = self.repo / '.git' / 'hooks' / 'pre-commit'
        hook.write_text('#!/bin/sh\nexit 1\n', newline='\n')
        hook.chmod(0o755)
        out = self.run_script('develop', 'exp1')
        self.assertEqual(out.returncode, 5, out.stderr)
        self.assertIn('the results commit failed', out.stderr)
        self.assertNotIn('nothing to commit', out.stderr)
        work = self.kept_worktree()
        self.assertIn('-m lab develop exp1', (work / 'lab' / 'results' / 'trials.jsonl').read_text())
        self.assertRegex(self.branches(self.repo), r'^research/local-develop-exp1-')
        self.assertEqual(self.branches(self.origin), '')
        self.assertFalse((self.tmp / 'gh.args').exists())

    def test_a_failed_push_keeps_the_commit_and_worktree_and_fails(self):
        git(self.env, self.repo, 'remote', 'set-url', '--push', 'origin', str(self.tmp / 'gone.git'))
        out = self.run_script('develop', 'exp1')
        self.assertEqual(out.returncode, 6, out.stderr)
        self.assertIn('the push failed', out.stderr)
        self.kept_worktree()
        branch = self.branches(self.repo)
        self.assertIn('-m lab develop exp1', git(self.env, self.repo, 'show', f'{branch}:lab/results/trials.jsonl'))
        self.assertFalse((self.tmp / 'gh.args').exists())

    def test_the_idea_loops_roster_exclusion_is_committed_and_nothing_else_in_lab_explore(self):
        # lab.research.local_ideas.register_exclusion writes the roster's [[excluded]] entry (#2310); the commit
        # staged only lab/results and lab/experiments, so the entry was left behind and the roster test went red (#2447).
        (self.repo / 'lab' / 'explore').mkdir(parents=True)
        for name in ('cohort-2026-10.toml', 'roster.py'):
            (self.repo / 'lab' / 'explore' / name).write_text('# base\n', newline='\n')
        git(self.env, self.repo, 'add', '.')
        git(self.env, self.repo, 'commit', '-q', '-m', 'roster')
        git(self.env, self.repo, 'push', '-q', 'origin', 'develop')
        self.tool('python', 'mkdir -p lab/results && echo "{}" >> lab/results/trials.jsonl && '
                            'echo "[[excluded]]" >> lab/explore/cohort-2026-10.toml && echo "# edit" >> lab/explore/roster.py')
        out = self.run_script('ideas', NO_PR='1')
        self.assertEqual(out.returncode, 0, out.stderr)
        changed = git(self.env, self.repo, 'show', '--name-only', '--format=', self.branches(self.repo)).split()
        self.assertIn('lab/explore/cohort-2026-10.toml', changed)
        self.assertNotIn('lab/explore/roster.py', changed, 'the loop commits data, never code')

    def windows_made_worktree(self):
        """A worktree as Windows git leaves it (.claude/worktrees/agent-*): its .git file names a C:/ gitdir."""
        wt = self.tmp / 'wt'
        git(self.env, self.repo, 'worktree', 'add', '-q', '-b', 'feature', str(wt))
        git(self.env, wt, 'commit', '-q', '--allow-empty', '-m', 'a new experiment')
        (wt / '.git').write_text('gitdir: C:/fake/desk/.git/worktrees/wt\n', newline='\n')
        return wt

    def test_runs_from_a_windows_made_worktree_on_its_branch(self):
        # #2768: WSL git cannot read a C:/ gitdir, so the run failed and a direct run recorded code_commit null.
        wt = self.windows_made_worktree()
        (self.path / 'wslpath').write_text(f'#!/bin/sh\n[ "$1" = -u ] && printf "%s\\n" "$2" | sed "s#^C:/fake#{self.tmp}#"\n',
                                           newline='\n')
        (self.path / 'wslpath').chmod(0o755)
        self.tool('python', 'mkdir -p lab/results && git rev-parse HEAD >> lab/results/trials.jsonl')
        out = self.run_script('develop', 'exp1', NO_PR='1', cwd=wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        branch = self.branches(self.repo)
        trials = git(self.env, self.repo, 'show', f'{branch}:lab/results/trials.jsonl')
        self.assertEqual(trials, git(self.env, self.repo, 'rev-parse', 'feature'), 'the run is pinned to the branch')
        self.assertEqual((wt / '.git').read_text(), 'gitdir: C:/fake/desk/.git/worktrees/wt\n', 'nothing on disk changes')
        self.assertEqual(len(git(self.env, self.repo, 'worktree', 'list').splitlines()), 2, 'the run worktree is removed')

    def after_local_midnight(self):
        """The env of a run that started at 23:50 local and commits at 00:05: a zone where it is now just after
        midnight, and a ``date`` that reads 15 minutes back (the script's clock at the start; git keeps the real one)."""
        utc = datetime.now(timezone.utc)
        offset = (5 - utc.hour * 60 - utc.minute) % 1440
        offset -= 1440 if offset > 14 * 60 else 0  # a real UTC offset, -10:00 to +14:00
        real = shutil.which('date')
        (self.path / 'date').write_text(f'#!/bin/sh\nexec {real} -d "@$(( $({real} +%s) - 900 ))" "$@"\n', newline='\n')
        (self.path / 'date').chmod(0o755)
        return {'TZ': f'XYZ{"-" if offset >= 0 else "+"}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}'}

    def test_an_idea_run_across_local_midnight_is_authored_on_its_start_day_and_not_refused(self):
        # #3611: local_ideas stamps registered with the run's start day, the commit came after midnight, and
        # spent_windows refused the toml as registered before its first commit (the author date it reads).
        self.tool('python', 'mkdir -p lab/results lab/experiments && echo "{}" >> lab/results/trials.jsonl && '
                            'printf \'name = "loop-idea"\\nregistered = "%s"\\nholdout = ["2099-01-01", "2099-06-30"]\\n\' '
                            '"$(date +%F)" > lab/experiments/loop-idea.toml')
        out = self.run_script('ideas', NO_PR='1', **self.after_local_midnight())
        self.assertEqual(out.returncode, 0, out.stderr)
        branch = self.branches(self.repo)
        authored, committed = git(self.env, self.repo, 'log', '-1', '--format=%as %cs', branch).split()
        toml = tomllib.loads(git(self.env, self.repo, 'show', f'{branch}:lab/experiments/loop-idea.toml'))
        self.assertEqual(authored, toml['registered'], 'git records the day the loop stamped')
        self.assertLess(authored, committed, 'the commit came after local midnight')
        checkout = self.tmp / 'check'
        git(self.env, self.repo, 'worktree', 'add', '-q', str(checkout), branch)
        exp = SimpleNamespace(name='loop-idea', kind='backtest', holdout=tuple(toml['holdout']),
                              registered=toml['registered'])
        self.assertEqual(spent_windows.check(exp, today=date.fromisoformat(committed),
                                             experiments_dir=checkout / 'lab' / 'experiments'), [])

    def test_other_commands_commit_at_the_current_time(self):
        out = self.run_script('develop', 'exp1', NO_PR='1', **self.after_local_midnight())
        self.assertEqual(out.returncode, 0, out.stderr)
        authored, committed = git(self.env, self.repo, 'log', '-1', '--format=%at %ct', self.branches(self.repo)).split()
        self.assertEqual(authored, committed)

    def test_refuses_a_worktree_wsl_git_cannot_resolve(self):
        wt = self.windows_made_worktree()
        (self.path / 'wslpath').write_text('#!/bin/sh\nexit 1\n', newline='\n')
        (self.path / 'wslpath').chmod(0o755)
        out = self.run_script('develop', 'exp1', NO_PR='1', cwd=wt)
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertIn('git worktree add inside WSL', out.stderr)
        self.assertEqual(self.branches(self.repo), '')


if __name__ == '__main__':
    unittest.main()
