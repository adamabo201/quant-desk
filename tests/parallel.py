"""The lab suite in parallel: ``python -m tests.parallel`` runs exactly what
``python -m unittest discover -s tests -t .`` runs, one test module at a time per worker process.

Why: ci bills the suites job by the minute, and the lab suite is most of it (about 750 s on one core). The runners
have more than one core, so the same tests in ``os.cpu_count()`` processes take a fraction of the wall time.

What stays the same: every module that ``discover`` finds (``tests/**/test*.py`` inside packages) runs whole, its
classes and tests in their usual order, each in a fresh process of its own, so no module sees state another module's import or patches
left behind (the order modules run in differs from run to run). A module that fails to import is an error, as it is under ``discover``. The
run fails on any failure or error, or when no test ran. Slowest-looking modules (the largest files) start first, so
one long module does not finish last on its own; the modules timed slowest (``SLOW``) go before them. The order only
decides when a module starts, never whether it runs. ``--workers 1`` runs one module at a time.

Workers: ``--workers N``, else ``CI_WORKERS``, else ``default_workers()``: the CPUs this process may actually use
(the cgroup CPU quota, ``/sys/fs/cgroup/cpu.max``, then the scheduler affinity), and no more than the available memory
pays for (``MemAvailable`` in ``/proc/meminfo`` over ``WORKER_MB``, a worker's peak with pandas loaded), capped at
``MAX_WORKERS``. ``os.cpu_count()`` reports the host's cores inside a container (a CI runner container saw the host's
count, started that many workers at about 0.25 GB each and ran out of memory: 2026-10-23); four workers run the suite in
about 180 s at under 1 GB, and the memory bound is what keeps a small runner safe, so a 16-thread PC runner with
memory to spare is no longer held at four.

Quiet output: a module's stderr and stdout (the tracebacks its tests provoke on purpose, "boom", "disk full") are
kept and printed only when that module fails, so a green run prints no traceback and a red one shows what it said.

``--start ops`` runs the ops suite the same way: what ``python -m unittest discover -s ops/tests -p 'test_*.py'`` runs
(``ops/tests/test_*.py`` as top-level modules, ``ops/tests/`` and ``ops/`` on ``sys.path``, from the repository root), so
it uses every core instead of one.

``--only NAME ...`` runs just those modules of the chosen start, as ``modules`` names them (``tests.test_x``, or
``test_x`` under ``--start ops``); ``ops.tests.test_x`` and a file path are accepted too. A name that is not one of
them exits 2, so a typo never passes as "no test ran" elsewhere.
"""
import argparse
import contextlib
import io
import multiprocessing
import os
import sys
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
# The slowest modules as timed on 2026-10-15 (seconds on one core), started first. A stale entry only changes the order.
SLOW = ('test_scheduler_split', 'test_consensus_study', 'test_explore_roster', 'test_live_fence_inline',
        'test_discovery_null', 'test_full_exit_qty', 'test_data_receipts')


def in_packages(path, top):
    """True when every folder from ``top`` down to ``path``'s own holds an ``__init__.py``: discover enters only
    packages, so a test file under a plain folder (``tests/fixtures/``) is not a test module."""
    folder = path.parent
    while folder != top:
        if not (folder / '__init__.py').is_file():
            return False
        folder = folder.parent
    return True


def modules(start='tests', tests=TESTS):
    """What discover loads, largest file first: ``tests/**/test*.py`` in packages as dotted names
    (``tests.test_x``, ``tests.macro.test_fed``; ``-s tests -t .``), or ``ops/tests/test_*.py`` as ``<name>``
    (``-s ops/tests -p 'test_*.py'``, top level only)."""
    if start == 'tests':
        files = [p for p in tests.rglob('test*.py') if in_packages(p, tests)]
        prefix, top = tests.name + '.', tests
    else:
        files, prefix, top = list((ROOT / 'ops' / 'tests').glob('test_*.py')), '', ROOT / 'ops' / 'tests'
    files.sort(key=lambda p: (SLOW.index(p.stem) if p.stem in SLOW else len(SLOW), -p.stat().st_size, p.name))
    return [prefix + '.'.join(p.relative_to(top).with_suffix('').parts) for p in files]


def pick(names, only, start='tests'):
    """``names`` (in their run order) restricted to ``only``; (picked, the entries of ``only`` that match none)."""
    def norm(name):
        name = name.replace('\\', '/').removesuffix('.py').replace('/', '.')
        return name.removeprefix('ops.tests.') if start == 'ops' else name
    wanted = {norm(n): n for n in only}
    return [n for n in names if n in wanted], [raw for key, raw in wanted.items() if key not in names]


