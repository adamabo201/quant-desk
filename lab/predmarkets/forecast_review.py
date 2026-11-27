"""Review AI forecasts against live Kalshi prices and settled outcomes.

    python -m lab.predmarkets.forecast_review            # table: forecast vs market, edge, settlement
    python -m lab.predmarkets.forecast_review --settle   # also move settled forecasts to status "settled"
                                             # with their outcome and Brier scores
    python -m lab.predmarkets.forecast_review --triage   # last line says which forecasts need research now,
                                             # so the AI session spends tokens only where needed

The scheduled research session runs this first, so every thesis update starts from
the current market and the AI's own track record (see lab/forecasts/PLAYBOOK.md).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import urllib.request
from datetime import datetime, timedelta, timezone

from lab.predmarkets import calibration
from lab.predmarkets.kalshi_account import fee
from lab.scanners.engine import FORECASTS, KALSHI, ai_author, external_probability

REQUIRED = {'id', 'market', 'question', 'probability', 'low', 'high', 'thesis', 'sources', 'author', 'updated_at',
            'review_by', 'status'}
# A Kalshi market ticker, the same shape the desk analyst's ideas must have (analyst.TICKER). The scanners key forecasts
# by it (sets, dicts, SQL parameters) and put it in a URL path, so a list, a dict or a path fails every cycle (#44).
MARKET = re.compile(r'KX[A-Z0-9.\-]{3,60}')
# Optional fields the scanners use: ``version`` is a forecast_marks column (an SQL parameter), ``keywords`` one LIKE
# clause each in forecast_view's headline query (#44 review: a list version or a non-list keywords raised every cycle).
MAX_VERSION = 64
MAX_KEYWORDS = 20
MAX_KEYWORD = 64


def _real(x) -> bool:
    """A finite JSON number; ``True``/``False`` are ints in Python but not probabilities."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate(rows: list[dict]) -> list[str]:
    """Problems that would make the bot misread the file (also enforced by tests)."""
    errors, ids = [], set()
    for f in rows:
        missing = REQUIRED - set(f)
        if missing:
            errors.append(f"{f.get('id')}: missing {sorted(missing)}")
            continue
        if not isinstance(f['id'], str) or not f['id'].strip():
            errors.append(f"{f['id']!r}: id must be a non-empty string")
            continue
        if f['id'] in ids:
            errors.append(f"{f['id']}: duplicate id")
        ids.add(f['id'])
        if ai_author(f['id']) != 'curated':  # 'analyst-*' is the desk analyst's, outside the 7 h staleness pause (#44)
            errors.append(f"{f['id']}: ids starting with 'analyst-' belong to the desk analyst (lab/analyst/documents.py)")
        if 'version' in f and not (isinstance(f['version'], str) and len(f['version']) <= MAX_VERSION):
            errors.append(f"{f['id']}: version, when given, must be a string of at most {MAX_VERSION} characters")
        if 'keywords' in f and not (isinstance(f['keywords'], list) and len(f['keywords']) <= MAX_KEYWORDS
                                    and all(isinstance(k, str) and len(k) <= MAX_KEYWORD for k in f['keywords'])):
            errors.append(f"{f['id']}: keywords, when given, must be a list of at most {MAX_KEYWORDS} strings of at most "
                          f"{MAX_KEYWORD} characters")
        if not isinstance(f['market'], str) or not MARKET.fullmatch(f['market']):
            errors.append(f"{f['id']}: market must be a Kalshi ticker (KX, then 3-60 capitals, digits, '.' or '-')")
        if not all(_real(f[k]) for k in ('low', 'probability', 'high')):
            errors.append(f"{f['id']}: probability, low and high must be numbers")
        elif not 0 < f['low'] <= f['probability'] <= f['high'] < 1:
            errors.append(f"{f['id']}: need 0 < low <= probability <= high < 1")
        if f['status'] not in ('active', 'retired', 'settled'):
            errors.append(f"{f['id']}: status must be active, retired or settled")
        if not f['sources'] or not all(s.get('url', '').startswith('https://') for s in f['sources']):
            errors.append(f"{f['id']}: every forecast needs https sources")
        for ext in f.get('external', []):
            if ext.get('source') != 'polymarket' or not ext.get('markets') or not all(isinstance(m, str) and m for m in ext['markets']):
                errors.append(f"{f['id']}: external entries need source 'polymarket' and a non-empty list of market slugs")
        for field in ('updated_at', 'review_by'):
            try:
                datetime.fromisoformat(f[field].replace('Z', '+00:00'))
            except ValueError:
                errors.append(f"{f['id']}: bad {field}")
    return errors


