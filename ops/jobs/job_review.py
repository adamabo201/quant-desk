"""Score what the in-service AI jobs actually produce (issue #1804): right, wrong, sourced, stale.

Reads ``job_runs`` from ``desk.sqlite`` over a lookback window (default 7 days) for the AI routines
(``desk_brief``, ``desk_ideas``, ``forecaster``, ``desk_analyst``, ``coordination``) and scores their outputs
deterministically without making any model call:

- ``right``: runs that passed validation and acted (``status == 'acted'`` or ``status == 'checked'``, or an ``llm``
  run whose trailing action line shows stored/recorded/posted output).
- ``wrong``: runs whose model output was refused by schema, source-citation, number-grounding or inbox validation
  (``status == 'rejected'`` or ``answer refused:`` / ``store refused:`` in ``output``), plus individual ideas refused.
- ``sourced``: among ``llm`` runs with JSON output, the share of items (brief points, shadow ideas, forecast new events)
  that carry explicit source citations (``refs`` or ``sources``) and pass number grounding.
- ``stale``: whether the time since the job's last healthy run (``acted``, ``checked`` or ``idle``) exceeds its
  expected cadence SLA (``SLA_HOURS``).

A second section is E8 (``calibration``): between looks counts only (tickers, families, versions, events still
needed); on or after a look, its result with the look's cutoff (``lab.predmarkets.calibration.versus_market``).

CLI: ``python -m ops.jobs.job_review [--days 7] [--db path/to/desk.sqlite] [--forecasts copy.json] [--json]``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ops.jobs import common

JOBS = ('desk_brief', 'desk_ideas', 'forecaster', 'desk_analyst', 'coordination')
SLA_HOURS = {
    'desk_brief': 18.0,
    'desk_ideas': 72.0,     # weekday slot; 72h covers the weekend gap
    'forecaster': 12.0,
    'desk_analyst': 24.0,
    'coordination': 30.0,
}
_REFUSED_IDEAS_RE = re.compile(r'recorded\s+(\d+)\s+shadow idea\(s\),\s+\d+\s+already open,\s+(\d+)\s+refused')


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _citation_stats(job: str, output: str | None) -> tuple[int, int]:
    """Return ``(cited_items, total_items)`` extracted from an ``llm`` run's JSON payload."""
    data = common.extract_json(output or '')
    if not isinstance(data, dict):
        return 0, 0
    if job == 'desk_brief':
        pts = [p for p in (data.get('points') or []) if isinstance(p, dict)]
        cited = sum(1 for p in pts if isinstance(p.get('refs'), list) and len(p['refs']) > 0)
        return cited, len(pts)
    if job == 'desk_ideas':
        ideas = [i for i in (data.get('ideas') or []) if isinstance(i, dict)]
        cited = sum(1 for i in ideas if isinstance(i.get('refs'), list) and len(i['refs']) > 0)
        return cited, len(ideas)
    if job == 'forecaster':
        events = [e for e in (data.get('new_events') or []) if isinstance(e, dict)]
        changes = [c for c in (data.get('changes') or []) if isinstance(c, dict)]
        cited_ev = sum(1 for e in events if isinstance(e.get('sources'), list) and len(e['sources']) > 0)
        cited_ch = sum(1 for c in changes if str(c.get('reason') or '').strip())
        return cited_ev + cited_ch, len(events) + len(changes)
    if job == 'desk_analyst':
        notes = [n for n in (data.get('notes') or []) if isinstance(n, dict)]
        cited = sum(1 for n in notes if str(n.get('check') or '').strip() and str(n.get('note') or '').strip())
        return cited, len(notes)
    return 0, 0


