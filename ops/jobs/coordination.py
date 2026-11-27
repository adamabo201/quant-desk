"""Coordination job (docs/routines/coordination.md): writes the Live Control Tower, deterministic first.

Vendor-agnostic (Dynamic PR-Lease Protocol, docs/process/work-as-code.md). Lease overlap, red CI and PRs that close no
issue are ``ops/github/board.py`` and the ``triage`` skill's (simplify step 10); this job keeps only what feeds the
tower. From GitHub's REST API (``github.py``):
- ``money_path:#<n>``: an open PR touches a money path (``ops/review_gates.py`` MONEY_PATHS): it needs a risk verdict;
- ``develop_behind_main``: ``main`` has commits ``develop`` lacks (a back-merge is owed);
- ``new_comment``: a comment on #1522 newer than the last session update (``### Session update`` or the older
  ``### Claude update``) that is not one.
Nothing fired -> a 0-token row. Every check but ``new_comment`` is acted on without a model: ``anomalies`` rows and,
with ``--apply`` (or in the scheduler), the Live Control Tower (#1220's body, edited in place). Only ``new_comment``
makes the one capped call, which summarises those comments into the tower's Notes. It posts no comment, merges,
pushes or reviews nothing and never touches another session's branch.

CLI: ``python -m ops.jobs.coordination [--input state.json] [--apply]``.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ops.jobs import common, control_tower, github

JOB = 'coordination'
ISSUE = 1522
MARKERS = ('### Session update', '### Claude update')
SYSTEM = ('You keep parallel coding sessions on one repo in step. Summarise the new comments in at most 8 plain lines: '
          'what each asks for and who must act. No secrets.')

sys.path.insert(0, str(common.ROOT / 'ops'))
from review_gates import MONEY_PATHS  # noqa: E402


def is_money(path: str) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in MONEY_PATHS)


def is_update(body: str | None) -> bool:
    return any(m in (body or '') for m in MARKERS)


def new_comments(comments: list[dict]) -> list[dict]:
    since = max((c['created_at'] for c in comments if is_update(c.get('body'))), default='')
    return [c for c in comments if c['created_at'] > since and not is_update(c.get('body'))]


def triggers(inputs: dict) -> list[str]:
    fired = [f"money_path:#{p['number']}" for p in inputs.get('open_prs', [])
             if any(is_money(f) for f in p.get('files', []))]
    if (inputs.get('develop_behind_main') or 0) > 0:
        fired.append('develop_behind_main')
    if new_comments(inputs.get('comments', [])):
        fired.append('new_comment')
    return fired


def prompt(inputs: dict, fired: list[str]) -> str:
    new = [c['body'][:600] for c in new_comments(inputs.get('comments', []))]
    return f'New comments on #{ISSUE} since the last session update:\n' + json.dumps(new, indent=1)


def load() -> dict:
    comments = [{'created_at': c['created_at'], 'body': c.get('body') or ''}
                for c in github.call(f'repos/{{repo}}/issues/{ISSUE}/comments?per_page=100')]
    behind = github.call('repos/{repo}/compare/develop...main').get('ahead_by', 0)
    return {'open_prs': github.open_prs(), 'comments': comments, 'develop_behind_main': behind}


def run(now: datetime | None = None, db: Path | None = None, inputs: dict | None = None, apply: bool = True,
        cfg: common.LLMConfig | None = None, llm: common.OneCall | None = None) -> common.Result:
    now = now or datetime.now(timezone.utc)
    try:
        inputs = inputs if inputs is not None else load()
    except Exception as e:
        return common.log_event(JOB, 'load_error', e, db, now)
    res = common.run_job(JOB, inputs, triggers, prompt, SYSTEM, db=db, cfg=cfg, llm=llm, now=now,
                         needs_llm=lambda fired: 'new_comment' in fired)
    checks = [f for f in res.fired if f != 'new_comment']
    new = [f for f in checks if f not in common.seen_recently(JOB, checks, now, db)]
    common.record_anomalies(JOB, new, {}, now, db)
    if apply:
        try:
            notes = res.output if res.status == 'llm' else None
            common.log_event(JOB, 'acted', f'#1220 {control_tower.update(db, apply=True, notes=notes, now=now)}',
                             db, now)
        except Exception as e:
            common.log_event(JOB, 'act_error', e, db, now)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--input', help='a saved state instead of the GitHub API')
    ap.add_argument('--apply', action='store_true', help=f'rewrite the Live Control Tower (#{control_tower.ISSUE})')
    a = ap.parse_args(argv)
    inputs = json.load(open(a.input, encoding='utf-8')) if a.input else None
    return common.report(JOB, run(inputs=inputs, apply=a.apply))


if __name__ == '__main__':
    sys.exit(main())
