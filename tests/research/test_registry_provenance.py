"""Checkout identity only; no prices, research evaluations or repository writes."""
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from lab.research import registry


class CheckoutProvenance(unittest.TestCase):
    def snapshot(self, changed='', untracked='', after=None):
        commit = 'a' * 40
        answers = [commit, changed, untracked, after or commit]
        with patch.object(registry.subprocess, 'run', side_effect=[
                SimpleNamespace(stdout=value) for value in answers]) as run:
            result = registry._checkout_provenance()
        self.assertEqual(run.call_args_list[1].args[0],
                         ['git', '--no-optional-locks', 'diff', '--name-only', '--no-renames', '-z', 'HEAD'])
        self.assertEqual(run.call_args_list[2].args[0],
                         ['git', '--no-optional-locks', 'ls-files', '--others', '--exclude-standard', '-z'])
        # #3260: a read that refreshes the index must not take index.lock.
        self.assertTrue(all(call.args[0][:2] == ['git', '--no-optional-locks']
                            for call in run.call_args_list))
        self.assertTrue(all(call.kwargs['cwd'] == registry.LAB.parent for call in run.call_args_list))
        return result

    def test_clean_checkout_pins_full_sha(self):
        self.assertEqual(self.snapshot(), ('a' * 40, 'pinned'))

    def test_generated_results_do_not_hide_clean_source(self):
        self.assertEqual(self.snapshot('lab/results/trials.jsonl\0lab/results/x.json\0',
                                       'lab/results/new.csv\0'), ('a' * 40, 'pinned'))

    def test_tracked_and_new_executable_or_config_files_prevent_pin(self):
        for path in ['lab/research/registry.py', 'lab/strategies/library.py', 'lab/experiments/a.toml',
                     'lab/results/new.py', 'lab/results/new.toml', 'requirements.txt']:
            with self.subTest(path=path):
                self.assertEqual(self.snapshot(changed=path + '\0'), (None, 'dirty'))
                self.assertEqual(self.snapshot(untracked=path + '\0'), (None, 'dirty'))

    def test_head_change_during_snapshot_is_unpinned(self):
        self.assertEqual(self.snapshot(after='b' * 40), (None, 'changed'))

    def test_missing_git_failed_git_and_timeout_are_unavailable(self):
        for error in [FileNotFoundError(), subprocess.CalledProcessError(128, 'git'),
                      subprocess.TimeoutExpired('git', 2)]:
            with self.subTest(error=type(error).__name__), \
                 patch.object(registry.subprocess, 'run', side_effect=error):
                self.assertEqual(registry._checkout_provenance(), (None, 'unavailable'))
