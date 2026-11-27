"""Spent holdout windows (ADR 0040, #2918): a window looked at too often takes forward holdouts only.

    python -m lab.research.spent_windows               # recorded and forward windows: looks, years, limit, spent
    python -m lab.research.spent_windows <name> ...    # also what the rule would say about these tomls
    python -m lab.research.spent_windows --baseline    # rewrite the baseline (done once, when it was switched on)

**The look limit.** A window is spent once the best Sharpe expected from its looks by luck alone reaches the gate's
own holdout Sharpe bar (``registry.DEFAULT_PROMOTION['min_holdout_sharpe']``): from then on a zero-skill strategy is
expected to clear that bar on the window by selection alone. ``look_limit`` is the largest N whose expected best of
N zero-skill annual Sharpes (Bailey & López de Prado 2014, ``stats.expected_max_z``, with the theory sigma
1 / sqrt(years) of an annual Sharpe estimate, as ``desk_reality_check``) stays below the bar, recomputed from the
window's current length every time.

**Looks.** Counted as the desk reality check counts them (``desk_reality_check.load_looks``: one per stored holdout
equity series, a same-config ``DATA_VERSION`` re-look once, another config once more). A look covers its recorded
window's start to its last stored point. A look counts against a holdout span when it covers at least half of the
span's days (``shares``), so starts a day or two apart share one count, and a span mostly seen counts as seen.

**The rule.** A backtest or discovery toml outside ``BASELINE`` is refused when its holdout overlaps a span that was
already over its limit when the toml was registered, unless the holdout is forward. Only looks by other experiments
registered on or before it count, and, once it holds its own look, only those recorded before that look: a later look
never turns a recorded verdict into an ERROR. Forward means a pinned end and a start on or after both
``registered`` and ``registry.SPENT_WINDOW_RULE_FROM``; ``registered`` may not be in the future, before
``SPENT_WINDOW_RULE_FROM``, or before the toml's first commit (author date, ``first_commit``), and the holdout must be
the one in that commit (``first_holdout``, #3594: a holdout moved after seeing forward days is a new registration);
both are skipped without git, in a shallow clone or before the toml is committed, where the
``SPENT_WINDOW_RULE_FROM`` floor still holds. Studies (Kalshi, Polymarket, gate studies) are outside the rule: their
looks are not on a comparable Sharpe series.
Forward windows are not refused on their own looks in this version; ``forward_windows`` reports them (ADR 0040).

**Switched on 2026-11-24** (ADR 0040 accepted, #2933): ``registry.SPENT_WINDOW_RULE_FROM`` is the acceptance date and
``registry.gate_problems`` applies ``enforced``. ``BASELINE`` was rewritten with ``--baseline`` in that PR and pins each
toml's holdout window as of then: a baseline toml whose holdout changes loses the exemption. A malformed or repeated
baseline line raises (``baseline``): a bad edit stops every toml load, and with it the strategy trader's cycle (no
orders), rather than letting a live sleeve lose its exemption and be sold; tests/research/test_spent_windows.py
fails CI on such a line first.
"""
from __future__ import annotations

import argparse
import math
import subprocess
import tomllib
from datetime import date
from functools import lru_cache
from pathlib import Path

from lab import paths
from lab.research import registry
from lab.research.discovery import stats

ADR = 'ADR 0040'
BASELINE = paths.SPENT_WINDOWS_BASELINE
NO_HOLDOUT = ('', 'none')
KINDS = ('backtest', 'discovery')  # the kinds whose look is a Sharpe series on market data


def gate_bar() -> float:
    return float(registry.DEFAULT_PROMOTION['min_holdout_sharpe'])


def look_limit(years: float, bar: float | None = None) -> int:
    """The most looks a window of ``years`` takes before it is spent: the largest N with
    E[best of N zero-skill annual Sharpes] = expected_max_z(N) / sqrt(years) below ``bar`` (the gate's)."""
    if not (isinstance(years, (int, float)) and math.isfinite(years) and years > 0):
        raise ValueError(f'years must be a positive number, not {years!r}')
    bar = gate_bar() if bar is None else bar
    sigma = 1 / math.sqrt(years)
    n = 1
    while sigma * stats.expected_max_z(n + 1) < bar:
        n += 1
    return n


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def years_between(start: date, end: date) -> float:
    return max((end - start).days, 1) / 365.25


