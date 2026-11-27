"""The rating contract (#2478): what the model must answer and what the desk stores.

``GRAMMAR`` is the JSON schema handed to Ollama (and to Gemini as its response format), so the answer has the right
shape before any check runs. ``validate`` is the one gate: the PC runs it before it pushes, and
``POST /api/ingest/ratings`` runs it again before it stores, so both sides refuse the same documents. Rules:

* ``rating`` is OW, N or UW; ``conviction`` 0.1 to 1; ``target_pct`` (12-month, percent) -60 to +150. An Overweight
  needs a target of at least +5%, an Underweight one of at most -5%.
* The model types no price: a dollar figure in the text is refused. Targets are percentages.
* Every rating cites at least one fact id of its sheet (``refs``), and with the sheet's ids at hand an unknown id is
  refused, so each claim traces to ``lab.ratings.factsheet``.
* ``street_stance`` agree / disagree needs a reason; ``no-coverage`` is for a name with no Street call in the sheet.
* Provenance (ADR 0014): ``at`` (not in the future), ``model``, ``prompt_version`` and ``sheet_sha`` (the sha256 of
  the rendered fact sheet, so a rating can be reproduced from its stored sheet).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

RATINGS = ('OW', 'N', 'UW')
STANCES = ('agree', 'disagree', 'no-coverage')
CONVICTION = (0.1, 1.0)
TARGET = (-60.0, 150.0)
MIN_EDGE = 5.0  # an OW needs a target >= +5%, an UW one <= -5%
TEXT = {'thesis': 700, 'bear_case': 450, 'street_reason': 300}
CATALYSTS, CATALYST_CHARS = 3, 160
REFS = 10
FUTURE_SKEW = timedelta(minutes=5)
SYMBOL = re.compile(r'^([A-Z]{1,5}(\.[A-Z])?|[A-Z]{2,6}/USD)$')
FACT_ID = re.compile(r'^(px|cal|street|news)\.[\w.:-]{1,80}$')
MODEL = re.compile(r'^[\w.:/-]{1,64}$')
PROMPT_VERSION = re.compile(r'^[0-9a-f]{7,12}$')
SHA = re.compile(r'^[0-9a-f]{64}$')
PRICE = re.compile(r'\$\s?\d')

GRAMMAR = {
    'type': 'object',
    'properties': {
        'rating': {'type': 'string', 'enum': list(RATINGS)},
        'conviction': {'type': 'number', 'minimum': CONVICTION[0], 'maximum': CONVICTION[1]},
        'target_pct': {'type': 'number', 'minimum': TARGET[0], 'maximum': TARGET[1]},
        'thesis': {'type': 'string', 'maxLength': TEXT['thesis']},
        'bear_case': {'type': 'string', 'maxLength': TEXT['bear_case']},
        'catalysts': {'type': 'array', 'maxItems': CATALYSTS,
                      'items': {'type': 'string', 'maxLength': CATALYST_CHARS}},
        'street_stance': {'type': 'string', 'enum': list(STANCES)},
        'street_reason': {'type': 'string', 'maxLength': TEXT['street_reason']},
        'refs': {'type': 'array', 'minItems': 1, 'maxItems': REFS, 'items': {'type': 'string'}},
    },
    'required': ['rating', 'conviction', 'target_pct', 'thesis', 'bear_case', 'catalysts', 'street_stance',
                 'street_reason', 'refs'],
}
ANSWER_KEYS = tuple(GRAMMAR['required'])
PROVENANCE_KEYS = ('symbol', 'asset', 'asof', 'at', 'model', 'prompt_version', 'sheet_sha')


class Refused(ValueError):
    """A rating that breaks the contract; the message names the first broken rule."""


def _number(doc: dict, key: str, bounds: tuple[float, float]) -> float:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not bounds[0] <= value <= bounds[1]:
        raise Refused(f'{key} must be a number in {bounds[0]}..{bounds[1]}')
    return round(float(value), 4)


def _text(value, key: str, limit: int, required: bool = True) -> str:
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise Refused(f'{key} must be text of 1..{limit} characters')
    if PRICE.search(value):
        raise Refused(f'{key} types a price; targets are percentages')
    return value.strip()


def _at(value) -> str:
    try:
        when = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        raise Refused('at must be an ISO time') from None
    if when.tzinfo is None:
        raise Refused('at needs a time zone')
    if when - datetime.now(timezone.utc) > FUTURE_SKEW:
        raise Refused('at is in the future')
    return when.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def answer(doc: dict, sheet_ids: set[str] | None = None) -> dict:
    """The model's answer checked and normalised (only ``ANSWER_KEYS``), else ``Refused``."""
    if not isinstance(doc, dict):
        raise Refused('a rating is a JSON object')
    rating = doc.get('rating')
    if rating not in RATINGS:
        raise Refused(f'rating must be one of {RATINGS}')
    out = {'rating': rating, 'conviction': _number(doc, 'conviction', CONVICTION),
           'target_pct': _number(doc, 'target_pct', TARGET)}
    if rating == 'OW' and out['target_pct'] < MIN_EDGE:
        raise Refused(f'an OW needs a target of at least +{MIN_EDGE:g}%')
    if rating == 'UW' and out['target_pct'] > -MIN_EDGE:
        raise Refused(f'an UW needs a target of at most -{MIN_EDGE:g}%')
    out['thesis'] = _text(doc.get('thesis'), 'thesis', TEXT['thesis'])
    out['bear_case'] = _text(doc.get('bear_case'), 'bear_case', TEXT['bear_case'])
    catalysts = doc.get('catalysts')
    if not isinstance(catalysts, list) or len(catalysts) > CATALYSTS:
        raise Refused(f'catalysts must be a list of at most {CATALYSTS}')
    out['catalysts'] = [_text(c, 'catalysts', CATALYST_CHARS) for c in catalysts]
    stance = doc.get('street_stance')
    if stance not in STANCES:
        raise Refused(f'street_stance must be one of {STANCES}')
    out['street_stance'] = stance
    out['street_reason'] = _text(doc.get('street_reason', ''), 'street_reason', TEXT['street_reason'],
                                 required=stance != 'no-coverage')
    refs = doc.get('refs')
    if not isinstance(refs, list) or not refs or len(refs) > REFS:
        raise Refused(f'refs must cite 1..{REFS} fact ids')
    for ref in refs:
        if not isinstance(ref, str) or not FACT_ID.match(ref):
            raise Refused(f'refs: {str(ref)[:40]!r} is not a fact id')
        if sheet_ids is not None and ref not in sheet_ids:
            raise Refused(f'refs: {ref} is not on the fact sheet')
    out['refs'] = list(dict.fromkeys(refs))
    return out