def _market(ticker: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(f'{KALSHI}/markets/{ticker}', headers={'User-Agent': 'desk'}), timeout=20) as r:
        return json.load(r)['market']


def review(settle: bool = False) -> list[dict]:
    rows = json.loads(FORECASTS.read_text())
    now = datetime.now(timezone.utc)
    out, settled = [], False
    for f in rows:
        if f['status'] != 'active':
            out.append({'id': f['id'], 'status': f['status'], 'outcome': f.get('outcome'), 'brier_ai': f.get('brier_ai'),
                        'brier_market': f.get('brier_market'), 'probability': f.get('probability'),
                        'market_at_forecast': f.get('market_at_forecast')})
            continue
        m = _market(f['market'])
        bid, ask = float(m.get('yes_bid_dollars') or 0), float(m.get('yes_ask_dollars') or 0)
        p = f['probability']
        try:
            ext = external_probability(f)
        except Exception:
            ext = None
        row = {'id': f['id'], 'status': m.get('status'), 'ai': p, 'band': f"{f['low']:.2f}-{f['high']:.2f}", 'bid': bid, 'ask': ask,
               'polymarket': round(ext, 3) if ext is not None else None,
               'edge_yes': round(p - ask - fee(ask), 3) if ask else None,
               'edge_no': round((1 - p) - (1 - bid) - fee(1 - bid), 3) if bid else None,
               'review_due': datetime.fromisoformat(f['review_by']).replace(tzinfo=timezone.utc) <= now if 'T' not in f['review_by']
               else datetime.fromisoformat(f['review_by'].replace('Z', '+00:00')) <= now}
        if m.get('result') in ('yes', 'no'):
            y = 1.0 if m['result'] == 'yes' else 0.0
            row.update(outcome=y, probability=p, market_at_forecast=f.get('market_at_forecast'), brier_ai=round((p - y) ** 2, 4),
                       brier_market=round((f['market_at_forecast'] - y) ** 2, 4) if f.get('market_at_forecast') is not None else None)
            if settle:
                f.update(status='settled', outcome=y, brier_ai=row['brier_ai'], brier_market=row['brier_market'],
                         settled_at=now.isoformat(timespec='seconds'))
                settled = True
        out.append(row)
    if settled:  # written as the routine writes it (UTF-8, no escaping), so an untouched file round-trips byte for byte
        FORECASTS.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return out


MOVE = 0.08          # market moved this much since the forecast was written
POLY_AGREE = 0.05     # Kalshi and Polymarket agree: within 5 pts of each other
CONSENSUS_GAP = 0.10  # and both sit this far from the AI