def run_module(name):
    """Run one module's tests in this worker; (name, tests run, failures, errors, skipped, seconds, report)."""
    started = time.monotonic()
    stream, said = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)
    report = '' if result.wasSuccessful() else stream.getvalue() + (
        f'\n---- what {name} printed\n{said.getvalue()}' if said.getvalue() else '')
    return (name, result.testsRun, len(result.failures) + len(result.unexpectedSuccesses), len(result.errors),
            len(result.skipped), time.monotonic() - started, report)


MAX_WORKERS = 12  # the owner's PC shares its 16 threads with other suites; CI_WORKERS or --workers overrides
WORKER_MB = 300   # one worker's peak RSS with pandas and the lab imported (about 0.25 GB on 2026-10-23, with headroom)


def available_mb(path='/proc/meminfo') -> int | None:
    """``MemAvailable`` from ``/proc/meminfo`` in MB (what the kernel can hand out without swapping); None when
    unreadable (macOS, a container without procfs)."""
    try:
        for line in open(path):
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def cgroup_cpus(path='/sys/fs/cgroup/cpu.max') -> int | None:
    """The CPUs the cgroup v2 quota allows (``quota period``, ``max`` for none), rounded up; None when unreadable."""
    try:
        quota, period = open(path).read().split()[:2]
        return None if quota == 'max' else max(1, -(-int(quota) // int(period)))
    except (OSError, ValueError, IndexError):
        return None


def default_workers(env=None) -> int:
    """``CI_WORKERS`` when set to a positive integer, else the usable CPUs (cgroup quota, then affinity, then
    ``os.cpu_count()``), no more than the available memory pays for (``WORKER_MB`` each; unknown memory means no
    bound), at least 1 and at most ``MAX_WORKERS``."""
    env = os.environ if env is None else env
    try:
        n = int(env.get('CI_WORKERS', ''))
        if n > 0:
            return n
    except ValueError:
        pass
    cpus = cgroup_cpus()
    if cpus is None:
        try:
            cpus = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            cpus = os.cpu_count() or 1
    mem = available_mb()
    by_memory = MAX_WORKERS if mem is None else mem // WORKER_MB
    return max(1, min(MAX_WORKERS, cpus, by_memory))


BLAS_THREADS = ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS')


def pin_blas(env=None) -> None:
    """One BLAS thread per worker unless the caller set otherwise: numpy starts a thread per core in every worker, and
    several suites at once put the 32-core PC at load 70 with timing tests flaking (#3276). Workers inherit ``env``."""
    env = os.environ if env is None else env
    for name in BLAS_THREADS:
        env.setdefault(name, '1')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--workers', type=int, default=None)
    parser.add_argument('--start', choices=('tests', 'ops'), default='tests')
    parser.add_argument('--only', nargs='+', metavar='NAME', help='run only these modules')
    args = parser.parse_args(argv)
    if args.workers is None:
        args.workers = default_workers()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if args.start == 'ops':
        # ops tests load as top-level modules and import the scripts they test top-level; spawned workers inherit it
        sys.path[:0] = [str(ROOT / 'ops' / 'tests'), str(ROOT / 'ops')]
    os.chdir(ROOT)  # as `-t .` from the repository root: tests read paths relative to it
    names = modules(args.start)
    if args.only:
        names, unknown = pick(names, args.only, args.start)
        if unknown:
            print(f'no such test module under {args.start}: {", ".join(unknown)}', file=sys.stderr)
            return 2
    pin_blas()
    started = time.monotonic()
    ran = failures = errors = skipped = 0
    slowest = []
    # spawn: each worker starts clean (no state forked from this process), on Linux and macOS alike.
    # maxtasksperchild=1: every module imports in a fresh process, as nothing else ran before it (risk review of #1123:
    # a module bound at import, lab/predmarkets/forecast_review.py FORECASTS, kept another module's patched path).
    with multiprocessing.get_context('spawn').Pool(max(1, args.workers), maxtasksperchild=1) as pool:
        for name, n, f, e, s, seconds, report in pool.imap_unordered(run_module, names):
            ran, failures, errors, skipped = ran + n, failures + f, errors + e, skipped + s
            slowest.append((seconds, name))
            if report:
                print(f'\n==== {name}\n{report}', flush=True)
    wall = time.monotonic() - started
    slowest.sort(reverse=True)
    print(f'\n{len(names)} modules, {ran} tests in {wall:.1f} s on {args.workers} workers; slowest: '
          + ', '.join(f'{name.removeprefix("tests.")} {seconds:.0f} s' for seconds, name in slowest[:5]))
    if failures or errors or not ran:
        print(f'FAILED (failures={failures}, errors={errors}, skipped={skipped})')
        return 1
    print(f'OK (skipped={skipped})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
