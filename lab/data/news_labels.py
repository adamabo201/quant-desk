"""Label company news headlines with the local model (qwen3:14b on the owner's PC, docs/operations/local-pc.md).

Each single-ticker Alpaca/Benzinga headline in the cache (`data_alt.load_news`) gets an event type, a direction for
that company (-1, 0, +1) and a materiality (0-3), in batches through Ollama (`local_ideas._post`). Labels are research
data under `data/cache/alt/news_llm/<label set>/` (git-ignored, like every cache) with a manifest naming the model, the
prompt hash and the dates; the label set's name carries the prompt hash, so a changed prompt is a new set, never a
silent overwrite. Look-ahead (docs/operations/local-pc.md "Rules"): a model trained through its cutoff knows what followed older
news, so a feature built on these labels counts only on a holdout after the model's release.

    python -m lab.data.news_labels --experiment llm-news-tone --start 2021-12 --end 2026-10
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from lab.research import local_ideas
from lab.data import alt as data_alt
from lab.paths import EXPERIMENTS

EVENTS = ('earnings', 'guidance', 'mna', 'product', 'legal_regulatory', 'analyst', 'management', 'capital',
          'macro_sector', 'other')
SYSTEM = """You label financial news headlines for a research dataset. For each numbered headline about the named
company, return: event, one of earnings, guidance, mna, product, legal_regulatory, analyst, management, capital
(offerings, buybacks, dividends, debt), macro_sector, other; dir, the headline's direct implication for that company's
stock: 1 good news, -1 bad news, 0 neutral, mixed or unclear; mat, materiality for the stock price: 0 noise (lists,
recaps, 'stocks to watch', price-move reports), 1 minor, 2 notable, 3 major (earnings surprise, guidance change, M&A,
regulatory decision, CEO change). Judge only the headline's own words; do not use anything you know about later
events or the stock's later price. Return one label per headline, in order, with its number."""
SCHEMA = {'type': 'object', 'required': ['labels'], 'properties': {'labels': {'type': 'array', 'items': {
    'type': 'object', 'required': ['i', 'event', 'dir', 'mat'], 'properties': {
        'i': {'type': 'integer'}, 'event': {'type': 'string', 'enum': list(EVENTS)},
        'dir': {'type': 'integer', 'enum': [-1, 0, 1]}, 'mat': {'type': 'integer', 'enum': [0, 1, 2, 3]}}}}}}
PROMPT_HASH = hashlib.sha256((SYSTEM + json.dumps(SCHEMA, sort_keys=True)).encode()).hexdigest()[:8]
BATCH = 25


def label_set(model: str = local_ideas.MODEL) -> str:
    return f"{model.replace(':', '-').replace('/', '-')}-{PROMPT_HASH}"


def folder(name: str) -> Path:
    return data_alt.ALT / 'news_llm' / name


def prompt(items: list[dict]) -> str:
    return '\n'.join(f"{k}. [{it['sym']}] {it['h']}" for k, it in enumerate(items, 1))


def parse(raw: str, items: list[dict]) -> list[dict]:
    """Labels matched to their headlines by number; a missing or malformed label is dropped, never guessed."""
    out = {}
    for lab in json.loads(raw).get('labels', []):
        k = lab.get('i')
        if (isinstance(k, int) and 1 <= k <= len(items) and lab.get('event') in EVENTS
                and lab.get('dir') in (-1, 0, 1) and lab.get('mat') in (0, 1, 2, 3)):
            out[k] = {'id': items[k - 1]['id'], 'event': lab['event'], 'dir': lab['dir'], 'mat': lab['mat']}
    return [out[k] for k in sorted(out)]


