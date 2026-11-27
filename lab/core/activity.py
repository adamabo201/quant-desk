"""Append-only activity log: proof of what the bot did and when (shown on the Desk)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from lab.data.loaders import ROOT

LOG = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'activity.jsonl'
MAX_LINES = 5000
_lock = threading.Lock()


def log(kind: str, message: str, **data) -> dict:
    event = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'kind': kind, 'message': message,
             **({'data': data} if data else {})}
    with _lock:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open('a') as f:
            f.write(json.dumps(event, default=str) + '\n')
        if LOG.stat().st_size > 4_000_000:  # keep the newest events only
            lines = LOG.read_text().splitlines()[-MAX_LINES:]
            LOG.write_text('\n'.join(lines) + '\n')
    return event


def _tail_lines(chunk: int) -> list[str]:
    """The last lines of the log, reading only the end of the file."""
    try:
        with LOG.open('rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - chunk))
            data = f.read().decode('utf-8', 'replace')
        lines = data.splitlines()
        return lines if size <= chunk else lines[1:]  # the first line may be cut
    except OSError:
        return []


def recent(limit: int = 80, kinds: set[str] | None = None) -> list[dict]:
    """Newest events first, each with a stable ``id``. Reads the tail of the log and the desk database
    (desk.sqlite), newest first."""
    limit = max(1, int(limit))
    out: list[dict] = []
    seen_from_file: set[str] = set()

    if LOG.exists():
        try:
            log_size = LOG.stat().st_size
        except OSError:
            log_size = 0
        chunk = 64_000
        while True:
            lines = _tail_lines(chunk)
            out = []
            seen_from_file = set()
            for line in reversed(lines):
                stripped = line.strip()
                if not stripped:
                    continue
                seen_from_file.add(stripped)
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and (kinds is None or event.get('kind') in kinds):
                    out.append({'id': hashlib.sha1(line.encode()).hexdigest()[:12], **event})
                    if len(out) >= limit:
                        return out
            if chunk >= log_size:
                break
            chunk *= 4

    db_path = LOG.parent / 'desk.sqlite'
    if len(out) < limit and db_path.exists():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute("SELECT body FROM records WHERE stream = 'activity' ORDER BY id DESC")
                for (body,) in cur:
                    stripped = body.strip()
                    if stripped in seen_from_file:
                        continue
                    seen_from_file.add(stripped)
                    try:
                        event = json.loads(body)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and (kinds is None or event.get('kind') in kinds):
                        event_id = hashlib.sha1(body.encode()).hexdigest()[:12]
                        out.append({'id': event_id, **event})
                        if len(out) >= limit:
                            break
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    return out
