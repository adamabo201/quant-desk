"""Test helpers for the explore entry gate (``lab.trading.safety.EXPLORE_PARTITION``; deploy review 2026-10-05, #541).

W5c's explore trader and W6c's same-day trader reuse these in their tests:

* ``assert_refused(test, fn, *args, **kw)``: with the gate as committed, ``fn`` raises ``ExploreNotPartitioned`` and the
  message names every missing prerequisite. Assert the fakes saw no request and the files no write as well.
* ``opened(*names)``: a context manager (or test decorator) that marks the named prerequisites done, all six by
  default, only for its duration. A test uses it to run an explore path as it will run once its consumers are
  partitioned. It never changes the committed table, and an unknown name raises ``KeyError``, so a typo cannot open
  the gate without anyone noticing.
"""
from unittest.mock import patch

from lab.trading import safety


def opened(*names: str):
    names = names or tuple(safety.EXPLORE_PARTITION)
    unknown = [n for n in names if n not in safety.EXPLORE_PARTITION]
    if unknown:
        raise KeyError(f'not an explore prerequisite: {unknown} (lab.trading.safety.EXPLORE_PARTITION)')
    return patch.dict(safety.EXPLORE_PARTITION, dict.fromkeys(names, True))


def assert_refused(test, fn, *args, **kw) -> safety.ExploreNotPartitioned:
    missing = safety.explore_partitioned()
    test.assertTrue(missing, 'the explore gate is open: nothing to refuse')
    with test.assertRaises(safety.ExploreNotPartitioned) as cm:
        fn(*args, **kw)
    for name in missing:
        test.assertIn(name, str(cm.exception))
    return cm.exception
