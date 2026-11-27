"""The owner PC's loops run inside WSL (ops/pc/pc_loop.sh), scheduled by ops/pc/pc_loop.ps1.

Each run is a fresh worktree of origin/develop that is removed afterwards; the research run hands `claude -p` the
research routine's prompt with an allowlist that can open PRs and nothing else, and only when QUEUE.md has a ready
row or an idea-loop PR is open (owner, 2026-11-22); the idea, ratings and OKX funding runs make no Claude call.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / 'pc'
sys.path.insert(0, str(HERE))
from ops.tests.test_research_local import git, git_env, init  # noqa: E402

SCRIPT = HERE / 'pc_loop.sh'
QUEUE_HEAD = '# Research queue\n\n| # | name | hypothesis | venue | why now | status |\n|---|---|---|---|---|---|\n'
NOT_READY = ('| 1 | a | x | Alpaca | y | FAIL 2026-10-14 (dev): an open question |\n'
             '| 2 | b | x | Alpaca | y | open, needs code 2026-10-28: pre-registered |\n'
             '| 3 | c | x | Alpaca | y | **FAIL 2026-11-13** at the develop bar |\n')
READY = NOT_READY + '| 4 | d | x | Alpaca | y | open, develop owed: pre-registered 2026-11-15 |\n'
# 2026-11-24: the only open rows were these two, and the loop would have spent 120 Claude turns on neither.
WAITING = NOT_READY + ('| 5 | e | x | Kalshi | y | open (forward): one look on or after 2999-02-01 (`python -m x`) |\n'
                       '| 6 | f | x | Kalshi | y | open, data check 2026-11-15 (#2945) |\n')


@unittest.skipIf(sys.platform == 'win32' or not shutil.which('git'), 'the loops run in WSL or Linux')
class LoopsRunInWsl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = git_env(self.tmp)
        origin, seed, self.desk = self.tmp / 'origin.git', self.tmp / 'seed', self.tmp / 'desk'
        init(self.env, origin, '--bare')
        init(self.env, seed)
        (seed / 'docs' / 'routines').mkdir(parents=True)
        (seed / 'docs' / 'routines' / 'research.md').write_text('# Research\n\nnot this\n\n## Prompt\nDO THE RESEARCH\n',
                                                                 newline='\n')
        (seed / 'lab' / 'experiments').mkdir(parents=True)
        self.queue(READY)
        (seed / 'ops' / 'pc').mkdir(parents=True)
        (seed / 'ops' / 'pc' / 'research_local.sh').write_text('echo "research_local $* in $PWD"\n', newline='\n')
        git(self.env, seed, 'add', '.')
        git(self.env, seed, 'commit', '-q', '-m', 'base')
        git(self.env, seed, 'push', '-q', str(origin), 'develop')
        git(self.env, self.tmp, 'clone', '-q', str(origin), str(self.desk))
        self.path = self.tmp / 'path'
        self.path.mkdir()
        claude = self.path / 'claude'
        # Each call logs its argv to claude.args.<n> and exits with the code in claude.exit.<n> (0 when absent).
        claude.write_text(f'#!/bin/sh\nn=$(ls {self.tmp} | grep -c "^claude.args")\n'
                          f'printf "%s\\0" "$@" > {self.tmp}/claude.args.$n\n'
                          f'exit $(cat {self.tmp}/claude.exit.$n 2>/dev/null || echo 0)\n', newline='\n')
        claude.chmod(0o755)
        # A fake gh prints the open idea-loop PR count in gh.prs (0 when absent).
        gh = self.path / 'gh'
        gh.write_text(f'#!/bin/sh\necho "$*" >> {self.tmp}/gh.calls\ncat {self.tmp}/gh.prs 2>/dev/null || echo 0\n',
                      newline='\n')
        gh.chmod(0o755)
        # A fake Linux venv: its python logs its argv, cwd and LAB_CACHE to python.args, prints okx.out (stderr okx.err)
        # and exits with the code in okx.exit (0 when absent), as the OKX pull would.
        self.venv = self.tmp / 'venv'
        (self.venv / 'bin').mkdir(parents=True)
        python = self.venv / 'bin' / 'python'
        python.write_text(f'#!/bin/sh\nprintf "%s\\0" "$@" "$PWD" "$LAB_CACHE" > {self.tmp}/python.args\n'
                          f'cat {self.tmp}/okx.out 2>/dev/null || echo \'{{"SPY": {{"new": 3}}}}\'\n'
                          f'[ -f {self.tmp}/okx.err ] && cat {self.tmp}/okx.err >&2\n'
                          f'exit $(cat {self.tmp}/okx.exit 2>/dev/null || echo 0)\n', newline='\n')
        python.chmod(0o755)

    def queue(self, rows):
        seed = self.tmp / 'seed'
        (seed / 'lab' / 'experiments' / 'QUEUE.md').write_text(QUEUE_HEAD + rows, newline='\n')

    def run_loop(self, *args):
        env = {**self.env, 'DESK_REPO': str(self.desk), 'PATH': f'{self.path}:{os.environ["PATH"]}',
               'DESK_VENV': str(self.venv)}
        env.pop('LAB_CACHE', None)
        return subprocess.run(['bash', str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)

    def worktrees(self):
        return len(git(self.env, self.desk, 'worktree', 'list').splitlines())

    def args(self, n):
        return (self.tmp / f'claude.args.{n}').read_text().split('\0')

    def test_research_hands_claude_the_routine_prompt_and_the_allowlist(self):
        out = self.run_loop('research', '7')
        self.assertEqual(out.returncode, 0, out.stderr)
        args = self.args(0)
        prompt = args[args.index('-p') + 1]
        self.assertIn('DO THE RESEARCH', prompt)
        self.assertNotIn('not this', prompt)
        self.assertIn('headless on the owner', prompt)
        self.assertEqual(args[args.index('--max-turns') + 1], '7')
        self.assertEqual(set(args[args.index('--allowedTools') + 1].split(',')), {
            'Read', 'Edit', 'Write', 'Glob', 'Grep', 'Bash(bash ops/pc/research_local.sh:*)', 'Bash(ops/pc/research_local.sh:*)',
            'Bash(git:*)', 'Bash(gh pr:*)', 'Bash(gh issue:*)', 'Bash(gh run list:*)'})
        self.assertEqual(self.worktrees(), 1, 'the run worktree is removed')

    def test_research_makes_one_claude_call_and_no_improve_step(self):
        out = self.run_loop('research', '7')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn('improve', out.stdout)
        self.assertFalse((self.tmp / 'claude.args.1').exists(), 'one Claude call, no more')

    def push_queue(self, rows):
        self.queue(rows)
        seed = self.tmp / 'seed'
        git(self.env, seed, 'commit', '-q', '-am', 'queue')
        git(self.env, seed, 'push', '-q', str(self.tmp / 'origin.git'), 'develop')

    def test_research_without_a_ready_row_exits_0_before_claude(self):
        self.push_queue(NOT_READY)
        out = self.run_loop('research')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('no ready idea', out.stdout)
        self.assertFalse((self.tmp / 'claude.args.0').exists(), 'no Claude call')
        self.assertEqual(self.worktrees(), 1)

    def test_forward_rows_before_their_look_and_data_checks_are_not_work(self):
        self.push_queue(WAITING)
        out = self.run_loop('research')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("0 ready row(s), 1 'needs code' row(s)", out.stdout, 'the backlog shows')
        self.assertIn('no ready idea', out.stdout)
        self.assertFalse((self.tmp / 'claude.args.0').exists(), 'no Claude call')

    def test_a_forward_row_is_work_once_its_look_has_come(self):
        self.push_queue(WAITING.replace('2999-02-01', '2026-02-01'))
        out = self.run_loop('research')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("1 ready row(s), 1 'needs code' row(s)", out.stdout)
        self.assertTrue((self.tmp / 'claude.args.0').exists())

    def test_a_missing_repo_fails_by_name(self):
        # 2026-11-24: every loop failed on `cd` into a path that no longer existed, after the PC rebuild.
        gone = self.tmp / 'gone'
        out = subprocess.run(['bash', str(SCRIPT), 'ratings'], capture_output=True, text=True, timeout=60,
                             env={**self.env, 'DESK_REPO': str(gone), 'PATH': f'{self.path}:{os.environ["PATH"]}'})
        self.assertEqual(out.returncode, 3)
        self.assertIn(f'no desk checkout at {gone}: set DESK_REPO', out.stderr)

    def test_without_desk_repo_it_runs_from_the_checkout_it_sits_in(self):
        local = self.desk / 'ops' / 'pc' / 'pc_loop.sh'
        shutil.copy(SCRIPT, local)
        env = {k: v for k, v in self.env.items() if k != 'DESK_REPO'}
        out = subprocess.run(['bash', str(local), 'ratings'], capture_output=True, text=True, timeout=60,
                             env={**env, 'PATH': f'{self.path}:{os.environ["PATH"]}'})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('research_local ratings in ', out.stdout)
        self.assertEqual(self.worktrees(), 1)

    def test_an_open_idea_loop_pr_is_work_even_without_a_ready_row(self):
        self.push_queue(NOT_READY)
        (self.tmp / 'gh.prs').write_text('1\n', newline='\n')
        out = self.run_loop('research')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((self.tmp / 'claude.args.0').exists())

    def test_a_failed_research_run_fails_the_loop(self):
        (self.tmp / 'claude.exit.0').write_text('1\n', newline='\n')
        out = self.run_loop('research')
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.worktrees(), 1)

    def test_ideas_runs_at_most_five_ideas_and_no_ratings(self):
        seed = self.tmp / 'seed'
        (seed / 'ops' / 'pc' / 'research_local.sh').write_text('echo "research_local $*"\nexit 3\n', newline='\n')
        git(self.env, seed, 'commit', '-q', '-am', 'ideas fails')
        git(self.env, seed, 'push', '-q', str(self.tmp / 'origin.git'), 'develop')
        out = self.run_loop('ideas')
        self.assertEqual(out.returncode, 3, out.stderr)
        self.assertIn('research_local ideas --ideas 5', out.stdout)
        self.assertNotIn('ratings', out.stdout)
        self.assertEqual(self.worktrees(), 1)

    def test_ratings_runs_alone(self):
        out = self.run_loop('ratings')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('research_local ratings in ', out.stdout)
        self.assertFalse((self.tmp / 'claude.args.0').exists())
        self.assertEqual(self.worktrees(), 1)

    def test_ideas_runs_research_local_in_a_fresh_worktree_without_claude(self):
        out = self.run_loop('ideas')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('research_local ideas --ideas 5 in ', out.stdout)
        self.assertNotIn(str(self.desk) + '\n', out.stdout, 'not in the owner checkout')
        self.assertFalse((self.tmp / 'claude.args.0').exists())
        self.assertEqual(self.worktrees(), 1)

    def test_okx_pull_runs_only_the_pull_into_the_main_checkouts_cache(self):
        # #3652: OKX keeps about three months of funding, so the archive is pulled weekly, without Claude or a PR.
        out = self.run_loop('okx-pull')
        self.assertEqual(out.returncode, 0, out.stderr)
        *argv, cwd, cache = (self.tmp / 'python.args').read_text().split('\0')[:-1]
        self.assertEqual(argv, ['-m', 'lab.research.studies.equity_perp_funding_carry', '--pull-okx'])
        self.assertEqual(cache, str(self.desk / 'data' / 'cache'), 'the archive outlives the run worktree')
        self.assertNotEqual(Path(cwd).resolve(), self.desk.resolve(), 'the code is origin/develop, not the checkout')
        self.assertIn('{"SPY": {"new": 3}}', out.stdout, 'the counts go to the log')
        self.assertFalse((self.tmp / 'claude.args.0').exists(), 'no Claude call')
        self.assertFalse((self.tmp / 'gh.calls').exists(), 'no PR, no gh at all')
        self.assertEqual(self.worktrees(), 1)

    def test_a_refused_or_failed_pull_fails_the_run(self):
        # The pull refuses when OKX lists no SPY or QQQ X-perp, and a network fault raises: both fail the task.
        (self.tmp / 'okx.out').write_text('', newline='\n')
        (self.tmp / 'okx.err').write_text('OKX lists no SPY-USDT-SWAP: the X-perp instIds are wrong\n', newline='\n')
        (self.tmp / 'okx.exit').write_text('1\n', newline='\n')
        out = self.run_loop('okx-pull')
        self.assertEqual(out.returncode, 1)
        self.assertIn('OKX lists no SPY-USDT-SWAP', out.stderr)
        self.assertEqual(self.worktrees(), 1)

    def test_a_name_whose_fetch_failed_fails_the_run_and_keeps_the_counts(self):
        # pull_okx reports one name's error and exits 0 with the others archived; the task must still show it failed.
        report = '{"QQQ": {"archived": 0, "error": "URLError: timed out"}, "SPY": {"new": 3}}'
        (self.tmp / 'okx.out').write_text(report + '\n', newline='\n')
        out = self.run_loop('okx-pull')
        self.assertEqual(out.returncode, 5, out.stderr)
        self.assertIn(report, out.stdout)
        self.assertIn("a name's fetch failed", out.stderr)

    def test_okx_pull_without_the_venv_fails_by_name(self):
        shutil.rmtree(self.venv)
        out = self.run_loop('okx-pull')
        self.assertEqual(out.returncode, 2)
        self.assertIn(f'no Linux venv at {self.venv}', out.stderr)
        self.assertEqual(self.worktrees(), 1)

    def test_a_bad_mode_prints_the_usage(self):
        out = self.run_loop('bogus')
        self.assertEqual(out.returncode, 2)
        self.assertIn('usage:', out.stderr)


class TheScheduledTasksCallIntoWsl(unittest.TestCase):
    def test_the_tasks_run_the_wsl_loop_and_keep_register_and_unregister(self):
        ps1 = (HERE / 'pc_loop.ps1').read_text()
        self.assertIn('wsl.exe -d Ubuntu-24.04 -u $User -- bash -lc $inner', ps1)
        self.assertIn('git show origin/develop:ops/pc/pc_loop.sh', ps1)
        inner = next(line for line in ps1.splitlines() if line.startswith('$inner ='))
        self.assertEqual(inner.count('"'), 2, 'no inner double quotes: PowerShell 5.1 mangles them')
        self.assertIn('export DESK_REPO=$Repo && cd $Repo', inner, 'the Desktop repo, not ~/desk')
        self.assertNotIn('~/desk', ps1)
        self.assertIn('-User $User -Repo $Repo', ps1, 'the registered task keeps the repo path')
        for switch in ('if ($Register)', 'if ($Unregister)', "if ($Ideas) { 'ideas' }", "elseif ($Ratings) { 'ratings' }",
                       "elseif ($OkxPull) { 'okx-pull' }"):
            self.assertIn(switch, ps1)

    def test_a_failed_loop_fails_the_task(self):
        # 2026-11-24: the WSL exit code was logged but not returned, so Task Scheduler showed 0 for failed runs.
        ps1 = (HERE / 'pc_loop.ps1').read_text()
        body = [line for line in ps1.splitlines() if line.strip() and not line.lstrip().startswith('#')]
        self.assertEqual(body[-3:], ['$code = $LASTEXITCODE', '"== exit $code" | Out-File -Append -Encoding utf8 $log',
                                     'exit $code'])

    def test_no_script_names_the_old_onedrive_checkout(self):
        # 2026-11-24: the defaults named .../OneDrive/Documents/..., gone since the PC rebuild of 2026-11-22.
        for name in ('pc_loop.ps1', 'pc_loop.sh', 'wsl_setup.sh', 'research_local.sh'):
            self.assertNotIn('OneDrive', (HERE / name).read_text(), name)
        ps1 = (HERE / 'pc_loop.ps1').read_text()
        self.assertIn("[string]$Repo = ''", ps1, 'derived from where the script sits')
        inner = next(line for line in ps1.splitlines() if line.startswith('$inner ='))
        self.assertLess(inner.index('[ -e $Repo/.git ] ||'), inner.index('cd $Repo'), 'a missing repo fails by name')

    def test_the_schedules_run_when_there_is_work(self):
        ps1 = (HERE / 'pc_loop.ps1').read_text()
        self.assertIn('-Weekly -DaysOfWeek Wednesday -At 08:00', ps1)
        self.assertIn('-Weekly -DaysOfWeek Tuesday -At 04:30', ps1, 'the idea loop is weekly (2026-11-22)')
        self.assertIn('-Daily -At 02:30', ps1)
        self.assertEqual(ps1.count('-Daily'), 1, 'only the ratings stay nightly')

    def test_the_okx_pull_has_its_own_weekly_task(self):
        # #3652: its own task, so a failed pull fails only its own Last Run Result; -Unregister removes it too.
        ps1 = (HERE / 'pc_loop.ps1').read_text()
        self.assertIn("$okxTask = 'Desk OKX funding pull'", ps1)
        self.assertIn('-TaskName $okxTask -Action (New-ScheduledTaskAction -Execute \'powershell.exe\' -Argument "$run -OkxPull")',
                      ps1)
        self.assertIn('-Weekly -DaysOfWeek Monday -At 04:00', ps1)
        self.assertIn('foreach ($t in $task, $ideasTask, $ratingsTask, $okxTask)', ps1)


@unittest.skipIf(sys.platform == 'win32' or not shutil.which('jq'), 'the setup runs in WSL or Linux, with jq')
class TheSetupChecksTheOllamaModels(unittest.TestCase):
    """lab/research/local_ideas.py needs a chat and an embedding model; nomic-embed-text was missing until 2026-11-24."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def models(self, tags):
        path = self.tmp / 'path'
        path.mkdir(exist_ok=True)
        body = f"cat <<'EOF'\n{tags}\nEOF" if tags else 'exit 7'
        (path / 'curl').write_text(f'#!/bin/sh\n{body}\n', newline='\n')
        (path / 'curl').chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith('LAB_OLLAMA')}
        env.update(PATH=f'{path}:{os.environ["PATH"]}', LAB_OLLAMA_URL='http://127.0.0.1:9')
        return subprocess.run(['bash', str(HERE / 'wsl_setup.sh'), '--models'], capture_output=True, text=True,
                              env=env, timeout=60)

    def test_names_the_missing_model_and_fails(self):
        out = self.models('{"models": [{"name": "qwen3:14b"}]}')
        self.assertEqual(out.returncode, 1)
        self.assertIn('Ollama model qwen3:14b: present', out.stdout)
        self.assertIn('Ollama model nomic-embed-text: MISSING; on Windows run: ollama pull nomic-embed-text', out.stderr)

    def test_both_models_pass(self):
        out = self.models('{"models": [{"name": "nomic-embed-text:latest"}, {"name": "qwen3:14b"}]}')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn('MISSING', out.stderr)

    def test_ollama_down_fails(self):
        out = self.models('')
        self.assertEqual(out.returncode, 1)
        self.assertIn('Ollama does not answer at http://127.0.0.1:9', out.stderr)

    def test_a_missing_repo_fails_by_name_before_any_install(self):
        copy = self.tmp / 'nowhere' / 'ops' / 'pc' / 'wsl_setup.sh'
        copy.parent.mkdir(parents=True)
        shutil.copy(HERE / 'wsl_setup.sh', copy)
        env = {k: v for k, v in os.environ.items() if k != 'DESK_REPO'}
        out = subprocess.run(['bash', str(copy)], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 2)
        self.assertIn(f'no desk checkout at {self.tmp / "nowhere"}', out.stderr)


if __name__ == '__main__':
    unittest.main()