def triage(rows: list[dict], forecasts: list[dict]) -> dict[str, list[str]]:
    """Deterministic reasons to re-research each active forecast; empty means leave it alone."""
    by_id = {f['id']: f for f in forecasts}
    out = {}
    for r in rows:
        f = by_id.get(r['id'])
        if not f or r.get('status') not in ('active', 'open') or 'ai' not in r:
            continue
        mid = (r['bid'] + r['ask']) / 2 if r.get('bid') and r.get('ask') else None
        reasons = []
        if r.get('review_due'):
            reasons.append('review date reached')
        if mid is not None and f.get('market_at_forecast') is not None and abs(mid - f['market_at_forecast']) >= MOVE:
            reasons.append(f"market moved {mid - f['market_at_forecast']:+.2f} since the forecast")
        if mid is not None and not (f['low'] <= mid <= f['high']):
            reasons.append(f'market {mid:.2f} outside the band {f["low"]:.2f}-{f["high"]:.2f}')
        ext = r.get('polymarket')
        if mid is not None and ext is not None and abs(ext - mid) <= POLY_AGREE and abs(r['ai'] - (ext + mid) / 2) >= CONSENSUS_GAP:
            reasons.append(f"Kalshi {mid:.2f} and Polymarket {ext:.2f} agree against the AI {r['ai']:.2f}")
        if reasons:
            out[r['id']] = reasons
    return out


def track_record(rows: list[dict]) -> dict:
    settled = [r for r in rows if r.get('outcome') is not None and r.get('brier_ai') is not None]
    paired = [r for r in settled if r.get('brier_market') is not None]
    return {'settled': len(settled), 'mean_brier_ai': sum(r['brier_ai'] for r in settled) / len(settled) if settled else None,
            'paired_with_market': len(paired),
            'ai_beats_market': sum(r['brier_ai'] < r['brier_market'] for r in paired) if paired else None,
            **calibration.score(settled)}


REPORT_KEYS = {'at', 'trigger', 'summary', 'changes', 'notes'}
# Bounds on the pair (#44): the running bot now reads these files from the `data` branch at runtime (lab/predmarkets/forecast_feed.py), so a
# runaway file must not reach it. forecasts.json is 11 KB with 6 rows today; settled rows are kept as the track
# record, so the byte and row bounds leave years of room. Each active forecast costs Kalshi (and Polymarket) calls
# every scan cycle; the forecaster keeps up to 40 active (owner, 2026-11-14; ops/jobs/forecaster.py MAX_ACTIVE).
MAX_FORECAST_BYTES = 1_000_000
MAX_REVIEW_BYTES = 100_000
MAX_ROWS = 2_000
MAX_ACTIVE = 40
# The routine rounds `at` up (18:20 on an 18:11 commit). An `at` further ahead than this is refused against the clock
# of whoever reads the pair: the image build (check_files) and the runtime feed at each fetch (lab/predmarkets/forecast_feed.py).
FUTURE_SKEW = timedelta(hours=1)


def review_time(report: dict) -> datetime:
    """``last_review.json``'s ``at`` as an aware datetime (ValueError/TypeError/AttributeError if it is not one)."""
    at = datetime.fromisoformat(report['at'].replace('Z', '+00:00'))
    if at.tzinfo is None:
        raise ValueError('at needs a timezone (UTC ISO, e.g. 2026-09-27T18:20:00Z)')
    return at


def future_problem(at: datetime, now: datetime) -> str | None:
    """Why a review dated ``at`` cannot be used at ``now`` (more than ``FUTURE_SKEW`` ahead), else None."""
    if at > now + FUTURE_SKEW:
        stamp = lambda t: t.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')  # noqa: E731
        return (f'last_review.json: at {stamp(at)} is in the future (more than '
                f'{FUTURE_SKEW.total_seconds() / 3600:g} h after {stamp(now)})')
    return None


