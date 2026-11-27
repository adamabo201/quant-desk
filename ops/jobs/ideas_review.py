"""Scored shadow AI ideas by prompt version (issue #2523): did the last prompt change help before the next one is made?

Reads the shadow files alone (``lab.analyst.shadow_ideas.read``: ``shadow_ideas.jsonl`` and its scores) and makes no
model call. Each idea carries the ``prompt_version`` of the call that wrote it (#2483); ideas written before that group
under ``unrecorded``. Per version: the date range it wrote ideas, the approved ideas scored (n, wins, mean return after
costs, mean against SPY) as ``shadow_ideas.summary`` counts them, the vetoed ideas scored and the ideas still open. A
version with fewer than ``MIN_SCORED`` scored approved ideas is flagged too few to judge.

CLI: ``python -m ops.jobs.ideas_review [--state-dir DIR] [--json]``; the default state dir is the live one.
"""
from __future__ import annotations

import argparse
import json
import sys

from lab.analyst import shadow_ideas

MIN_SCORED = 20
UNRECORDED = 'unrecorded'


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 3) if xs else None


def _nums(rows: list[dict], key: str) -> list[float]:
    return [r[key] for r in rows if isinstance(r.get(key), (int, float))]


def by_prompt_version(state_dir=None) -> list[dict]:
    """One row per prompt version, oldest first by its first idea."""
    ideas, scores = shadow_ideas.read(state_dir)
    groups: dict[str, list[dict]] = {}
    for idea in ideas:
        groups.setdefault(idea.get('prompt_version') or UNRECORDED, []).append(idea)
    out = []
    for version, rows in groups.items():
        dates = sorted(str(i.get('decided_at') or '')[:10] for i in rows if i.get('decided_at'))
        approved = [scores[i.get('id')] for i in rows if i.get('id') in scores and i.get('verdict') == 'approve']
        vetoed = [scores[i.get('id')] for i in rows if i.get('id') in scores and i.get('verdict') != 'approve']
        returns = _nums(approved, 'return_pct')
        out.append({'prompt_version': version, 'first': dates[0] if dates else None, 'last': dates[-1] if dates else None,
                    'ideas': len(rows), 'open': sum(i.get('id') not in scores for i in rows),
                    'scored': len(approved), 'wins': sum(r > 0 for r in returns), 'mean_return_pct': _mean(returns),
                    'mean_excess_pct': _mean(_nums(approved, 'excess_pct')), 'vetoed_scored': len(vetoed),
                    'too_few': len(approved) < MIN_SCORED})
    return sorted(out, key=lambda r: (r['first'] or '', r['prompt_version']))


def format_table(rows: list[dict]) -> str:
    def num(x):
        return '-' if x is None else f'{x:+.2f}%'
    lines = ['| prompt version | ran | ideas | open | scored | wins | mean after costs | mean vs SPY | vetoed scored | judge |',
             '|---|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        lines.append(f"| {r['prompt_version']} | {r['first'] or '-'} to {r['last'] or '-'} | {r['ideas']} | {r['open']} | "
                     f"{r['scored']} | {r['wins']} | {num(r['mean_return_pct'])} | {num(r['mean_excess_pct'])} | "
                     f"{r['vetoed_scored']} | {f'too few (<{MIN_SCORED})' if r['too_few'] else 'yes'} |")
    if not rows:
        lines.append('| no shadow ideas | - | 0 | 0 | 0 | 0 | - | - | 0 | - |')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--state-dir', default=None, help='the state dir holding shadow_ideas.jsonl (default: the live one)')
    ap.add_argument('--json', action='store_true', help='emit raw JSON instead of markdown')
    a = ap.parse_args(argv)
    rows = by_prompt_version(a.state_dir)
    print(json.dumps(rows, indent=2) if a.json else format_table(rows))
    return 0


if __name__ == '__main__':
    sys.exit(main())
