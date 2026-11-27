#!/usr/bin/env python3
"""The daily SHA-256 of the public record's curve, kept append-only on the `record-hashes` branch (#3263).

Why: the public Record page shows a paper curve. A visitor cannot see whether an earlier day was quietly changed. Once
a day `.github/workflows/record-hashes.yml` fetches the public `GET https://example.com/api/public/record` (no login),
hashes the served `curve` and appends one line to `curve-sha256.txt` on the `record-hashes` branch, which only that
workflow pushes to and which nobody can force-push or delete (`ops/github/rulesets.sh`). Before appending it recomputes
every earlier line from the same payload and fails red, appending nothing, if any line no longer matches: a changed
past value, a dropped or inserted day, or an edited line.

The canonical text, so anyone can recompute a line without this script:
* take the payload's `curve` rows (`[date, cumulative %]`), sorted by date, and keep those dated on or before the
  line's date;
* write each as `YYYY-MM-DD,<percent with exactly three decimals>` and a newline (`\\n`), `-0.000` written `0.000`;
  the service rounds the curve to three decimals, so this is the served value;
* SHA-256 of that text, UTF-8, lower-case hex.
A line is `<date> <sha256> <sessions>`: the newest row included, the hash, and how many rows it covers. One line,
recomputed by hand:
    curl -s https://example.com/api/public/record \\
      | jq -r '.curve | sort_by(.[0]) | .[] | select(.[0] <= "2026-11-21") | "\\(.[0]),\\(.[1])"' \\
      | awk -F, '{v = sprintf("%.3f", $2); if (v == "-0.000") v = "0.000"; print $1 "," v}' | sha256sum

Which days: only rows at least SETTLE_DAYS before the run's UTC date are hashed, so a day still being filled is never
written. A run with no new settled row appends nothing. The served curve keeps its newest PUBLIC_RECORD_POINTS rows
(terminal/service.py); once it is that long, a line whose first rows have left the window cannot be recomputed and is
counted as out of window, not checked.

Usage:
    python3 ops/github/record_hashes.py append curve-sha256.txt   # the workflow: check every line, append today's
    python3 ops/github/record_hashes.py verify curve-sha256.txt   # anyone: recompute every line from the live route
    python3 ops/github/record_hashes.py hash 2026-11-21           # print one line for that date from the live route
Exit 0 when every line checked matches, 1 when one does not or the route is unavailable, 2 on a usage error.
Standard library only: the workflow runs it with the runner's python3 and installs nothing.
"""
import hashlib
import json
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

URL = "https://example.com/api/public/record"
USER_AGENT = "desk-record-hashes/1"
SETTLE_DAYS = 2
PUBLIC_RECORD_POINTS = 750  # terminal/view_public.py's cap on the served curve (ops/tests/test_record_hashes.py pins it)
LINE = re.compile(r"(\d{4}-\d{2}-\d{2}) ([0-9a-f]{64}) ([1-9]\d*)")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def rows_of(payload: dict) -> list[tuple[str, float]]:
    """The payload's curve as sorted (date, percent) rows; ValueError when it is not an `ok` record with a valid curve."""
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise ValueError(f"record status is {payload.get('status') if isinstance(payload, dict) else None!r}, not 'ok'")
    curve = payload.get("curve")
    if not isinstance(curve, list) or not curve:
        raise ValueError("record has no curve")
    rows = []
    for row in curve:
        if (not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str) or not DAY.fullmatch(row[0])
                or isinstance(row[1], bool) or not isinstance(row[1], (int, float))):
            raise ValueError(f"curve row {row!r} is not [YYYY-MM-DD, number]")
        rows.append((row[0], float(row[1])))
    rows.sort()
    if len({d for d, _ in rows}) != len(rows):
        raise ValueError("curve has a date twice")
    return rows


def canonical(rows: list[tuple[str, float]], through: str) -> str:
    """The text that is hashed: one `date,percent` line per row dated on or before `through` (module docstring)."""
    out = []
    for day, pct in rows:
        if day <= through:
            text = f"{pct:.3f}"
            out.append(f"{day},{'0.000' if text == '-0.000' else text}\n")
    return "".join(out)