def validate(doc: dict, sheet_ids: set[str] | None = None) -> dict:
    """A whole stored rating (provenance and answer) checked and normalised, else ``Refused``. ``sheet_ids`` are the
    fact ids of the sheet it was made from, when at hand (the PC); the route checks the id shape only."""
    if not isinstance(doc, dict):
        raise Refused('a rating is a JSON object')
    symbol = doc.get('symbol')
    if not isinstance(symbol, str) or not SYMBOL.match(symbol):
        raise Refused('symbol is not a ticker or a coin pair')
    asset = doc.get('asset')
    if asset not in ('stock', 'crypto') or (asset == 'crypto') != symbol.endswith('/USD'):
        raise Refused('asset must be stock or crypto, matching the symbol')
    try:
        asof = datetime.strptime(str(doc.get('asof')), '%Y-%m-%d').date().isoformat()
    except ValueError:
        raise Refused('asof must be a date') from None
    model, version, sha = doc.get('model'), doc.get('prompt_version'), doc.get('sheet_sha')
    if not isinstance(model, str) or not MODEL.match(model):
        raise Refused('model is missing or malformed')
    if not isinstance(version, str) or not PROMPT_VERSION.match(version):
        raise Refused('prompt_version must be a short hex hash')
    if not isinstance(sha, str) or not SHA.match(sha):
        raise Refused('sheet_sha must be a sha256')
    street = doc.get('street') or {}
    counts = street.get('counts') if isinstance(street, dict) else None
    if not isinstance(counts, dict) or set(counts) != {'Buy', 'Hold', 'Sell'} or not all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 99 for v in counts.values()):
        raise Refused('street.counts must hold Buy, Hold and Sell counts')
    newest = street.get('newest')
    if newest is not None and not (isinstance(newest, dict) and isinstance(newest.get('to'), str)
                                   and isinstance(newest.get('firm'), str) and isinstance(newest.get('at'), str)):
        raise Refused('street.newest must be null or a call with firm, to and at')
    out = {'symbol': symbol, 'asset': asset, 'asof': asof, 'at': _at(doc.get('at')), 'model': model,
           'prompt_version': version, 'sheet_sha': sha,
           'street': {'counts': dict(counts), 'newest': None if newest is None else
                      {k: str(newest[k])[:80] for k in ('firm', 'to', 'at')}}}
    out.update(answer(doc, sheet_ids))
    return out
