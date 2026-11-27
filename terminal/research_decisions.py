"""Bounded, read-only projection of reviewed Research proposals; never an authority source.

Only digest-pinned repository records are read. A digest binds proposal bytes to code review,
not an owner identity: this module has no owner-event verifier and labels every history unverified.
"""
import copy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from urllib.parse import urlsplit

# Adding/changing a canonical proposal requires review of both its bytes and this pin.
REVIEWED_FILES = {
    'shortfall-feasibility-v1.json': ('80f5afacdc2924e62daf6276ffb5de745acfaa7766b2d040bbe753d31c2bcaae',
                                    'shortfall-feasibility', 'crypto-trend-basket'),
}
MAX_FILES, MAX_BYTES, CACHE_SECONDS = 16, 65536, 60
_TEXT = ('id', 'research_id', 'action', 'exposure', 'downside', 'requested_scope', 'invalidation')
_EVIDENCE = ('facts', 'interpretation', 'assumptions', 'supporting', 'opposing')
_FIELDS = set(_TEXT + _EVIDENCE + ('schema_version', 'revision', 'action_class', 'as_of', 'source_revision',
                                  'source_url', 'alternatives', 'prerequisites', 'expires_at', 'responses', 'fixture'))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _time(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z', value):
        raise ValueError('invalid UTC timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _source(value):
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    if url.scheme != 'https' or url.netloc != 'github.com' or url.query:
        return False
    root = '/example-owner/polymarket-research-desk/'
    if not url.path.startswith(root):
        return False
    path = url.path[len(root):]
    return bool((re.fullmatch(r'(?:issues|pull)/\d+', path)
                 and (not url.fragment or re.fullmatch(r'(?:issuecomment|discussion_r|pullrequestreview)-\d+', url.fragment)))
                or (re.fullmatch(r'blob/[0-9a-f]{40}/[A-Za-z0-9_./-]+', path) and not url.fragment
                    and '..' not in path.split('/'))
                or (re.fullmatch(r'actions/runs/\d+', path) and not url.fragment))


def _revision(value):
    return isinstance(value, str) and bool(re.fullmatch('[0-9a-f]{40}', value))


def _rows(record, name, fields):
    rows = record[name]
    if not isinstance(rows, list) or len(rows) > 128:
        raise ValueError('invalid record rows')
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(fields):
            raise ValueError('invalid row fields')
        if not all(_source(row[key]) if key == 'source_url' else _text(row[key]) for key in fields):
            raise ValueError('invalid row value')
    return rows


def _validate(record):
    if not isinstance(record, dict) or set(record) - _FIELDS or _FIELDS - {'fixture'} - set(record):
        raise ValueError('invalid proposal fields')
    if type(record['schema_version']) is not int or record['schema_version'] != 1:
        raise ValueError('unsupported schema')
    if type(record['revision']) is not int or record['revision'] < 1 or not all(_text(record[k]) for k in _TEXT):
        raise ValueError('invalid proposal identity or text')
    if record['action_class'] not in ('research', 'infrastructure', 'trading'):
        raise ValueError('invalid action class')
    if not _revision(record['source_revision']) or not _source(record['source_url']):
        raise ValueError('invalid proposal source')
    if _time(record['expires_at']) <= _time(record['as_of']):
        raise ValueError('invalid proposal interval')
    if 'fixture' in record and type(record['fixture']) is not bool:
        raise ValueError('invalid fixture marker')
    for key in _EVIDENCE:
        _rows(record, key, ('text', 'source_url'))
    alternatives = _rows(record, 'alternatives', ('kind', 'action', 'reason'))
    if not any(row['kind'] == 'no_action' for row in alternatives):
        raise ValueError('no no-action alternative')
    if any(row['kind'] not in ('no_action', 'alternative') for row in alternatives):
        raise ValueError('invalid alternative')
    if any(row['status'] not in ('pending', 'satisfied', 'failed', 'unknown')
           for row in _rows(record, 'prerequisites', ('status', 'text', 'source_url'))):
        raise ValueError('invalid prerequisite')
    responses = record['responses']
    if not isinstance(responses, list) or len(responses) > 128:
        raise ValueError('invalid history')
    seen, previous = set(), None
    for response in responses:
        if not isinstance(response, dict) or not _text(response.get('id')) or response['id'] in seen:
            raise ValueError('invalid response identity')
        if set(response) - {'id', 'at', 'response', 'reason', 'reviewed_revision', 'reviewed_source_revision',
                            'reviewed_scope', 'source_event', 'attestation'}:
            raise ValueError('unknown response fields')
        for key, fields in (('source_event', {'kind', 'actor', 'event_id', 'at', 'url'}),
                            ('attestation', {'reviewer', 'at', 'url'})):
            value = response.get(key)
            if value is not None and (not isinstance(value, dict) or set(value) - fields):
                raise ValueError('invalid provenance fields')
        at = _time(response.get('at'))
        if previous is not None and at < previous:
            raise ValueError('history out of order')
        # Preserve the claimed source event/attestation, including incomplete provenance. The UI
        # displays it as unverified. No shape or account name can authenticate an owner response.
        seen.add(response['id'])
        previous = at


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('nonfinite JSON')


class Projection:
    def __init__(self, directory, reviewed_files=None):
        self.directory = Path(directory)
        self.reviewed_files = dict(REVIEWED_FILES if reviewed_files is None else reviewed_files)
        self._lock = threading.Lock()
        self._at, self._records = None, None

    def _load(self):
        if len(self.reviewed_files) > MAX_FILES:
            raise ValueError('manifest too large')
        # No directory scanning or following repository links to another source. The fixed root
        # and all parents must be actual directories; per-file opens also refuse symbolic links.
        for directory in (self.directory, *self.directory.parents):
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise ValueError('non-directory proposal root')
        records, identities = [], set()
        for name, (digest, decision_id, research_id) in self.reviewed_files.items():
            if not re.fullmatch(r'[a-z0-9][a-z0-9-]*\.json', name) or not re.fullmatch('[0-9a-f]{64}', digest):
                raise ValueError('invalid manifest entry')
            fd = os.open(self.directory / name, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
            with os.fdopen(fd, encoding='utf-8') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
                    raise ValueError('invalid proposal file')
                data = source.read(MAX_BYTES + 1)
            raw = data.encode('utf-8') if isinstance(data, str) else data
            if len(data) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('proposal bytes not reviewed')
            record = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            _validate(record)
            if record['id'] != decision_id or record['research_id'] != research_id:
                raise ValueError('proposal identity does not match manifest')
            identity = (record['id'], record['revision'])
            if identity in identities:
                raise ValueError('duplicate proposal revision')
            identities.add(identity)
            records.append({**record, 'projection': {'source': 'checkout_canonical', 'record_sha256': digest,
                            'owner_event_verification': 'unverified',
                            'reason': 'This read-only projection cannot independently verify owner events.'}})
        return records

    def records(self):
        with self._lock:
            now = time.monotonic()
            if self._at is None or now - self._at >= CACHE_SECONDS:
                try:
                    self._records = self._load()
                except (OSError, ValueError, TypeError, RecursionError):
                    self._records = None  # never retain an older apparently valid snapshot on failure
                self._at = now
            return copy.deepcopy(self._records)

    def annotate(self, board):
        if not isinstance(board, dict) or not isinstance(board.get('experiments'), list):
            return board
        records = self.records()
        rows = []
        for row in board['experiments']:
            if not isinstance(row, dict):
                rows.append(row)
                continue
            # Saved leaderboard bytes are not a second provenance source for this field.
            row = {key: value for key, value in row.items() if key != 'owner_decisions'}
            if records is not None:
                row['owner_decisions'] = [copy.deepcopy(record) for record in records
                                          if record['research_id'] == row.get('experiment')]
            rows.append(row)
        return {**board, 'experiments': rows}


def unverify_snapshot(board):
    """Keep saved fixture history without authenticating embedded flags or adding current proposals."""
    if not isinstance(board, dict) or not isinstance(board.get('experiments'), list):
        return board
    result = copy.deepcopy(board)
    for row in result['experiments']:
        if isinstance(row, dict) and isinstance(row.get('owner_decisions'), list):
            for record in row['owner_decisions']:
                if isinstance(record, dict):
                    record['projection'] = {'source': 'saved_snapshot', 'owner_event_verification': 'unverified',
                                            'reason': 'Saved snapshots cannot verify owner events.'}
    return result


CANONICAL = Projection(Path(__file__).resolve().parents[1] / 'lab' / 'research' / 'decisions')