def score_jobs(db: Path | None = None, now: datetime | None = None, days: int = 7) -> dict:
    """Compute the deterministic scorecard across ``JOBS`` over the last ``days`` days."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=max(days, 1))).isoformat(timespec='seconds')
    con = common.connect(db)
    try:
        rows = [dict(r) for r in con.execute(
            'SELECT * FROM job_runs WHERE started_at >= ? ORDER BY id ASC', (cutoff,)
        )]
        latest_all = {
            r['job']: r['last_at']
            for r in con.execute(
                "SELECT job, MAX(started_at) AS last_at FROM job_runs "
                "WHERE status IN ('acted', 'checked', 'idle') GROUP BY job"
            )
        }
    finally:
        con.close()

    by_job: dict[str, dict] = {}
    for job in JOBS:
        jrows = [r for r in rows if r.get('job') == job]
        llm_rows = [r for r in jrows if r.get('status') == 'llm']
        acted_rows = [r for r in jrows if r.get('status') in ('acted', 'checked')]
        rejected_rows = [r for r in jrows if r.get('status') == 'rejected']
        error_rows = [r for r in jrows if str(r.get('status') or '').endswith('error') or r.get('status') in ('budget_skip', 'no_llm')]

        right = len(acted_rows)
        wrong = len(rejected_rows)
        refused_items = 0
        cited_items, total_items = 0, 0

        for r in jrows:
            out = str(r.get('output') or '')
            m = _REFUSED_IDEAS_RE.search(out)
            if m:
                refused_items += int(m.group(2))

        for r in llm_rows:
            c, t = _citation_stats(job, r.get('output'))
            cited_items += c
            total_items += t

        last_at_str = latest_all.get(job)
        last_dt = _parse_iso(last_at_str)
        age_hours = round((now - last_dt).total_seconds() / 3600.0, 2) if last_dt else None
        sla = SLA_HOURS.get(job, 24.0)
        stale = True if age_hours is None else (age_hours > sla)

        by_job[job] = {
            'runs': len(jrows),
            'llm_calls': len(llm_rows),
            'right': right,
            'wrong': wrong,
            'refused_items': refused_items,
            'errors': len(error_rows),
            'sourced_items': cited_items,
            'total_items': total_items,
            'sourced_ratio': round(cited_items / total_items, 3) if total_items > 0 else None,
            'last_healthy_at': last_at_str,
            'age_hours': age_hours,
            'sla_hours': sla,
            'stale': stale,
            'cost_usd': round(sum(float(r.get('cost_usd') or 0.0) for r in jrows), 4),
            'tokens_in': sum(int(r.get('tokens_in') or 0) for r in jrows),
            'tokens_out': sum(int(r.get('tokens_out') or 0) for r in jrows),
        }

    return {
        'at': common.iso_z(now),
        'window_days': days,
        'jobs': by_job,
        'totals': {
            'llm_calls': sum(v['llm_calls'] for v in by_job.values()),
            'right': sum(v['right'] for v in by_job.values()),
            'wrong': sum(v['wrong'] for v in by_job.values()),
            'stale_jobs': [k for k, v in by_job.items() if v['stale']],
            'cost_usd': round(sum(v['cost_usd'] for v in by_job.values()), 4),
        },
    }


def format_table(report: dict) -> str:
    """Render a compact markdown table for terminal and audit output."""
    lines = [
        f"# AI Job Output Scorecard ({report['window_days']}d window at {report['at']})",
        '',
        '| Job | Runs | LLM Calls | Right | Wrong (Refused) | Sourced | Age (h) | Stale | Spend ($) |',
        '|---|---:|---:|---:|---:|---:|---:|:---:|---:|',
    ]
    for job, s in report['jobs'].items():
        sourced = f"{s['sourced_items']}/{s['total_items']}" if s['total_items'] else '—'
        wrong_str = f"{s['wrong']}" + (f" (+{s['refused_items']} items)" if s['refused_items'] else '')
        age_str = f"{s['age_hours']:.1f}h" if s['age_hours'] is not None else 'never'
        stale_str = 'YES' if s['stale'] else 'no'
        lines.append(
            f"| `{job}` | {s['runs']} | {s['llm_calls']} | {s['right']} | {wrong_str} | "
            f"{sourced} | {age_str} | {stale_str} | ${s['cost_usd']:.4f} |"
        )
    tot = report['totals']
    lines.append('')
    lines.append(
        f"Totals: {tot['llm_calls']} LLM call(s), {tot['right']} right, {tot['wrong']} wrong, "
        f"stale={tot['stale_jobs'] or 'none'}, spend=${tot['cost_usd']:.4f}."
    )
    return '\n'.join(lines)


def calibration(forecasts: list[dict], today: str) -> dict:
    """E8 (lab/research/studies/ai_calibration_preregistration.md). Between looks: counts only (``running``). On or
    after a look: that look's result over tickers settled before its date (``look``); the last look passed is shown.
    ``development``: outcomes before the window, never scored; ``retired_open``: retired markets still tracked."""
    from lab.predmarkets import calibration as cal
    rows = [f for f in forecasts or [] if isinstance(f, dict)]
    start = cal.window_start(rows)
    done = [d for d in cal.E8_LOOKS if d <= today]
    out = {'window_start': start, 'next_look': next((d for d in cal.E8_LOOKS if d > today), None),
           'running': cal.counts(cal.in_window(rows, start, None)) if start else None, 'look': None,
           'development': len([f for f in rows if f.get('outcome') is not None
                               and (start is None or str(f.get('settled_at') or '')[:10] < start)]),
           'retired_open': len([f for f in rows if f.get('status') == 'retired' and f.get('history')
                                and f.get('outcome') is None])}
    if start and done:
        out['look'] = {'date': done[-1], **cal.versus_market(cal.in_window(rows, start, done[-1]))}
    return out


def format_calibration(c: dict) -> str:
    fmt = lambda x: '—' if x is None else f'{x:+.4f}'  # noqa: E731
    lines = ['## AI calibration against the market (E8)', '']
    r = c['running']
    if r is None:
        lines.append('Window not open: no forecast has a history yet (the forecaster seeds it on its next run).')
    else:
        needed = ', '.join(f"{k}: {v} ({r['still_needed'][k]} to go)" for k, v in r['needed'].items())
        lines += [f"Window from {c['window_start']}, counts only between looks: {r['n']} tickers settled in "
                  f"{r['clusters']} families; prompt versions (trials) {len(r['versions'])}; duplicates "
                  f"{r['duplicates']}; no history {r['no_history']}; retired, still tracked {c['retired_open']}.",
                  f"Events needed for 80% power at the planning bounds (SD {r['planning_sd']}): {needed}."]
    lk = c['look']
    if lk:
        ci = f"[{fmt(lk['ci'][0])}, {fmt(lk['ci'][1])}]" if lk.get('ci') else '—'
        lines.append(f"Look {lk['date']} (settled before it): {lk['n']} tickers in {lk['clusters']} families; Brier AI "
                     f"minus market {fmt(lk['mean'])}, 95% {ci} (family bootstrap; below 0 beats the market); skill "
                     f"score {fmt(lk['skill'])}; verdict {lk['verdict']}.")
    lines.append(f"Next look {c['next_look'] or 'none (final look passed)'}; outcomes outside the window, never "
                 f"scored: {c['development']}.")
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--days', type=int, default=7, help='lookback window in days (default: 7)')
    ap.add_argument('--db', type=Path, default=None, help='path to desk.sqlite')
    ap.add_argument('--json', action='store_true', help='emit raw JSON instead of markdown')
    ap.add_argument('--forecasts', type=Path, default=None,
                    help='a saved GET /api/forecasts answer (default: the copy this checkout serves)')
    a = ap.parse_args(argv)
    rep = score_jobs(db=a.db, days=a.days)
    from ops.jobs import forecaster
    doc = forecaster.load(str(a.forecasts) if a.forecasts else None, with_market=False)
    rep['calibration'] = calibration(doc.get('forecasts') or [], rep['at'][:10])
    from lab.research.studies import ai_blend  # #2983: its shadow record is this section (counts only before its look)
    rep['blend'] = ai_blend.current(doc.get('forecasts') or [], rep['at'][:10])
    print(json.dumps(rep, indent=2) if a.json else format_table(rep) + '\n\n' + format_calibration(rep['calibration'])
          + '\n\n' + ai_blend.summary(rep['blend']))
    return 0


if __name__ == '__main__':
    sys.exit(main())