def line_for(rows: list[tuple[str, float]], through: str) -> str:
    """`<through> <sha256> <sessions>` for the rows dated on or before `through`."""
    text = canonical(rows, through)
    return f"{through} {hashlib.sha256(text.encode('utf-8')).hexdigest()} {text.count(chr(10))}"


def settled_through(rows: list[tuple[str, float]], today: date) -> str | None:
    """The newest row date at least SETTLE_DAYS before `today`, or None."""
    cutoff = (today - timedelta(days=SETTLE_DAYS)).isoformat()
    days = [d for d, _ in rows if d <= cutoff]
    return days[-1] if days else None


def check(lines: list[str], rows: list[tuple[str, float]]) -> tuple[list[str], int]:
    """(problems, lines out of window) for the file's lines against the served rows. A line is malformed, out of order,
    or recomputes to a different hash or row count: a problem. A line covering fewer served rows than it says, while
    the curve is at its cap, has lost its first rows to the window: out of window."""
    problems, skipped, prev = [], 0, None
    for i, raw in enumerate(lines, 1):
        m = LINE.fullmatch(raw)
        if not m:
            problems.append(f"line {i}: {raw!r} is not '<date> <sha256> <sessions>'")
            continue
        day, sessions = m.group(1), int(m.group(3))
        if prev and (day <= prev[0] or sessions <= prev[1]):
            problems.append(f"line {i}: {day} ({sessions} sessions) does not follow {prev[0]} ({prev[1]} sessions)")
        prev = (day, sessions)
        served = sum(d <= day for d, _ in rows)
        if served < sessions and len(rows) >= PUBLIC_RECORD_POINTS:
            skipped += 1
            continue
        again = line_for(rows, day)
        if again != raw:
            problems.append(f"line {i}: committed {raw!r}, the served curve now gives {again!r}")
    return problems, skipped


def read_lines(path: Path) -> list[str]:
    """The file's lines; a missing file is an empty record. A file must end in a newline (appends never join lines)."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        raise ValueError(f"{path} does not end in a newline")
    return text.splitlines()


def fetch(url: str = URL) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - a fixed https URL
        return json.load(resp)


def append(path: Path, payload: dict, today: date) -> tuple[int, str]:
    """Check every line of `path` against `payload`, then append the newest settled line if it is new. (exit code,
    message); nothing is written unless every line checked matches."""
    rows = rows_of(payload)
    lines = read_lines(path)
    problems, skipped = check(lines, rows)
    if problems:
        return 1, "\n".join(["refusing to append: the served curve no longer matches the committed hashes", *problems])
    through = settled_through(rows, today)
    note = f"{len(lines)} line(s) checked, {skipped} out of window"
    if through is None or (lines and through <= lines[-1].split()[0]):
        return 0, f"{note}; no new settled day (newest settled {through})"
    line = line_for(rows, through)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    return 0, f"{note}; appended {line}"


def verify(path: Path, payload: dict) -> tuple[int, str]:
    """Recompute every line of `path` from `payload`. (exit code, message)."""
    lines = read_lines(path)
    problems, skipped = check(lines, rows_of(payload))
    if problems:
        return 1, "\n".join(["MISMATCH", *problems])
    return 0, f"ok: {len(lines) - skipped} line(s) match the served curve, {skipped} out of window"


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("append", "verify", "hash"):
        print(__doc__.split("Usage:")[1].strip(), file=sys.stderr)
        return 2
    command, arg = argv
    if command == "hash" and not DAY.fullmatch(arg):
        print(f"{arg!r} is not YYYY-MM-DD", file=sys.stderr)
        return 2
    try:
        payload = fetch()
        if command == "hash":
            print(line_for(rows_of(payload), arg))
            return 0
        if command == "append":
            code, message = append(Path(arg), payload, datetime.now(timezone.utc).date())
        else:
            code, message = verify(Path(arg), payload)
    except (OSError, ValueError) as e:  # urllib's errors are OSErrors; a bad payload or file is a ValueError
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(message)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
