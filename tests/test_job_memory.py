"""Per-job memory readings (terminal/scheduler.py ``MEMORY``, terminal/service.py ``resources``): each run of a job
records the process's resident set before and after it, so /api/system can name the job whose runs grow the process."""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
import unittest.mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402
import service  # noqa: E402
from lab.core import activity  # noqa: E402

EMPTY = {'rss_before_mb': None, 'rss_after_mb': None, 'rss_delta_mb': None, 'rss_max_delta_mb': None}


def readings(*values):
    """A ``rss_mb`` that serves ``values`` in order, counting its calls."""
    it = iter(values)
    calls = []

    def read():
        calls.append(1)
        return next(it)
    read.calls = calls
    return read


class JobMemoryTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(activity, 'LOG', Path(tmp) / 'activity.jsonl'))  # a failed run's activity line
        for name in ('probes', 'vetoes'):
            stack.enter_context(patch.dict(scheduler.MEMORY[name], EMPTY))
            stack.enter_context(patch.dict(scheduler.JOBS[name], value=None, at=None, error=None, seconds=None, runs=0))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def test_rss_mb_reads_this_process(self):
        if not Path('/proc/self/statm').exists():
            self.skipTest('no /proc on this platform')
        self.assertGreater(scheduler.rss_mb(), 1.0)

    def test_release_memory_runs_and_measured_trims_before_the_after_reading(self):
        calls = []
        with patch.object(scheduler, 'release_memory', lambda: calls.append('trim') or True), \
                patch.object(scheduler, 'rss_mb', lambda: calls.append('read') or 100.0):
            scheduler.measured('probes', lambda: calls.append('job'))
        self.assertEqual(calls, ['read', 'job', 'trim', 'read'])  # the trim sits between the job and its after reading
        self.assertIsInstance(scheduler.release_memory(), bool)  # real call: Linux trims, elsewhere False, never raises

    def test_a_run_collects_and_trims_once(self):
        """#2166: ``run_job`` of a measured job runs one full collection and one ``malloc_trim``, not two and three
        (``release_memory`` and a second trim in ``run_job``'s finally): on the shared-core VM the extra collections
        were pure CPU, about twenty a minute across the one-minute jobs."""
        libc = unittest.mock.MagicMock()
        with patch('gc.collect') as collect, patch('ctypes.CDLL', return_value=libc), patch.object(scheduler, 'rss_mb', lambda: 100.0):
            scheduler.run_job('probes', lambda: {'ok': True})
        self.assertEqual(collect.call_count, 1)
        self.assertEqual(libc.malloc_trim.call_count, 1)
        libc.malloc_trim.assert_called_with(0)

    def test_every_job_has_a_memory_record(self):
        self.assertEqual(set(scheduler.MEMORY), set(scheduler.JOBS))
        self.assertEqual(scheduler.MEMORY['probes'], EMPTY)

    def test_run_job_records_the_delta_and_keeps_the_largest(self):
        with patch.object(scheduler, 'rss_mb', readings(100.0, 112.5, 112.5, 110.0)):
            scheduler.run_job('probes', lambda: {'ok': True})
            self.assertEqual(scheduler.MEMORY['probes'], {'rss_before_mb': 100.0, 'rss_after_mb': 112.5, 'rss_delta_mb': 12.5,
                                                           'rss_max_delta_mb': 12.5})
            scheduler.run_job('probes', lambda: {'ok': True})
        self.assertEqual(scheduler.MEMORY['probes'], {'rss_before_mb': 112.5, 'rss_after_mb': 110.0, 'rss_delta_mb': -2.5,
                                                       'rss_max_delta_mb': 12.5})
        self.assertEqual(scheduler.JOBS['probes']['runs'], 2)
        self.assertEqual(scheduler.JOBS['probes']['value'], {'ok': True})

    def test_a_failed_run_is_measured_too(self):
        def boom():
            raise RuntimeError('x')
        with patch.object(scheduler, 'rss_mb', readings(200.0, 260.0)):
            scheduler.run_job('probes', boom)
        self.assertEqual(scheduler.MEMORY['probes']['rss_delta_mb'], 60.0)
        self.assertEqual(scheduler.JOBS['probes']['error'], 'RuntimeError: x')

    def test_no_reading_records_nothing(self):
        with patch.object(scheduler, 'rss_mb', lambda: None):
            scheduler.run_job('probes', lambda: 1)
        self.assertEqual(scheduler.MEMORY['probes'], EMPTY)

    def test_a_background_run_is_measured_on_its_own_thread_only(self):
        runner = scheduler.Background('vetoes')
        read = readings(300.0, 340.0)
        seen = []
        with patch.object(scheduler, 'rss_mb', read):
            scheduler.run_job('vetoes', lambda: runner.call(lambda: seen.append(threading.current_thread().name) or {'v': 1}, 5.0))
            runner.thread.join(5.0)
        self.assertEqual(seen, ['vetoes'])  # the work ran on the runner's thread
        self.assertEqual(len(read.calls), 2)  # the scheduler's pass measured nothing of its own
        self.assertEqual(scheduler.MEMORY['vetoes'], {'rss_before_mb': 300.0, 'rss_after_mb': 340.0, 'rss_delta_mb': 40.0,
                                                       'rss_max_delta_mb': 40.0})
        self.assertEqual(scheduler.JOBS['vetoes']['value'], {'v': 1})

    def test_resources_serves_each_jobs_readings(self):
        with patch.object(scheduler, 'rss_mb', readings(100.0, 101.0)):
            scheduler.run_job('probes', lambda: {})
        jobs = service.resources()['jobs']
        self.assertEqual(set(jobs), set(scheduler.JOBS))
        self.assertEqual({k: jobs['probes'][k] for k in EMPTY}, {'rss_before_mb': 100.0, 'rss_after_mb': 101.0,
                                                                 'rss_delta_mb': 1.0, 'rss_max_delta_mb': 1.0})
        self.assertEqual({k: jobs['vetoes'][k] for k in EMPTY}, EMPTY)
        self.assertEqual(set(jobs['probes']), {'seconds', 'runs', 'error', *EMPTY})


