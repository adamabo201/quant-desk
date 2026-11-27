"""Research routes and evidence projection (extracted from terminal.service).

Pure view generation and caching for the Research leaderboard and evidence.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import re
import traceback

REPO = Path(__file__).resolve().parent.parent
CURVES = ('equity_curve', 'underlying_curve', 'drawdown_curve')
RESEARCH_UNSERVED = frozenset({'experiments'})
EVIDENCE_REQUIRED = ('sample.dev.window', 'sample.dev.days', 'sample.holdout.window', 'sample.holdout.days',
                     'costs.base', 'costs.stress', 'costs.holdout_cost_drag_per_year.base',
                     'costs.holdout_cost_drag_per_year.stress', 'costs.turnover_per_year',
                     'provenance.data_version', 'provenance.holdout_at', 'provenance.looks', 'provenance.developed_at',
                     'provenance.evaluation_revision', 'provenance.previous_holdouts')
EVIDENCE_CACHE_MAX = 64
_EVIDENCE_CACHE: dict = {}  # path -> ((mtime_ns, size), projection of the file)
_ev_REVISION = re.compile(r'[0-9a-f]{7,40}')
_RESEARCH_CACHE: dict = {}  # 'board' -> (key, leaderboard.json as read with every row's evidence)


def read(path: Path, fallback=None):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError, OSError):
        return fallback


def _results_key(results: Path):
    """``(name, mtime_ns, size)`` of every results file ``research`` may read."""
    try:
        return tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in results.glob('*.json')))
    except OSError:
        return None


def _ev_num(v, nonnegative=False):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and (v >= 0 or not nonnegative)
    return v if ok else None


def _ev_cost(v):
    return _ev_num(v, nonnegative=True)


def _ev_pinned_costs(h: dict):
    """(base, stress) bp per side as the holdout block itself records them, or None when it does not record both."""
    config = h.get('config') if isinstance(h.get('config'), dict) else {}
    leg = lambda k: h.get(k) if isinstance(h.get(k), dict) else {}
    for base, stress in ((h.get('cost_bps'), h.get('stress_cost_bps')), (config.get('cost_bps'), config.get('stress_cost_bps')),
                         (leg('base').get('cost_bps'), leg('stress').get('cost_bps'))):
        if _ev_cost(base) is not None and _ev_cost(stress) is not None:
            return base, stress
    return None


def _ev_count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _ev_window(v):
    """[start, end] as saved; an open-ended window is served as saved."""
    ok = isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], str) and (v[1] is None or isinstance(v[1], str))
    return list(v) if ok else None


def _ev_text(v):
    return v if isinstance(v, str) and v else None


def project_evidence(doc) -> dict:
    """The ``evidence`` object of one saved registry result."""
    doc = doc if isinstance(doc, dict) else {}
    h = doc.get('holdout') if isinstance(doc.get('holdout'), dict) else {}
    stats = lambda d, k: d.get(k) if isinstance(d.get(k), dict) else {}
    base, stress, dev = stats(h, 'base'), stats(h, 'stress'), stats(doc, 'dev_stats')
    commit = h.get('evaluated_at_commit')
    revision = commit if isinstance(commit, str) and _ev_REVISION.fullmatch(commit) else None
    prev = doc.get('previous_holdouts')
    previous = len(prev) if isinstance(prev, list) else (0 if h and prev is None else None)
    pinned = _ev_pinned_costs(h)
    cost_base, cost_stress = pinned or (doc.get('cost_bps'), doc.get('stress_cost_bps'))
    out = {'sample': {'unit': 'daily return observations',
                      'dev': {'window': _ev_window(doc.get('dev')), 'days': _ev_count(dev.get('days'))},
                      'holdout': {'window': _ev_window(doc.get('holdout_window')), 'days': _ev_count(stress.get('days'))}},
           'costs': {'unit': 'bp per side', 'basis': 'holdout record' if pinned else 'saved development assumption',
                     'holdout_verified': bool(pinned), 'base': _ev_cost(cost_base), 'stress': _ev_cost(cost_stress),
                     'holdout_cost_drag_per_year': {'basis': 'realized in the saved holdout', 'unit': 'fraction per year',
                                                    'base': _ev_cost(base.get('cost_drag_per_year')),
                                                    'stress': _ev_cost(stress.get('cost_drag_per_year'))},
                     'turnover_per_year': _ev_cost(stress.get('turnover_per_year'))},
           'provenance': {'data_version': _ev_count(h.get('data_version')), 'holdout_at': _ev_text(h.get('at')),
                          'looks': _ev_count(h.get('looks')), 'developed_at': _ev_text(doc.get('developed_at')),
                          'evaluation_revision': revision, 'previous_holdouts': previous}}

    def at(path):
        v = out
        for k in path.split('.'):
            v = v.get(k) if isinstance(v, dict) else None
        return v
    missing = [p for p in EVIDENCE_REQUIRED if at(p) is None]
    status = 'ok' if not missing else 'unavailable' if len(missing) == len(EVIDENCE_REQUIRED) else 'partial'
    reason = 'result_has_no_evidence_fields' if status == 'unavailable' else 'no_holdout' if not h else None
    return out | {'status': status, 'missing': missing} | ({'reason': reason} if reason else {})


def _ev_unavailable(reason: str) -> dict:
    return {'sample': None, 'costs': None, 'provenance': None, 'status': 'unavailable', 'missing': list(EVIDENCE_REQUIRED),
            'reason': reason}


def research_evidence(row: dict, results: Path) -> dict:
    """``evidence`` of one leaderboard row."""
    if row.get('kind'):
        return _ev_unavailable('study_row')
    name = row.get('experiment')
    if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]*', name):
        return _ev_unavailable('result_missing')
    path = results / f'{name}.json'
    try:
        st = path.stat()
    except OSError:
        return _ev_unavailable('result_missing')
    key = (st.st_mtime_ns, st.st_size)
    hit = _EVIDENCE_CACHE.get(path)
    if hit and hit[0] == key:
        return copy.deepcopy(hit[1])
    import sys
    svc = sys.modules.get('service') or sys.modules.get('terminal.service')
    reader = getattr(svc, 'read', read) if svc else read
    doc = reader(path)
    value = project_evidence(doc) if isinstance(doc, dict) else _ev_unavailable('result_unreadable')
    while len(_EVIDENCE_CACHE) >= EVIDENCE_CACHE_MAX and path not in _EVIDENCE_CACHE:
        _EVIDENCE_CACHE.pop(next(iter(_EVIDENCE_CACHE)), None)
    _EVIDENCE_CACHE[path] = (key, value)
    return copy.deepcopy(value)


def research_board(results: Path) -> dict:
    """``leaderboard.json`` with every row's saved-result evidence."""
    import sys
    svc = sys.modules.get('service') or sys.modules.get('terminal.service')
    reader = getattr(svc, 'read', read) if svc else read
    ev_fn = getattr(svc, 'research_evidence', research_evidence) if svc else research_evidence

    key = (reader, ev_fn, _results_key(results))
    hit = _RESEARCH_CACHE.get('board')
    if hit and key[2] is not None and hit[0] == key:
        return hit[1]
    board = reader(results / 'leaderboard.json', {'experiments': []})
    try:
        from lab.research import cash_hurdle
        board = cash_hurdle.annotate(board, reader(results / cash_hurdle.FILE, {}))
    except Exception:
        traceback.print_exc()
    try:
        board = {**board, 'experiments': [{**e, 'evidence': ev_fn(e, results)} if isinstance(e, dict) else e
                                          for e in board.get('experiments') or []]}
    except Exception:
        traceback.print_exc()
        return board
    if key[2] is not None:
        _RESEARCH_CACHE['board'] = (key, board)
    return board


