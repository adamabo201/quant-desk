"""The commit this process runs, for /healthz, receipts and traces (#1605).

The production image bakes it in at build time (Dockerfile ``ARG DESK_COMMIT_SHA``, passed by ops/gcp/cd.sh), so no
host setting is needed. ``commit()`` is the full sha, or ``''`` when the process does not know it (a local run, a
test); callers shorten it or fall back to their own word (``local``, ``unknown``). Stdlib only.
"""
from __future__ import annotations

import os
from typing import Mapping

ENV = 'DESK_COMMIT_SHA'


def commit(environ: Mapping[str, str] | None = None) -> str:
    """``DESK_COMMIT_SHA`` when it is set (even to ``''``: a test or a build that names no commit), else ``''``.
    ``environ`` defaults to ``os.environ`` (terminal/auth.py passes its own)."""
    env = os.environ if environ is None else environ
    return (env.get(ENV) or '').strip()