def check_texts(forecasts: str | bytes, report: str | bytes) -> list[str]:
    """Problems in the pair the forecast routine commits to the `data` branch without a PR (forecasts.json, last_review.json),
    given as file contents. The image build (``check_files``, `--check`) and the running bot's runtime feed
    (lab/predmarkets/forecast_feed.py) apply these same rules, so a pair the build would refuse never trades at runtime."""
    problems = []
    try:
        if len(forecasts) > MAX_FORECAST_BYTES:
            raise ValueError(f'{len(forecasts)} bytes, over the {MAX_FORECAST_BYTES:,}-byte bound')
        rows = json.loads(forecasts.decode('utf-8') if isinstance(forecasts, bytes) else forecasts)
        if not isinstance(rows, list) or not all(isinstance(f, dict) for f in rows):
            raise ValueError('must be a list of forecast objects')
        problems += validate(rows)
        if len(rows) > MAX_ROWS:
            problems.append(f'forecasts.json: {len(rows)} rows, over the {MAX_ROWS} bound')
        active = sum(1 for f in rows if f.get('status') == 'active')
        if active > MAX_ACTIVE:
            problems.append(f'forecasts.json: {active} active forecasts, over the {MAX_ACTIVE} bound')
    except Exception as e:  # validate() on a malformed row (a string probability, a non-dict source) raises too
        problems.append(f'forecasts.json: {e}' if isinstance(e, ValueError) else f'forecasts.json: {type(e).__name__}: {e}')
    try:
        if len(report) > MAX_REVIEW_BYTES:
            raise ValueError(f'{len(report)} bytes, over the {MAX_REVIEW_BYTES:,}-byte bound')
        doc = json.loads(report.decode('utf-8') if isinstance(report, bytes) else report)
        if not isinstance(doc, dict) or not REPORT_KEYS <= set(doc):
            problems.append(f'last_review.json: needs the keys {sorted(REPORT_KEYS)}')
        else:
            if not (isinstance(doc['changes'], list) and isinstance(doc['notes'], list)
                    and all(isinstance(x, str) for x in doc['changes'] + doc['notes'])):
                problems.append('last_review.json: changes and notes must be lists of strings')
            try:
                review_time(doc)
            except (ValueError, TypeError, AttributeError) as e:
                problems.append(f'last_review.json: bad at ({e})')
    except Exception as e:  # not only ValueError: deep nesting under the byte bound raises RecursionError (#44 review)
        problems.append(f'last_review.json: {e}' if isinstance(e, ValueError)
                        else f'last_review.json: {type(e).__name__}: {e}')
    return problems


def check_files(forecasts=FORECASTS, now: datetime | None = None) -> list[str]:
    """Problems in the two files the forecast routine commits to the `data` branch (``check_texts``), and an ``at`` more than
    ``FUTURE_SKEW`` after ``now`` (default: the clock). The production image build runs this (`--check`), so the copy
    baked into the image, the bot's fallback, is always a valid pair, and its ``at`` was judged against the build's
    clock as a fetched copy's is against its fetch: a far-future ``at`` cannot be baked, then outrank a newer copy
    once the clock catches up (#44 review)."""
    texts = []
    for path in (forecasts, forecasts.parent / 'last_review.json'):
        try:
            texts.append(path.read_bytes())
        except OSError as e:
            return [f'{path.name}: {e}']
    problems = check_texts(*texts)
    if problems:
        return problems
    early = future_problem(review_time(json.loads(texts[1])), now or datetime.now(timezone.utc))
    return [early] if early else []


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lab.predmarkets.forecast_review')
    ap.add_argument('--settle', action='store_true')
    ap.add_argument('--triage', action='store_true')
    ap.add_argument('--check', action='store_true',
                    help='validate forecasts.json and last_review.json only (no network); the Docker build runs this')
    a = ap.parse_args(argv)
    if a.check:
        problems = check_files()
        print('INVALID forecast files:\n  ' + '\n  '.join(problems) if problems else 'forecast files ok')
        raise SystemExit(1 if problems else 0)
    problems = validate(json.loads(FORECASTS.read_text()))
    if problems:
        print('INVALID forecasts.json:\n  ' + '\n  '.join(problems))
        raise SystemExit(1)
    rows = review(a.settle)
    for r in rows:
        print(json.dumps(r))
    print('TRACK RECORD', json.dumps(track_record(rows)))
    if a.triage:
        needed = triage(rows, json.loads(FORECASTS.read_text()))
        print('TRIAGE', json.dumps(needed) if needed else 'none: no forecast needs research unless news or a data release changed it')


if __name__ == '__main__':
    main()
