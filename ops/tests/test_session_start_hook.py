"""The session-start hook protects worktree registrations from gc (#3021) and prints the in-progress issues (#3215).

A worktree made by Windows git looks missing to WSL git and the reverse, so gc on either side could expire its
registration mid-session. The hook sets ``gc.worktreePruneExpire never`` in the repo it starts in; this runs the real
hook in a temp repo (no STATE.md, not a cloud session) and reads the setting back.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.tests import gitquiet

HOOK = Path(__file__).resolve().parents[2] / '.claude' / 'hooks' / 'session-start.sh'


@unittest.skipUnless(shutil.which('bash') and shutil.which('git'), 'needs bash and git')
class SessionStartPruneExpire(unittest.TestCase):
    def _run(self, repo: str) -> str:
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CODE_REMOTE'}
        env['CLAUDE_PROJECT_DIR'] = repo
        subprocess.run(['bash', str(HOOK)], cwd=repo, env=env, check=True, capture_output=True)
        got = subprocess.run(['git', 'config', '--get', 'gc.worktreePruneExpire'], cwd=repo,
                             capture_output=True, text=True)
        return got.stdout.strip()

    def test_sets_never_and_keeps_it(self):
        with tempfile.TemporaryDirectory() as repo:
            def git(*a):
                subprocess.run(['git', *a], cwd=repo, check=True, capture_output=True)
            git('init', '-q')
            gitquiet.quiet(git)
            git('config', 'gc.worktreePruneExpire', '3.months.ago')
            self.assertEqual(self._run(repo), 'never')
            self.assertEqual(self._run(repo), 'never')



@unittest.skipUnless(shutil.which('bash') and shutil.which('git') and shutil.which('timeout'), 'needs bash, git, timeout')
class SessionStartIssues(unittest.TestCase):
    """The backlog file is retired (#3215): the hook prints the top in-progress issues from ``gh``, or nothing."""

    def _run(self, gh_script: str) -> str:
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as bindir:
            def git(*a):
                subprocess.run(['git', *a], cwd=repo, check=True, capture_output=True)
            git('init', '-q')
            gitquiet.quiet(git)
            Path(repo, '.claude').mkdir()
            Path(repo, '.claude', 'STATE.md').write_text('# State\n', encoding='utf-8')
            gh = Path(bindir, 'gh')
            gh.write_text('#!/bin/sh\n' + gh_script, encoding='utf-8')
            gh.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CODE_REMOTE'}
            env.update(CLAUDE_PROJECT_DIR=repo, PATH=f"{bindir}{os.pathsep}{env.get('PATH', '')}")
            return subprocess.run(['bash', str(HOOK)], cwd=repo, env=env, check=True, capture_output=True,
                                  text=True).stdout

    def test_prints_state_then_the_issues(self):
        out = self._run('echo "- #1 First"\n')
        self.assertIn('=== .claude/STATE.md ===', out)
        self.assertIn('=== in-progress issues', out)
        self.assertIn('- #1 First', out)
        self.assertNotIn('backlog', out)

    def test_a_failing_gh_prints_nothing_and_does_not_fail(self):
        out = self._run('exit 1\n')
        self.assertIn('=== .claude/STATE.md ===', out)
        self.assertNotIn('in-progress issues', out)


if __name__ == '__main__':
    unittest.main()
