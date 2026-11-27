"""The parallel runner's worker default (tests/parallel.py): the cgroup quota, then affinity, no more than the
available memory pays for, capped; ``CI_WORKERS`` wins. A CI runner container saw the host's core count through
``os.cpu_count()`` and ran out of memory (2026-10-23); the memory bound is what keeps that from happening again, so
the cap no longer has to hold a 16-thread PC with memory to spare at four workers."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import parallel


class Workers(unittest.TestCase):
    def quota(self, text):
        p = Path(self.tmp.name) / 'cpu.max'
        p.write_text(text)
        return parallel.cgroup_cpus(str(p))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_cgroup_quota_is_rounded_up_and_max_means_none(self):
        self.assertEqual(self.quota('200000 100000\n'), 2)
        self.assertEqual(self.quota('150000 100000\n'), 2)
        self.assertEqual(self.quota('50000 100000\n'), 1)
        self.assertIsNone(self.quota('max 100000\n'))
        self.assertIsNone(self.quota('garbage'))
        self.assertIsNone(parallel.cgroup_cpus(str(Path(self.tmp.name) / 'missing')))

    def test_the_default_is_the_quota_capped_and_never_the_hosts_core_count(self):
        self.enterContext(patch.object(parallel, 'available_mb', return_value=None))  # no memory bound here
        with patch.object(parallel, 'cgroup_cpus', return_value=2), patch('os.cpu_count', return_value=64):
            self.assertEqual(parallel.default_workers({}), 2)
        with patch.object(parallel, 'cgroup_cpus', return_value=32), patch('os.cpu_count', return_value=64):
            self.assertEqual(parallel.default_workers({}), parallel.MAX_WORKERS)
        with patch.object(parallel, 'cgroup_cpus', return_value=None), patch('os.sched_getaffinity', return_value={0, 1, 2}, create=True):
            self.assertEqual(parallel.default_workers({}), 3)
        with patch.object(parallel, 'cgroup_cpus', return_value=None), patch('os.sched_getaffinity', side_effect=OSError, create=True), \
                patch('os.cpu_count', return_value=64):
            self.assertEqual(parallel.default_workers({}), parallel.MAX_WORKERS)

    def test_memory_bounds_the_default_and_a_small_runner_never_starves(self):
        """The 2026-10-23 incident: 16 usable CPUs on a runner with 1 GB free start 3 workers, not 16; the PC with
        16 threads and 18 GB free gets the cap; unknown memory (macOS) leaves the CPU count alone."""
        with patch.object(parallel, 'cgroup_cpus', return_value=16):
            with patch.object(parallel, 'available_mb', return_value=1000):
                self.assertEqual(parallel.default_workers({}), 3)
            with patch.object(parallel, 'available_mb', return_value=100):
                self.assertEqual(parallel.default_workers({}), 1)
            with patch.object(parallel, 'available_mb', return_value=18000):
                self.assertEqual(parallel.default_workers({}), parallel.MAX_WORKERS)
            with patch.object(parallel, 'available_mb', return_value=None):
                self.assertEqual(parallel.default_workers({}), parallel.MAX_WORKERS)
        with patch.object(parallel, 'cgroup_cpus', return_value=2), patch.object(parallel, 'available_mb', return_value=18000):
            self.assertEqual(parallel.default_workers({}), 2)
        self.assertGreaterEqual(parallel.MAX_WORKERS, 4)  # never below what the suites ran on before

    def test_available_mb_reads_meminfo_and_is_none_when_unreadable(self):
        p = Path(self.tmp.name) / 'meminfo'
        p.write_text('MemTotal:       22545408 kB\nMemFree:        13562880 kB\nMemAvailable:   18410016 kB\n')
        self.assertEqual(parallel.available_mb(str(p)), 17978)
        p.write_text('MemTotal:       22545408 kB\n')
        self.assertIsNone(parallel.available_mb(str(p)))
        p.write_text('MemAvailable:   lots\n')
        self.assertIsNone(parallel.available_mb(str(p)))
        self.assertIsNone(parallel.available_mb(str(Path(self.tmp.name) / 'missing')))

    def test_ci_workers_wins_when_it_is_a_positive_integer(self):
        self.enterContext(patch.object(parallel, 'available_mb', return_value=None))
        with patch.object(parallel, 'cgroup_cpus', return_value=2):
            self.assertEqual(parallel.default_workers({'CI_WORKERS': '6'}), 6)
            self.assertEqual(parallel.default_workers({'CI_WORKERS': '0'}), 2)
            self.assertEqual(parallel.default_workers({'CI_WORKERS': 'four'}), 2)


class Modules(unittest.TestCase):
    def test_ops_runs_what_discover_runs_there_as_top_level_modules(self):
        names = parallel.modules('ops')
        expected = {p.stem for p in (parallel.ROOT / 'ops' / 'tests').glob('test_*.py')}
        self.assertEqual(set(names), expected)
        self.assertTrue(names and all('.' not in n for n in names))
        self.assertTrue(all(n.startswith('tests.') for n in parallel.modules()))

    def test_a_green_module_prints_nothing_and_a_red_one_shows_what_it_printed(self):
        import sys
        import types
        for name, ok in (('_quiet_green', True), ('_quiet_red', False)):
            mod = types.ModuleType(name)

            class T(unittest.TestCase):
                def test_it(self, ok=ok):
                    print('Traceback: boom', file=sys.stderr)
                    self.assertTrue(ok)
            mod.T = T
            with patch.dict(sys.modules, {name: mod}):
                _, ran, failures, errors, _, _, report = parallel.run_module(name)
            self.assertEqual((ran, failures, errors), (1, 0 if ok else 1, 0))
            self.assertEqual(report == '', ok)
            if not ok:
                self.assertIn('Traceback: boom', report)


class BlasThreads(unittest.TestCase):
    def test_a_worker_starts_with_one_blas_thread_unless_the_caller_set_it(self):
        mine = {k: v for k, v in os.environ.items() if k not in parallel.BLAS_THREADS} | {'MKL_NUM_THREADS': '3'}
        with patch.dict(os.environ, mine, clear=True):
            parallel.pin_blas()
            # a child process, as a spawned worker is (a Pool here would fail: a worker of the runner cannot start one)
            child = subprocess.run([sys.executable, '-c', 'import json, os, sys; print(json.dumps([os.getenv(n) for n in sys.argv[1:]]))',
                                    *parallel.BLAS_THREADS], capture_output=True, text=True, check=True)
        self.assertEqual(dict(zip(parallel.BLAS_THREADS, json.loads(child.stdout))),
                         {'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1', 'MKL_NUM_THREADS': '3'})