def experiment_files(results: Path) -> list[str]:
    """The experiment files of the checkout whose ``results`` folder holds the leaderboard (``<lab>/experiments/*.toml``
    beside ``<lab>/results``), so the board and the file list always come from one place (#2360). A fixture that
    replaces the board through ``service.read`` replaces this the same way (``service.experiment_files``)."""
    return sorted(p.stem for p in (Path(results).parent / 'experiments').glob('*.toml'))


def research(results: Path | None = None):
    import sys
    from lab.predmarkets import forecast_feed
    try:
        from terminal import research_decisions
    except ImportError:
        import research_decisions
    svc = sys.modules.get('service') or sys.modules.get('terminal.service')
    rd = getattr(svc, 'research_decisions', research_decisions) if svc else research_decisions
    results = results or REPO / 'lab' / 'results'
    board = research_board(results)
    lister = getattr(svc, 'experiment_files', experiment_files) if svc else experiment_files
    try:
        from lab.desk import alphas
        board = alphas.annotate_leaderboard(board, files=lister(results))
        # a file not on the board yet has no result to read: its evidence says so, like every other row's
        board = {**board, 'experiments': [{**e, 'evidence': _ev_unavailable('not_on_board')} if isinstance(e, dict) and e.get('board') == 'pending'
                                          else e for e in board.get('experiments') or []]}
    except Exception:
        traceback.print_exc()
    try:
        board = rd.CANONICAL.annotate(board)
    except Exception:
        traceback.print_exc()
    try:  # the dated research calendar from the experiment files (lab/desk/research_dates.py); a failed read says so
        from lab.desk import research_dates
        whats_next = research_dates.cached(Path(results).parent / 'experiments', results)
    except Exception as e:
        traceback.print_exc()
        whats_next = {'as_of': None, 'rows': None, 'count': None, 'error': f'{type(e).__name__}: {e}'[:160]}
    return {'leaderboard': board, 'forecast_feed': forecast_feed.provenance(public=True), 'whats_next': whats_next}


def slim_research(r):
    """Experiments without their curves (/api/detail?kind=experiment), and without ``RESEARCH_UNSERVED``."""
    r = r if isinstance(r, dict) else {}
    board = dict(r.get('leaderboard') or {'experiments': []})
    board['experiments'] = [{k: v for k, v in e.items() if k not in CURVES} | {'curves': any(e.get(k) for k in CURVES)}
                            for e in board.get('experiments') or [] if isinstance(e, dict)]
    return {k: v for k, v in r.items() if k not in RESEARCH_UNSERVED} | {'leaderboard': board}


def research_view():
    return slim_research(research())