def ollama_label(items: list[dict], model: str = local_ideas.MODEL) -> list[dict]:
    doc = local_ideas._post('/api/chat', {
        'model': model, 'stream': False, 'think': False, 'format': SCHEMA, 'keep_alive': '15m',
        'options': {'temperature': 0, 'num_ctx': 4096, 'num_predict': 40 * len(items) + 64},
        'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt(items)}]})
    return parse(doc['message']['content'], items)


def headlines(symbols: list[str], start: str, end: str) -> list[dict]:
    """Single-ticker headlines of the universe in [start month, end month], one row per article id."""
    lo, hi = pd.Period(start, 'M').start_time.tz_localize('UTC'), (pd.Period(end, 'M') + 1).start_time.tz_localize('UTC')
    rows: dict[int, dict] = {}
    for sym in symbols:
        df = data_alt.load_news(sym)
        df = df[(df['n'] == 1) & (df['t'] >= lo) & (df['t'] < hi) & (df['h'].str.len() > 0)]
        for r in df.itertuples():
            rows.setdefault(int(r.id), {'id': int(r.id), 'sym': sym, 'h': ' '.join(str(r.h).split())[:300]})
    return list(rows.values())


def load_labels(name: str) -> pd.DataFrame:
    """Plain append-only JSONL, so a run killed mid-write loses at most its torn last line, which is skipped."""
    path = folder(name) / 'labels.jsonl'
    if not path.exists():
        raise FileNotFoundError(f'no LLM news labels at {path}: run python -m lab.data.news_labels on the PC first')
    rows = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return pd.DataFrame(rows, columns=['id', 'event', 'dir', 'mat']).drop_duplicates('id', keep='last')


def _guarded(label, retries: int = 2, pause: float = 20.0):
    """A batch whose call fails (Ollama restarting, WSL interop dropped) is retried, then skipped and counted:
    its headlines stay unlabelled, so they carry no signal and a later run picks them up."""
    def one(items: list[dict]) -> list[dict] | None:
        for attempt in range(retries + 1):
            try:
                return label(items)
            except Exception:  # noqa: BLE001 - any transport or parse failure skips the batch, never a guess
                if attempt < retries:
                    time.sleep(pause)
        return None
    return one


def run(symbols: list[str], start: str, end: str, *, label=ollama_label, workers: int = 2, log=print,
        pause: float = 20.0) -> dict:
    """Label every headline not yet labelled in this label set; append to the cache and rewrite the manifest."""
    name = label_set()
    out = folder(name)
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'labels.jsonl'
    done = set(load_labels(name)['id']) if path.exists() else set()
    todo = [h for h in headlines(symbols, start, end) if h['id'] not in done]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    t0, labelled, failed = time.time(), 0, 0
    with ThreadPoolExecutor(workers) as pool, open(path, 'a', encoding='utf-8', newline='\n') as fh:
        for k, labs in enumerate(pool.map(_guarded(label, pause=pause), batches), 1):
            if labs is None:
                failed += 1
                continue
            fh.write(''.join(json.dumps(x) + '\n' for x in labs))
            labelled += len(labs)
            fh.flush()
            if k % 40 == 0:
                log(f'{k}/{len(batches)} batches, {labelled} labels, {60 * labelled / (time.time() - t0):.0f}/min')
    secs = time.time() - t0
    manifest = {'label_set': name, 'model': local_ideas.MODEL, 'prompt_hash': PROMPT_HASH, 'batch': BATCH,
                'workers': workers, 'symbols': len(symbols), 'months': [start, end],
                'labelled_now': labelled, 'asked_now': len(todo), 'failed_batches': failed, 'total': len(done) + labelled,
                'seconds': round(secs), 'per_minute': round(60 * labelled / secs) if secs else None,
                'date': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', newline='\n')
    log(json.dumps(manifest))
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--experiment', required=True, help='lab/experiments/<name>.toml whose universe is labelled')
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--limit', type=int, default=0, help='label only the first N symbols (a throughput probe)')
    a = ap.parse_args(argv)
    spec = tomllib.loads((EXPERIMENTS / f'{a.experiment}.toml').read_text())
    syms = [s for s in spec['universe'] if s != spec.get('fixed', {}).get('market', 'SPY')]
    run(syms[:a.limit] if a.limit else syms, a.start, a.end, workers=a.workers)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