def shares(span: tuple[date, date], other: tuple[date, date]) -> bool:
    """True when ``other`` covers at least half of ``span``'s days: most of the span was seen by that look."""
    shared = (min(span[1], other[1]) - max(span[0], other[0])).days
    return shared > 0 and 2 * shared >= max((span[1] - span[0]).days, 1)


def _fingerprint(results_dir: Path, experiments_dir: Path) -> tuple:
    return tuple((p.name, p.stat().st_mtime_ns) for d in (results_dir, experiments_dir)
                 for p in sorted(d.glob('*.json' if d == results_dir else '*.toml')))


def _raw(experiments_dir: Path, name: str) -> dict:
    try:
        return tomllib.loads((experiments_dir / f'{name}.toml').read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def looks(results_dir: Path | None = None, experiments_dir: Path | None = None) -> list[dict]:
    """Every recorded look: experiment, count (1 + other-config re-looks), span, time, its toml's ``registered``."""
    results_dir = registry.RESULTS if results_dir is None else results_dir
    experiments_dir = registry.EXPERIMENTS if experiments_dir is None else experiments_dir
    return [dict(lk) for lk in _looks(results_dir, experiments_dir, _fingerprint(results_dir, experiments_dir))]


@lru_cache(maxsize=8)
def _looks(results_dir: Path, experiments_dir: Path, _key: tuple) -> tuple:
    from lab.research.studies import desk_reality_check as rc  # imports registry: load it lazily
    scored, _ = rc.load_looks(results_dir, experiments_dir)
    out = []
    for lk in scored:
        start, last = _day(lk['start']), _day(lk['equity'][-1][0])
        if start is None or last is None:
            continue
        out.append({'experiment': lk['experiment'], 'window': lk['window'], 'n': 1 + lk['extra_looks'],
                    'span': (start, max(last, start)), 'at': str(lk['holdout_at'] or ''),
                    'registered': _day(_raw(experiments_dir, lk['experiment']).get('registered') or '')})
    return tuple(out)


def count(span: tuple[date, date], recorded: list[dict]) -> int:
    return sum(lk['n'] for lk in recorded if shares(span, lk['span']))


def windows(results_dir: Path | None = None, experiments_dir: Path | None = None) -> list[dict]:
    """Every recorded holdout window with the looks sharing it, its years, look limit and whether it is spent."""
    recorded = looks(results_dir, experiments_dir)
    spans: dict[str, tuple[date, date]] = {}
    for lk in recorded:
        s = spans.get(lk['window'])
        spans[lk['window']] = lk['span'] if s is None else (min(s[0], lk['span'][0]), max(s[1], lk['span'][1]))
    out = []
    for key, span in sorted(spans.items()):
        n, years = count(span, recorded), years_between(*span)
        limit = look_limit(years)
        out.append({'window': key, 'start': str(span[0]), 'end': str(span[1]), 'looks': n, 'years': round(years, 3),
                    'limit': limit, 'spent': n > limit})
    return out


def forward_windows(experiments_dir: Path | None = None, today: date | None = None) -> list[dict]:
    """Pinned holdouts that end after ``today``: how many tomls share each (their pending looks) against its limit.
    Report-only (ADR 0040): this version refuses nothing on them."""
    experiments_dir = registry.EXPERIMENTS if experiments_dir is None else experiments_dir
    today = date.today() if today is None else today
    pinned = []
    for path in sorted(experiments_dir.glob('*.toml')):
        raw = _raw(experiments_dir, path.stem)
        h = raw.get('holdout') or []
        if raw.get('kind', 'backtest') not in KINDS or len(h) < 2:
            continue
        start, end = _day(h[0]), _day(h[1])
        if start and end and end > today:
            pinned.append((f'{h[0]}..{h[1]}', (start, end)))
    out = []
    for key, span in sorted(set(pinned)):
        n = sum(1 for _, other in pinned if shares(span, other))
        limit = look_limit(years_between(*span))
        out.append({'window': key, 'tomls': n, 'years': round(years_between(*span), 3), 'limit': limit,
                    'over': n > limit})
    return out


def window_key(holdout) -> str:
    return f"{holdout[0]}..{holdout[1] or 'open'}"


def baseline(path: Path | None = None) -> dict[str, str]:
    """{name: holdout window} of the tomls the rule leaves untouched; ValueError on a malformed or repeated line."""
    path = BASELINE if path is None else path
    out = {}
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if line.strip() and not line.startswith('#'):
            parts = line.split('\t')
            if len(parts) != 2 or parts[0] in out or any(p != p.strip() or not p for p in parts):
                raise ValueError(f'{path.name}:{number}: not one new name<TAB>holdout line: {line!r} ({ADR})')
            out[parts[0]] = parts[1]
    return out


_ADDED: dict[Path, tuple[str, date]] = {}  # found commits only (#3603)


def _added(path: Path) -> tuple[str, date] | None:
    """The commit that added ``path`` and its author date; None without git, in a shallow clone (its oldest commit is
    not the real first one) or when the file is not committed. Only a found commit is cached, so a toml committed
    after a first look in the same process gets its first-commit date and holdout pin (#3603)."""
    if path not in _ADDED:
        found = _git_added(path)
        if found is None:
            return None
        _ADDED[path] = found
    return _ADDED[path]


def _git_added(path: Path) -> tuple[str, date] | None:
    try:
        shallow = subprocess.run(['git', '-C', str(path.parent), 'rev-parse', '--is-shallow-repository'],
                                 capture_output=True, text=True, timeout=20)
        if shallow.returncode or shallow.stdout.strip() != 'false':
            return None
        added = subprocess.run(['git', '-C', str(path.parent), 'log', '--diff-filter=A', '--format=%H %as', '--',
                                path.name], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    rows = added.stdout.splitlines() if added.returncode == 0 else []
    sha, _, day = rows[-1].partition(' ') if rows else ('', '', '')
    return (sha, _day(day)) if sha and _day(day) else None


def first_commit(path: Path) -> date | None:
    """The author date of the commit that added ``path``; None where ``_added`` is."""
    added = _added(path)
    return added[1] if added else None


def first_holdout(path: Path) -> str | None:
    """The holdout window (``window_key``) in the commit that added ``path``, '' when that version has none; None
    where ``_added`` is."""
    added = _added(path)
    return None if added is None else _holdout_at(path, added[0])


@lru_cache(maxsize=512)
def _holdout_at(path: Path, sha: str) -> str | None:
    try:
        shown = subprocess.run(['git', '-C', str(path.parent), 'show', f'{sha}:./{path.name}'],
                               capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        h = tomllib.loads(shown.stdout).get('holdout') if shown.returncode == 0 else None
    except tomllib.TOMLDecodeError:
        h = None
    return window_key((h[0], h[1] if len(h) > 1 else None)) if isinstance(h, list) and h else ''


def check(exp, today: date | None = None, results_dir: Path | None = None, experiments_dir: Path | None = None,
          rule_from: str | None = None) -> list[str]:
    """What the rule says about ``exp`` whether or not it is switched on or the toml is in the baseline."""
    start = str(exp.holdout[0] or '').strip()
    if getattr(exp, 'kind', 'backtest') not in KINDS or start.lower() in NO_HOLDOUT:
        return []
    today = date.today() if today is None else today
    experiments_dir = registry.EXPERIMENTS if experiments_dir is None else experiments_dir
    floor = _day(rule_from) if rule_from else None
    first, end = _day(start), _day(exp.holdout[1]) if exp.holdout[1] else None
    registered = _day(getattr(exp, 'registered', '') or '')
    # ``today`` is this machine's date: a toml stamped just after local midnight east of UTC looks future-dated on a
    # UTC machine for up to that offset (two hours from +02:00), then clears itself.
    if registered is None or registered > today:
        return [f'registered = "YYYY-MM-DD" (the commit date, not in the future) is required of a new toml ({ADR})']
    if floor is not None and registered < floor:
        return [f'registered = {registered} is before the rule ({floor}): a toml outside the baseline is registered '
                f'after it ({ADR})']
    path = experiments_dir / f'{exp.name}.toml'
    committed = first_commit(path)
    if committed is not None and registered < committed:
        return [f'registered = {registered} is before the toml was first committed ({committed}) ({ADR})']
    pinned = first_holdout(path)
    if pinned is not None and pinned != window_key(exp.holdout):
        return [f'holdout {window_key(exp.holdout)} is not the one first committed ({pinned or "none"}): a changed '
                f'holdout is a new registration; register it under a new toml name ({ADR})']
    if first is None:
        return [f'holdout start {start!r} is not a date']
    if end is not None and first >= registered and (floor is None or first >= floor) and end > registered:
        return []  # forward: every holdout day comes after registration and after the rule
    recorded = looks(results_dir, experiments_dir)
    own = [lk['at'] for lk in recorded if lk['experiment'] == exp.name and lk['at']]
    prior = [lk for lk in recorded if lk['experiment'] != exp.name
             and (lk['registered'] is None or lk['registered'] <= registered)
             and (not own or (lk['at'] and lk['at'] < min(own)))]
    span = (first, max(min(end or today, today), first))  # the days already seen: a pinned future end adds none
    n, limit = count(span, prior), look_limit(years_between(*span))
    if n <= limit:
        return []
    return [f"holdout {window_key(exp.holdout)} shares a spent span ({n} prior looks by other experiments, limit "
            f"{limit} for {years_between(*span):.1f} years, {ADR}): register it under a new toml name with a forward "
            'holdout (a start on or after registered and the rule, a pinned end); this one may not change its holdout']


def enforced(exp, rule_from: str | None = None, base: dict[str, str] | None = None, **kw) -> list[str]:
    """``check`` once the owner has accepted ADR 0040 (``registry.SPENT_WINDOW_RULE_FROM`` set), for tomls outside
    the baseline, or whose holdout changed since it, only. A ``check`` that raises refuses that toml alone, so one new
    toml never stops every load (risk review of #3591); a malformed baseline still raises (``baseline``)."""
    rule_from = registry.SPENT_WINDOW_RULE_FROM if rule_from is None else rule_from
    if not rule_from:
        return []
    base = baseline() if base is None else base
    if base.get(exp.name) == window_key(exp.holdout):
        return []
    try:
        found = check(exp, rule_from=rule_from, **kw)
    except Exception as e:  # noqa: BLE001 - one new toml's failure refuses that toml only, never every load (#3591)
        return [f'spent-window rule could not be evaluated: {type(e).__name__}: {e} ({ADR})']
    if exp.name in base and found:
        found = [f'holdout changed since the baseline ({base[exp.name]}): a changed holdout is a new registration; '
                 'register it under a new toml name'] + found
    return found


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('names', nargs='*', help='experiment tomls to check against the rule')
    ap.add_argument('--baseline', action='store_true', help='rewrite the baseline with every committed toml')
    args = ap.parse_args(argv)
    if args.baseline:
        rows = [f"{n}\t{window_key(registry.Experiment.load(n).holdout)}" for n in registry.list_experiments()]
        BASELINE.write_text(f'# Tomls the spent-window rule ({ADR}) leaves untouched, with the holdout each had when '
                            'it was switched on (name<TAB>holdout).\n' + '\n'.join(rows) + '\n', encoding='utf-8')
        print(f'{BASELINE}: {len(rows)} tomls')
        return
    on = registry.SPENT_WINDOW_RULE_FROM
    state = f'enforced from {on}' if on else 'Proposed: report-only'
    print(f'{ADR} ({state}); gate holdout Sharpe bar {gate_bar()}; limit = largest N with '
          'expected_max_z(N)/sqrt(years) < bar; a look counts when it covers half the span')
    print(f"{'recorded window':<26}{'looks':>6}{'years':>7}{'limit':>6}  spent")
    for w in windows():
        print(f"{w['window']:<26}{w['looks']:>6}{w['years']:>7.2f}{w['limit']:>6}  {'SPENT' if w['spent'] else '-'}")
    print(f"{'forward window':<26}{'tomls':>6}{'years':>7}{'limit':>6}  over (report-only)")
    for w in forward_windows():
        print(f"{w['window']:<26}{w['tomls']:>6}{w['years']:>7.2f}{w['limit']:>6}  {'OVER' if w['over'] else '-'}")
    base = baseline()
    for name in args.names:
        exp = registry.Experiment.load(name)
        if base.get(name) == window_key(exp.holdout):
            print(f'{name}: untouched (baseline)')
            continue
        print(f"{name}: {'; '.join(check(exp, rule_from=on)) or 'clear'}")


if __name__ == '__main__':
    main()