def image_env() -> dict:
    """The ``ENV`` names and values the Dockerfile sets (``ENV A=1 B=2`` lines), as the containers start with them."""
    env = {}
    for line in (ROOT / 'Dockerfile').read_text().splitlines():
        if line.startswith('ENV '):
            env.update(pair.split('=', 1) for pair in line[4:].split() if '=' in pair)
    return env


class ImageAllocatorTest(unittest.TestCase):
    """#3449: pyarrow's default pool (its bundled mimalloc) kept the pages of every parquet read after they were freed,
    and neither ``malloc_trim`` nor ``release_unused`` handed them back, so the trader's resident set crept pass after
    pass (offline: 306 -> 487 MB over ten passes; 208 -> 219 MB on the system pool). The image picks the system pool,
    which ``release_memory`` trims after every job."""

    def test_the_image_puts_arrow_on_the_system_allocator(self):
        env = image_env()
        self.assertEqual(env.get('ARROW_DEFAULT_MEMORY_POOL'), 'system')
        self.assertEqual(env.get('MALLOC_ARENA_MAX'), '2')  # glibc's arenas bound what the system pool keeps

    def test_pyarrow_honours_the_images_pool(self):
        if importlib.util.find_spec('pyarrow') is None:
            self.skipTest('pyarrow is not installed')
        env = {**os.environ, **image_env()}
        out = subprocess.run([sys.executable, '-c', 'import pyarrow; print(pyarrow.default_memory_pool().backend_name)'],
                             env=env, capture_output=True, text=True, timeout=120, check=True)
        self.assertEqual(out.stdout.strip(), 'system')  # the pinned pyarrow reads the variable at import


if __name__ == '__main__':
    unittest.main()
