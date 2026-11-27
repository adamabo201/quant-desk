"""Structured, evidence-linked retros of the AI analyst's vetoes (#122 plan step 3, SYNC-20260926-C22). Measurement only.

A retro is generated only from recorded data (``lab.analyst.vetoes``' records and scores, and the AI book's fill-priced closed
ideas for comparison) and appended to ``retros.jsonl`` in the live state dir, one per subject and ISO week, never
rewritten. Record, ``schema: 1``::

    {schema, retro_id, subject, period, observation,
     sample: {n, window: {start, end}, recorded, n_ideas, n_dates, non_overlapping_windows, n_independent_windows,
             legacy_excluded},
     statistics, comparison: {measurement, drives_verdict, note, taken, vetoed},
     proposal, gate, expected_improvement, verdict: keep|revert|insufficient, evidence: [{kind, id}], evidence_total,
     min_n, min_windows, inference, created_at, code_commit, basis}

* ``subject`` is ``analyst_veto``: does the analyst's own risk-check veto avoid losers? The sample is every analyst veto
  decided up to the period's end and scored before the retro was written (cumulative since recording began: a week
  alone is too few).
* ``verdict`` follows from the recorded numbers only. Fewer than ``MIN_N`` scored vetoes, or fewer than
  ``MIN_WINDOWS`` non-overlapping 5-session windows among their effective sessions (on the exchange calendar,
  ``lab.analyst.vetoes.effective_session``), or a session count the calendar cannot give (``clustered.status``
  ``unavailable``: outside the NYSE calendar's covered years, NYSE and crypto ideas mixed (``lab.analyst.vetoes.MIXED_CALENDARS``),
  or crypto scores that are all legacy, ``lab.analyst.vetoes.CRYPTO_LEGACY``),
  is ``insufficient`` with the reason, whatever they show (#249: twenty ideas from two dates are
  two draws of the market, not twenty). ``sample.n_independent_windows`` is a kept alias of
  ``non_overlapping_windows``: windows that share no close are not thereby independent. With both, ``keep``
  when the date-clustered, overlap-aware 95% interval (``statistics.clustered``, ``lab.analyst.vetoes.clustered``) of the
  vetoed ideas' hypothetical net return is below zero (they would have lost: the veto saved money), ``revert`` when it
  is above zero, else ``insufficient``. ``inference`` names the interval the verdict read (``date_clustered_hac``);
  the per-idea intervals (``statistics.mean_return_ci95``, ``comparison``) are descriptive (``descriptive_iid``).
  Retros written before #249 carry no ``inference`` and read the per-idea interval; they are kept as written.
* ``MIN_WINDOWS = 8``: the HAC standard error needs several non-overlapping blocks to be estimated at all (with fewer
  its small-sample bias is large and the t critical value blows up: 2.36 at 7 df, 2.78 at 4), and 8 windows of 5
  sessions are at least 40 sessions (about two months), enough to span more than one monthly macro cycle (CPI,
  FOMC, payrolls) rather than a single regime.
* Unverified score clocks are in no statistic, no sample count and no evidence list: ``sample.legacy_excluded``
  counts them and ``statistics.legacy`` shows them apart. Current-clock and derived clock-equivalent NYSE carries
  are counted separately; each new evidence link carries its provenance. Historical retros stay as written.
* ``comparison`` is not like for like (#260): taken ideas are priced at their broker fills, vetoed ideas close to close
  from the reference price. It is labelled ``measurement: 'different'`` (each side names its own ``measurement``),
  ``drives_verdict: false``, and nothing in the verdict or ``expected_improvement`` reads it. Retros written before
  #260 carry no label; they compared the same two measurements.
* ``expected_improvement`` is what the veto saved per vetoed idea (minus that mean, percent of notional, with its
  descriptive interval, and the per-date mean with its clustered interval), ``modelled, hypothetical``; null while
  the sample (ideas or windows) is too small.
* The retro only records a proposal. Any change (dropping or loosening the veto) goes through the research gate as a
  new ``lab/experiments`` file; nothing here changes a rule, a size or an allocation.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.analyst import vetoes

SCHEMA = 1
FILE = 'retros.jsonl'
RETROS_PATH = FILE
MIN_N = 20
MIN_WINDOWS = 8  # non-overlapping 5-session windows a keep/revert verdict needs besides MIN_N ideas (#249; see above)
SUBJECTS = ('analyst_veto',)
VERDICTS = ('keep', 'revert', 'insufficient')
MAX_EVIDENCE = 60  # the evidence API serves lists of at most 60 (``evidence._plain``); evidence_total counts all
COMPARISON_NOTE = ('taken ideas are priced at their broker fills and vetoed ideas close to close from the reference '
                   'price: a different measurement, shown for context, never used for keep/revert')
GATE = 'a proposed change is a new lab/experiments file through the research gate; this retro records it and changes nothing'


def period_of(t: datetime) -> tuple[str, datetime, datetime]:
    """(``YYYY-Www``, start, end) of the ISO week containing ``t`` (UTC, Monday 00:00 to the next Monday)."""
    t = t.astimezone(timezone.utc)
    start = datetime(t.year, t.month, t.day, tzinfo=timezone.utc) - timedelta(days=t.weekday())
    y, w, _ = start.isocalendar()
    return f'{y}-W{w:02d}', start, start + timedelta(days=7)


def retro_id(subject: str, period: str) -> str:
    return f'rt-{subject}-{period}'


def _pct(x) -> str:
    return 'n/a' if x is None else f'{x:+.2f}%'


def _ci(ci, pct=True) -> str:
    if not ci:
        return 'no interval'
    return f'[{_pct(ci[0])}, {_pct(ci[1])}]' if pct else f'[{ci[0]:.0%}, {ci[1]:.0%}]'


def build(state: dict, book: dict | None, period: str, start: datetime, end: datetime, now: datetime,
          subject: str = 'analyst_veto') -> dict:
    """The retro of ``subject`` for the period ending ``end``, from the veto ``state`` (``vetoes.read``) and the AI
    book (``journal['ai_ideas']``) as recorded at ``now``."""
    assert subject in SUBJECTS
    recs = [r for r in state['vetoes'].values() if r.get('reason_code') == 'analyst_veto'
            and vetoes._when(r.get('decided_at')) and vetoes._when(r['decided_at']) < end]
    def known_by_now(s):  # a score counts only when its own time parses and is not after the retro's
        t = vetoes._when(s.get('scored_at'))
        return t is not None and t <= now
    scores = [state['scores'][r['veto_id']] for r in recs if r['veto_id'] in state['scores'] and known_by_now(state['scores'][r['veto_id']])]
    by_id = {r['veto_id']: r for r in recs}
    scored_ids = {s['veto_id'] for s in scores if s.get('status') == 'scored' and not vetoes.is_legacy(by_id.get(s['veto_id']), s)}
    st = vetoes.stats(scores, by_id)
    n, cl = st['n'], st['clustered']
    windows = cl['non_overlapping_windows']  # None when the calendar cannot count the sessions
    first = min((r['decided_at'] for r in recs), default=None)
    window = {'start': first or state.get('started'), 'end': end.isoformat(timespec='seconds')}
    closed = [c for c in ((book or {}).get('closed') or []) if isinstance(c, dict) and c.get('status') == 'closed'
              and vetoes._num(c.get('return_pct')) is not None and vetoes._when(c.get('exited_at'))
              and vetoes._when(c['exited_at']) < end and (not first or vetoes._when(c['exited_at']) >= vetoes._when(first))]
    taken = vetoes.mean_ci([float(c['return_pct']) for c in closed])
    comparison = {'measurement': 'different', 'drives_verdict': False, 'note': COMPARISON_NOTE,
                  'taken': {'n': len(closed), 'mean_return_pct': taken['mean'], 'mean_return_ci95': taken['ci95'],
                            'inference': vetoes.DESCRIPTIVE, 'measurement': 'fills',
                            'basis': 'broker-confirmed fills, net of stressed costs (the AI book, #137)'},
                  'vetoed': {'n': n, 'mean_return_pct': st['mean_return_pct'], 'mean_return_ci95': st['mean_return_ci95'],
                             'inference': vetoes.DESCRIPTIVE, 'clustered_mean_return_ci95': cl['mean_return_ci95'],
                             'measurement': 'close_to_close', 'basis': vetoes.BASIS}}
    ci, iid = cl['mean_return_ci95'], st['mean_return_ci95']
    enough = n >= MIN_N and windows is not None and windows >= MIN_WINDOWS
    if n < MIN_N:
        verdict, why = 'insufficient', f'{n} scored analyst vetoes, fewer than the {MIN_N} a verdict needs'
    elif windows is None:
        verdict, why = 'insufficient', f"date-clustered inference unavailable: {cl['reason']}"
    elif windows < MIN_WINDOWS:
        verdict, why = 'insufficient', (f'{windows} non-overlapping {vetoes.HORIZON_SESSIONS}-session windows among '
                                        f"{cl['n_dates']} effective sessions, fewer than the {MIN_WINDOWS} a verdict needs")
    elif ci and ci[1] < 0:
        verdict, why = 'keep', 'the date-clustered interval of the vetoed ideas’ hypothetical net return is below zero'
    elif ci and ci[0] > 0:
        verdict, why = 'revert', 'the date-clustered interval of the vetoed ideas’ hypothetical net return is above zero'
    else:
        verdict, why = 'insufficient', 'the date-clustered interval of the vetoed ideas’ hypothetical net return includes zero'
    proposal = {'keep': 'No change: keep the analyst’s risk-check veto.',
                'revert': 'Test dropping or loosening the analyst’s risk-check veto as a new experiment.',
                'insufficient': 'No change proposed: keep recording and scoring vetoes.'}[verdict]
    improvement = None
    if enough and st['mean_return_pct'] is not None:
        improvement = {'saved_per_vetoed_idea_pct': round(-st['mean_return_pct'], 3),
                       'ci95': [round(-iid[1], 3), round(-iid[0], 3)] if iid else None, 'inference': vetoes.DESCRIPTIVE,
                       'saved_per_date_pct': round(-cl['mean_return_pct'], 3) if cl['mean_return_pct'] is not None else None,
                       'ci95_clustered': [round(-ci[1], 3), round(-ci[0], 3)] if ci else None,
                       'meaning': 'net return per vetoed idea the veto avoided (positive: the veto saved money)',
                       'basis': vetoes.BASIS}
    hit = 'n/a' if st['hit_rate'] is None else f"{st['hit_rate']:.0%}"
    observation = (f"{len(recs)} analyst vetoes recorded up to {end:%Y-%m-%d}, {n} scored over {vetoes.HORIZON_SESSIONS} sessions "
                   f"on {'unknown' if cl['n_dates'] is None else cl['n_dates']} effective sessions ({'unknown' if windows is None else windows} non-overlapping windows): "
                   f"{st['lost']} would have lost net of stressed costs (hit rate {hit} {_ci(st['hit_rate_ci95'], pct=False)}, "
                   f"per idea, descriptive); mean hypothetical net return {_pct(st['mean_return_pct'])} "
                   f"{_ci(iid)} per idea, descriptive; per-date mean {_pct(cl['mean_return_pct'])} {_ci(ci)} date-clustered. "
                   f"Taken ideas closed in the window: {len(closed)}, mean {_pct(taken['mean'])} (fills: a different "
                   f"measurement, not used for the verdict). "
                   + (f"{st['legacy']['n']} legacy scores excluded. " if st['legacy']['n'] else '')
                   + (f"{st['carried']['n']} NYSE scores carried by clock equivalence only, not path validation. "
                      if st['carried']['n'] else '')
                   + f"Verdict {verdict}: {why}.")
    evidence = [{'kind': 'veto', 'id': r['veto_id'],
                 'score_provenance': vetoes.score_provenance(r, state['scores'][r['veto_id']])}
                for r in sorted(recs, key=lambda r: r['decided_at']) if r['veto_id'] in scored_ids]
    evidence += [{'kind': 'ai_idea', 'id': str(c.get('id') or c.get('key'))} for c in closed]
    return {'schema': SCHEMA, 'retro_id': retro_id(subject, period), 'subject': subject, 'period': period,
            'observation': observation,
            'sample': {'n': n, 'window': window, 'recorded': len(recs), 'n_ideas': cl['n_ideas'], 'n_dates': cl['n_dates'],
                       'non_overlapping_windows': windows, 'n_independent_windows': windows,
                       'legacy_excluded': st['legacy']['n'], 'current': st['current']['n'], 'carried': st['carried']['n']},
            'statistics': st, 'comparison': comparison, 'proposal': proposal, 'gate': GATE,
            'expected_improvement': improvement, 'verdict': verdict, 'evidence': evidence[:MAX_EVIDENCE],
            'evidence_total': len(evidence), 'min_n': MIN_N, 'min_windows': MIN_WINDOWS, 'inference': vetoes.CLUSTERED,
            'created_at': now.isoformat(timespec='seconds'),
            'code_commit': vetoes._commit(), 'basis': vetoes.BASIS}


def _read_rows(state_dir: Path | str, filename: str = FILE, stream: str = 'retros') -> list[dict]:
    """Read retros records from desk.sqlite (stream = 'retros' ORDER BY id ASC), overlaid with
    unimported lines from retros.jsonl, deduplicating so identical lines are not double-counted while
    preserving order."""
    p = Path(state_dir)
    dir_path = p.parent if (p.is_file() or p.name.endswith('.jsonl')) else p
    file_path = p if (p.is_file() or p.name.endswith('.jsonl')) else dir_path / filename
    rows: list[dict] = []
    seen: set[str] = set()

    db_path = dir_path / 'desk.sqlite'
    if db_path.exists():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute("SELECT body FROM records WHERE stream = ? ORDER BY id ASC", (stream,))
                for (body,) in cur:
                    stripped = body.strip()
                    if not stripped or stripped in seen:
                        continue
                    seen.add(stripped)
                    try:
                        r = json.loads(body)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    if file_path.exists():
        try:
            for line in file_path.read_text(encoding='utf-8').splitlines():
                stripped = line.strip()
                if not stripped or stripped in seen:
                    continue
                seen.add(stripped)
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
        except (OSError, UnicodeDecodeError):
            pass

    return rows


def read(state_dir: Path | str) -> dict[str, dict]:
    """{retro_id: retro} in chronological order (desk.sqlite overlaid with retros.jsonl),
    the first line per id (a retro is never rewritten)."""
    out: dict[str, dict] = {}
    for r in _read_rows(state_dir, FILE, 'retros'):
        if isinstance(r, dict) and r.get('schema') == SCHEMA and isinstance(r.get('retro_id'), str):
            out.setdefault(r['retro_id'], r)
    return out


def write_due(state_dir: Path, book: dict | None, now: datetime | None = None) -> dict | None:
    """Append the retro of the last completed ISO week when there is none yet and recording had started by then.
    Returns the retro written, or None. Earlier weeks are never back-filled."""
    now = now or datetime.now(timezone.utc)
    period, start, end = period_of(now - timedelta(days=7))
    state = vetoes.read(state_dir)
    started = vetoes._when(state.get('started'))
    if started is None or started >= end:
        return None
    rid = retro_id('analyst_veto', period)
    if rid in read(state_dir):
        return None
    retro = build(state, book, period, start, end, now)
    vetoes._append(Path(state_dir) / FILE, [retro])
    return retro
