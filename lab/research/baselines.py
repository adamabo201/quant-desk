"""Immutable audit baselines from an already-computed stress return series.

No data retrieval, simulation, chart reconstruction or legacy backfill lives here.
Panel alignment is checkable; authoritative market-calendar completeness is not
currently certified, so these artifacts are not yet eligible for forward bands.

Readiness (``assess_readiness``; the CLI ``python -m lab.research.baselines reference.json --directory
lab/results/baselines`` reads one baseline reference object). It calls ``read`` (content address, schema,
config/input/session hashes, optional consumed-source hashes) and then assesses the recorded metadata; it never
downloads, runs research, changes artifacts, reads the forward account or certifies bands. The CLI exits normally when
it reports unavailable or invalid readiness, so a consumer checks ``eligible_for_forward_bands``, not the exit code;
unreadable or invalid reference JSON is a usage error. ``artifact_status=available`` means the stored artifact passed
validation, not that its returns are eligible: every schema-1 report is ``status=unavailable`` and lists the schema's
limitations plus any missing or contaminated evaluation metadata. Extra certification booleans cannot clear them, and a
valid zero return never establishes a missing input.

What schema 1 still lacks before forward bands, by requirement:
- Calendar: it hashes the observed panel labels; it needs an independent versioned exchange schedule (or an explicit
  UTC crypto session authority) with requested-bound coverage, listing and delisting and early-close rules.
  ``lab.data.loaders.panel`` unions observed bars and ``_clean`` drops dates with no tradable observation and carries
  internal gaps forward, so a whole missing date can vanish and an imputed flat bar cannot be told apart.
- Evaluation: exactly one clean recorded look and a pinned full revision, earlier holdouts kept. This checks
  metadata, not Git attestation or later strategy or config drift.
- Inputs: raw snapshots plus per-symbol, per-field missing and imputed-cell masks, the normalization revision, proxy
  splice boundaries and funding substitutions (``Experiment.funding`` fills gaps at a multiple of
  ``PERP_BASE_FUNDING``); normalized hashes alone cannot recover them.
- Costs: a defined comparison of the stress turnover, borrow and funding assumptions with forward fees, fill prices,
  spread, slippage and financing.
- Forward basis: a versioned comparable return contract against ``lab/accounting/fill_nav.py`` (effective session,
  mark cutoff, configuration identity, capital denominator and flows, inception, unavailable periods). Fill NAV books
  broker fills and fees with allocation changes as capital flows, has no borrow or funding ledger to match the
  baseline's financing, and defers P&L when a mark is missing, so one point is not necessarily one day's return.

The smallest next slice is input and calendar provenance for one pure US-equity universe (a pinned exchange calendar,
raw inputs and cell masks before ``_clean``, expected sessions over the full requested bounds), with no proxies,
crypto, shorts or funding, as a new versioned artifact contract that never rewrites schema 1. It certifies
calendar and input evidence only; forward bands also need evaluation provenance and a validated forward-accounting and
cost mapping. Older artifacts stay unavailable: no backfill from chart points, no reconstructed masks, no holdout rerun
to populate new fields, and a metadata improvement is not a data fix that permits a re-look.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

import pandas as pd


class BaselineError(ValueError):
    pass


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def frame_hash(frame: pd.DataFrame) -> str:
    """Hash normalized numeric inputs actually consumed, preserving index and NaNs."""
    h = hashlib.sha256(canonical({'columns': list(frame.columns), 'index_name': frame.index.name}))
    for date, row in frame.iterrows():
        values = [None if pd.isna(value) else float(value) for value in row]
        h.update(canonical([pd.Timestamp(date).isoformat(), values]))
    return h.hexdigest()


def sessions(index) -> list[str]:
    idx = pd.DatetimeIndex(index)
    if idx.tz is not None or not idx.equals(idx.normalize()):
        raise BaselineError('expected timezone-naive daily session labels')
    if idx.hasnans or not idx.is_unique or not idx.is_monotonic_increasing or len(idx) == 0:
        raise BaselineError('sessions must be nonempty, unique and increasing')
    return [value.date().isoformat() for value in idx]


def build(returns: pd.Series, expected_index, *, experiment: str, config: dict,
          spec_bytes: bytes, evaluation: dict, requested_bounds, cost: dict,
          inputs: dict, calendar_kind: str) -> dict:
    if not isinstance(returns, pd.Series):
        raise BaselineError('a full-resolution net return Series is required; charts are not a source')
    dates, expected = sessions(returns.index), sessions(expected_index)
    if dates != expected:
        raise BaselineError('net returns do not match the expected evaluation-panel sessions')
    values = [float(value) for value in returns]
    if not all(math.isfinite(value) for value in values):
        raise BaselineError('net returns must be finite; missing observations are not zero returns')
    reasons = contamination_reasons(evaluation)
    payload = {
        'schema_version': 1, 'source': 'registry-stress-net',
        'return_unit': 'decimal-simple-net', 'experiment': experiment,
        'config': config, 'config_sha256': digest(config),
        'experiment_spec_sha256': hashlib.sha256(spec_bytes).hexdigest(),
        'evaluation': {key: evaluation.get(key) for key in
                       ('at', 'looks', 'data_version', 'evaluated_at_commit', 'evaluation_provenance')},
        'contaminated': bool(reasons),
        'requested_bounds': list(requested_bounds),
        'sample': {'first': dates[0], 'last': dates[-1], 'count': len(dates)},
        'rows': list(map(list, zip(dates, values))), 'cost': cost,
        'inputs': inputs, 'inputs_sha256': digest(inputs),
        'calendar': {'kind': calendar_kind, 'source': 'normalized-evaluation-panel',
                     'date_labels': 'timezone-naive daily session labels; no UTC instant implied',
                     'expected_sessions': expected, 'sessions_sha256': digest(expected),
                     'complete_market_calendar': False},
        'eligibility': {'status': 'unavailable', 'reason': 'authoritative_calendar_not_certified'},
    }
    # Recorded only when they apply, so a normal single look after the holdout end publishes unchanged (#653).
    if evaluation.get('early_look'):
        payload['evaluation']['early_look'] = dict(evaluation['early_look'])
    if reasons:
        payload['contamination_reasons'] = reasons
    validate(payload)
    return payload


def contamination_reasons(evaluation: dict) -> list[str]:
    """Why a holdout evaluation is not one clean look: a re-look, a look before the pinned end (registry's
    `early_look`, carried by every later look) or a funding-source change. Empty for one clean look."""
    return [reason for reason, hit in (
        ('relook', evaluation.get('looks') != 1),
        ('early_look', bool(evaluation.get('early_look'))),
        ('funding_source', bool(evaluation.get('funding_source_contaminated')))) if hit]


def validate(payload: dict) -> None:
    if (payload.get('schema_version') != 1 or payload.get('source') != 'registry-stress-net'
            or payload.get('return_unit') != 'decimal-simple-net'):
        raise BaselineError('not a daily net baseline')
    rows = payload['rows']
    dates = sessions([row[0] for row in rows])
    if any(not isinstance(row[1], (float, int)) or isinstance(row[1], bool)
           or not math.isfinite(row[1]) for row in rows):
        raise BaselineError('non-finite or invalid return')
    calendar = payload['calendar']
    if (dates != calendar['expected_sessions']
            or digest(dates) != calendar['sessions_sha256']):
        raise BaselineError('calendar alignment/hash mismatch')
    if payload['sample'] != {'first': dates[0], 'last': dates[-1], 'count': len(dates)}:
        raise BaselineError('sample bounds/count mismatch')
    first, last = payload['requested_bounds']
    if dates[0] < first or (last is not None and dates[-1] > last):
        raise BaselineError('sample outside requested holdout bounds')
    if digest(payload['config']) != payload['config_sha256']:
        raise BaselineError('config hash mismatch')
    evaluation = payload.get('evaluation') if isinstance(payload.get('evaluation'), dict) else {}
    if contamination_reasons(evaluation) and payload.get('contaminated') is not True:
        raise BaselineError('a re-look or an early look must be published as contaminated')
    if digest(payload['inputs']) != payload['inputs_sha256']:
        raise BaselineError('input manifest hash mismatch')
    for value in [payload['experiment_spec_sha256'], *payload['inputs']['hashes'].values()]:
        if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
            raise BaselineError('invalid source hash')
    if not payload['inputs']['hashes']:
        raise BaselineError('input provenance unavailable')
    # This version intentionally has no path to certify bands from panel rows alone.
    if (calendar['complete_market_calendar'] is not False
            or payload['eligibility'] != {'status': 'unavailable',
                                          'reason': 'authoritative_calendar_not_certified'}):
        raise BaselineError('unsupported calendar certification')


def publish(payload: dict, directory: Path) -> dict:
    validate(payload)
    content = canonical(payload)
    sha = hashlib.sha256(content).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'{sha}.json'
    # Publish atomically without replacing an existing content address. A crash
    # cannot expose a partially written target or silently replace a baseline.
    fd, name = tempfile.mkstemp(prefix='.baseline-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, target)
        except FileExistsError as e:
            if target.is_symlink() or target.read_bytes() != content:
                raise BaselineError('existing content-addressed artifact differs') from e
    finally:
        Path(name).unlink(missing_ok=True)
    return {'status': 'available', 'sha256': sha, 'path': f'baselines/{sha}.json',
            'eligibility': payload['eligibility']}


def read(reference: dict | None, directory: Path, *, source_hashes: dict | None = None) -> dict:
    """Legacy records return unavailable, never their rounded chart points."""
    if not reference or reference.get('status') != 'available':
        return {'status': 'unavailable', 'reason': (reference or {}).get('reason', 'legacy_missing_baseline')}
    sha = reference.get('sha256', '')
    if not re.fullmatch('[0-9a-f]{64}', sha) or reference.get('path') != f'baselines/{sha}.json':
        raise BaselineError('invalid baseline reference')
    path = directory / f'{sha}.json'
    if path.is_symlink():
        raise BaselineError('baseline cannot be a symlink')
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != sha:
        raise BaselineError('baseline content hash mismatch')
    payload = json.loads(content)
    validate(payload)
    if source_hashes is not None and source_hashes != payload['inputs']['hashes']:
        raise BaselineError('consumed source hashes do not match')
    return {'status': 'available', 'payload': payload}


def assess_readiness(reference: dict | None, directory: Path, *,
                     source_hashes: dict | None = None) -> dict:
    """Return JSON-safe diagnostics for an immutable reference; never certify bands.

    Integrity is checked by ``read`` before any metadata is used. A recorded pinned
    evaluation is evidence from its producer, not independent Git attestation.
    Unknown comparability cannot be overridden by caller-supplied certification.
    """
    try:
        artifact = read(reference, directory, source_hashes=source_hashes)
        canonical(artifact)  # Diagnostic output must also be strict JSON.
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return {'status': 'unavailable', 'eligible_for_forward_bands': False,
                'artifact_status': 'invalid',
                'blockers': [{'code': 'artifact_validation_failed',
                              'detail': 'Reference, bytes, schema or source hashes failed validation.'}],
                'unassessed': ['calendar', 'evaluation', 'inputs', 'cost', 'forward_basis']}
    if artifact['status'] != 'available':
        return {'status': 'unavailable', 'eligible_for_forward_bands': False,
                'artifact_status': 'unavailable',
                'blockers': [{'code': 'baseline_unavailable', 'detail': artifact['reason']}],
                'unassessed': ['calendar', 'evaluation', 'inputs', 'cost', 'forward_basis']}

    payload = artifact['payload']
    evaluation = payload.get('evaluation')
    evaluation = evaluation if isinstance(evaluation, dict) else {}
    looks = evaluation.get('looks')
    commit = evaluation.get('evaluated_at_commit')
    one_look = type(looks) is int and looks == 1 and payload.get('contaminated') is False
    pinned = (evaluation.get('evaluation_provenance') == 'pinned'
              and isinstance(commit, str) and re.fullmatch('[0-9a-f]{40}', commit) is not None)
    blockers = []
    if not one_look:
        blockers.append({'code': 'evaluation_not_one_clean_look',
                         'detail': 'Requires recorded integer looks=1 and contaminated=false.'})
    if not pinned:
        blockers.append({'code': 'evaluation_revision_not_pinned',
                         'detail': 'Requires original clean pinned evaluation and its full Git revision.'})
    if (not isinstance(evaluation.get('at'), str) or not evaluation['at'].strip()
            or type(evaluation.get('data_version')) is not int or evaluation['data_version'] < 1):
        blockers.append({'code': 'evaluation_metadata_missing',
                         'detail': 'Original evaluation timestamp and positive data version are required.'})
    # These are schema limitations, not assertions that any particular row is bad.
    # Even extra fields claiming certification cannot clear them in schema 1.
    blockers.extend([
        {'code': 'authoritative_calendar_not_certified',
         'detail': 'Panel sessions cannot establish market-calendar completeness, session cutoffs '
                   'or coverage of the requested bounds.'},
        {'code': 'input_missingness_provenance_unavailable',
         'detail': 'Normalized hashes do not identify raw missing bars, carried prices, proxy '
                   'splices or substituted funding cells; zero returns are not missingness evidence.'},
        {'code': 'cost_compatibility_unknown',
         'detail': 'Recorded stress, borrow and funding assumptions are not a reconciled forward '
                   'fee, spread, slippage and financing contract (fill NAV uses reported or estimated '
                   'crypto fees, omits equity regulatory sell fees and has no borrow/funding ledger).'},
        {'code': 'forward_basis_compatibility_unknown',
         'detail': 'No versioned comparison contract ties these returns to forward session cutoffs, '
                   'valuation, capital denominator, cash flows, configuration and execution timing; '
                   'seeded holdings, estimated fees and unavailable periods need explicit treatment.'},
    ])
    return {'status': 'unavailable', 'eligible_for_forward_bands': False,
            'artifact_status': 'available', 'schema_version': payload['schema_version'],
            'sha256': reference['sha256'], 'experiment': payload.get('experiment'),
            'recorded_evaluation': evaluation,
            'recorded_cost': payload.get('cost'),
            'checks': {'artifact_integrity': 'validated',
                       'consumed_source_hashes': ('matched' if source_hashes is not None
                                                  else 'not_independently_checked'),
                       'one_clean_look_recorded': one_look, 'pinned_revision_recorded': pinned},
            'blockers': blockers, 'unassessed': []}


def main() -> None:
    """Read an existing baseline-reference JSON file and print diagnostics only."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path, help='JSON file containing the baseline reference')
    parser.add_argument('--directory', type=Path, required=True, help='immutable baselines directory')
    args = parser.parse_args()
    try:
        reference = json.loads(args.reference.read_text())
    except (OSError, ValueError) as error:
        parser.error(f'cannot read reference: {type(error).__name__}')
    print(json.dumps(assess_readiness(reference, args.directory), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
