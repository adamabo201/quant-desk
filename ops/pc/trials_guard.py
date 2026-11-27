#!/usr/bin/env python3
"""Guard: `lab/results/trials.jsonl` is append-only (AGENTS.md, "Research rules": every configuration counts as
a trial; do not delete trials to improve a Deflated Sharpe). `ops/pc/research_local.sh` runs this against
the branch point and the working tree after `python -m lab develop|holdout|...`, before staging or committing
anything, so a run that edited, reordered or deleted a trial commits nothing and exits 4 instead. Unit-tested
directly in ops/tests/test_trials_guard.py and through the script in ops/tests/test_research_local.py.

Usage:
    python3 ops/pc/trials_guard.py <base-file> <new-file>

Exits 0 when `base`'s content is an exact prefix of `new`'s content (a missing or empty base file is a prefix of
anything, and identical content passes too - a run that added no trial is not a violation). Exits 1 with a
message on stderr otherwise.
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_append_only(base: bytes, new: bytes) -> bool:
    """True when `base` is an exact byte-for-byte prefix of `new` - the only shape a JSONL append can produce.
    Anything else (an edited line, a reordered file, a deleted trial, a shrunk file) is a violation."""
    return new.startswith(base)


def check_files(base_path: Path, new_path: Path) -> str | None:
    """None when `new_path` append-only extends `base_path`'s content, else a human-readable error."""
    base = base_path.read_bytes() if base_path.exists() else b""
    new = new_path.read_bytes() if new_path.exists() else b""
    if not is_append_only(base, new):
        return (f"{new_path} is not an append-only extension of {base_path}: the old content must be an exact "
                "prefix of the new content (no line edited, reordered or deleted).")
    return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: ops/pc/trials_guard.py <base-file> <new-file>", file=sys.stderr)
        return 2
    base_path, new_path = Path(argv[0]), Path(argv[1])
    error = check_files(base_path, new_path)
    if error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    print(f"{new_path} is append-only against {base_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
