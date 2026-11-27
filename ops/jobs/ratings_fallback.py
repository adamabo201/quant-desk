"""Production's rater (#2478): the stalest name a slot, or with ``RATINGS_BATCH=1`` the book as Message Batches.

The PC rates the whole book every week for free (ops/pc/ratings_local.py). A name whose newest rating is older than
``STALE_DAYS`` means the PC missed it; each run of this job re-rates the oldest such name, one call through
``common.run_job`` (so the daily LLM budget, the prompt log and ``job_runs`` apply), with the same prompt, fact sheet
and check as the PC (``lab.ratings.rater``). A name never rated is left to the PC. On top of the desk-wide budget the
job has its own cap, ``RATINGS_FALLBACK_USD`` ($0.30 a day by default): past it a run logs ``budget_skip`` and calls
nothing. With the PC on, nothing is stale, the run is ``idle`` and costs nothing.

Production stores news only for a few names, so a fallback sheet has the price facts and no headlines or Street
calls; its rating says ``no-coverage`` unless the model is refused for claiming otherwise.

Batch mode (``RATINGS_BATCH=1``, #3163 step 2): the desk's daily rater. Each slot first collects the open Message
Batch (Anthropic's Batches API, half price, through the pinned ``anthropic`` SDK): still running -> a
``batch_pending`` row and nothing else; ended -> every succeeded answer goes through the same ``rater.finish`` check
and is stored, a refused, cut, errored, canceled or expired one stores nothing. Then, with no batch open, it submits
the next one: every name of the book (``universe.csv`` and ``lab.ratings.crypto``) not rated within
``RATINGS_BATCH_STALE_HOURS`` (20), never-rated names first, then the stalest, as many as fit under the job's cap and
the desk-wide budget at their worst case (``BATCH_MAX_TOKENS`` out, at ``BATCH_DISCOUNT`` of the model's
``PRICES_BY_MODEL`` rate). The submit row (``batch_open``) books that worst case in ``cost_usd`` at once, so every
other job's breaker sees it while the batch runs; the collect rewrites the same row to the measured cost (status
``llm``, or ``batch_failed`` when nothing succeeded), so a batch is one ``job_runs`` row, costed once. Each fact sheet
waits in ``rating_batch_sheets`` until its answer is checked. No step waits for the batch: a pass makes at most a
handful of short HTTP calls (``BATCH_TIMEOUT_S``) and building the sheets stops after ``SHEET_BUDGET_S``.

CLI: ``python -m ops.jobs.ratings_fallback [--dry-run]``.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ops.jobs import common

JOB = 'ratings_fallback'
STALE_DAYS = 10
DEFAULT_CAP_USD = 0.30
MAX_TOKENS = 1200
# Batch mode (RATINGS_BATCH=1): room for Claude's low-effort thinking plus the rating JSON. Every request is booked at
# this many output tokens before submit, so a larger value rates fewer names a day under the same cap.
BATCH_MAX_TOKENS = 2048
BATCH_DISCOUNT = 0.5          # the Batches API bills every token at half the Messages API rate
BATCH_STALE_HOURS = 20        # a name rated within this many hours (by the PC or the last batch) is not re-rated
BATCH_MAX_NAMES = 1000        # one batch at most; the book is about 725 names
BATCH_TIMEOUT_S = 60          # each Batches API request; the SDK retries twice
SHEET_BUDGET_S = 900          # building the sheets stops here and the batch goes with the names built so far
ON_DEMAND_LOCK = threading.Lock()  # one "Rate this now" at a time, so two clicks cannot both pass the daily cap
SHEETS = """CREATE TABLE IF NOT EXISTS rating_batch_sheets (
    run_id    TEXT NOT NULL,
    custom_id TEXT NOT NULL,
    sheet     TEXT NOT NULL CHECK (json_valid(sheet)),
    PRIMARY KEY (run_id, custom_id)
) STRICT"""


def cap_usd(env: dict | None = None) -> float:
    env = os.environ if env is None else env
    try:
        return max(0.0, float(env.get('RATINGS_FALLBACK_USD', DEFAULT_CAP_USD)))
    except ValueError:
        return DEFAULT_CAP_USD


def spent_today(con, day: str) -> float:
    row = con.execute('SELECT COALESCE(SUM(cost_usd), 0) FROM job_runs WHERE job = ? AND day = ?', (JOB, day)).fetchone()
    return float(row[0])


def stale(con, now: datetime) -> list[dict]:
    """The newest rating of each name older than ``STALE_DAYS``, oldest first."""
    from lab.ratings import store
    cutoff = (now - timedelta(days=STALE_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    return sorted((r for r in store.newest(con) if r['at'] < cutoff), key=lambda r: (r['at'], r['symbol']))


def triggers(inputs: dict) -> list[str]:
    return [f"stale:{inputs['stale'][0]['symbol']}"] if inputs.get('stale') else []


def prompt(inputs: dict, fired: list[str]) -> str:
    from lab.ratings import rater
    return rater.prompt(inputs['sheet'])


def run(now: datetime | None = None, db: Path | None = None, apply: bool = True, cfg: common.LLMConfig | None = None,
        llm: common.OneCall | None = None, bars=None, env: dict | None = None, client=None) -> common.Result:
    from lab.ratings import rater, store, universe
    if batch_on(env):
        return run_batch(now=now, db=db, apply=apply, cfg=cfg, bars=bars, env=env, client=client)
    now = now or datetime.now(timezone.utc)
    cfg = one_call_config(cfg)
    con = common.connect(db)
    try:
        names = stale(con, now)
        spent = spent_today(con, now.date().isoformat())
    finally:
        con.close()
    if names and spent >= cap_usd(env):
        note = f'{JOB} cap: spent ${spent:.4f} of RATINGS_FALLBACK_USD ${cap_usd(env):.2f} today'
        con = common.connect(db)
        try:
            common.log_run(con, JOB, now, 'budget_skip', triggers({'stale': names}), output=note)
        finally:
            con.close()
        return common.Result('budget_skip', triggers({'stale': names}), note)
    inputs: dict = {'stale': names}
    if names:
        target = names[0]
        rows = {r['symbol']: r for r in universe.load()}
        row = rows.get(target['symbol'], {'symbol': target['symbol'], 'asset': target['asset']})
        if bars is None:
            from lab.data import loaders
            bars = loaders.bars
        try:
            inputs['sheet'] = rater.sheet_for(row, (now - timedelta(hours=12)).date(), bars, [], [], {})
        except Exception as e:  # noqa: BLE001 - no bars: logged, the next run tries again
            return common.log_event(JOB, 'sheet_error', e, db, now)
    res = common.run_job(JOB, inputs, triggers, prompt, rater.SYSTEM, db=db, cfg=cfg, llm=llm, now=now,
                         response_format=answer_format(inputs.get('sheet')))
    if res.status != 'llm':
        return res
    try:
        rating = checked(res, inputs['sheet'], JOB, db, now, cfg)
    except ValueError as e:  # schema.Refused included
        common.log_event(JOB, 'rejected', f'answer refused: {e}', db, now)
        res.output = f'{res.output}\n-> answer refused: {e}'
        return res
    if not apply:
        res.output = f'{res.output}\n(dry run; the rating of {rating["symbol"]} would be stored)'
        return res
    con = common.connect(db)
    try:
        code, answer = store.ingest(con, {'ratings': [rating]}, now)
    finally:
        con.close()
    res.output = f'{res.output}\n-> stored {answer["stored"]} rating ({rating["symbol"]} {rating["rating"]})'
    return res


def one_call_config(cfg: common.LLMConfig | None) -> common.LLMConfig:
    """The rater's config for one Messages call: ``LAB_LLM_*_RATINGS_FALLBACK`` (or the desk's), at least ``MAX_TOKENS``."""
    cfg = cfg or common.LLMConfig.from_env(job=JOB)
    return dataclasses.replace(cfg, max_tokens=min(max(cfg.max_tokens, MAX_TOKENS), common.HARD_MAX_TOKENS))


def answer_format(sheet: dict | None) -> dict:
    """The JSON format of one rating call: the sheet's grammar (``rater.grammar_for``), the contract's without one."""
    from lab.ratings import rater, schema
    return {'type': 'json_schema', 'json_schema': {'name': 'rating', 'schema': rater.grammar_for(sheet)
                                                   if sheet else schema.GRAMMAR}}


def checked(res: common.Result, sheet: dict, job: str, db: Path | None, now: datetime, cfg: common.LLMConfig) -> dict:
    """The answer of one rating call as a validated rating (``rater.finish``, stamped with the model that answered);
    raises ``ValueError`` (``schema.Refused`` included) when it breaks the contract."""
    from lab.ratings import rater, schema
    from ops.jobs import desk_brief
    model = desk_brief.model_of(db, now, job) or cfg.model
    doc = common.extract_json(res.output)
    if doc is None:
        raise schema.Refused('the answer holds no JSON object')
    return rater.finish(json.dumps(doc), sheet, model, [], now)


def rate_now(symbol: str, now: datetime | None = None, db: Path | None = None, cfg: common.LLMConfig | None = None,
             llm: common.OneCall | None = None, bars=None, env: dict | None = None) -> tuple[int, dict]:
    """"Rate this now" (#2941 step D): one stock outside the book, rated by the same prompt, fact sheet and check as
    ``run``, kept by ``lab.ratings.on_demand`` (display only: never in ``ratings``, so never traded). ``(HTTP status,
    answer)``. In order, before any call: the name must be a stock outside ``book()``, the switch on and today's
    ``on_demand.per_day`` calls not used, the fact sheet built (price history found); ``common.run_job`` then checks the
    desk-wide budget at the call's worst case before it calls. One request at a time (``ON_DEMAND_LOCK``): a second
    one while a call runs is refused, so two clicks cannot both pass the cap."""
    from lab.ratings import crypto, on_demand, schema
    if not schema.SYMBOL.match(symbol or '') or symbol in crypto.SYMBOLS or '/' in symbol:
        return 400, {'error': 'bad_symbol', 'reason': 'On-demand ratings take a US stock or ETF ticker.'}
    if symbol in {r['symbol'] for r in book()}:
        return 409, {'error': 'in_book', 'reason': f'{symbol} is in the ratings book: the daily batch rates it.'}
    if not ON_DEMAND_LOCK.acquire(blocking=False):
        return 409, {'error': 'busy', 'reason': 'Another on-demand rating is running; try again in a minute.'}
    try:
        return _rate_now(symbol, now or datetime.now(timezone.utc), db, cfg, llm, bars, env)
    finally:
        ON_DEMAND_LOCK.release()


def _rate_now(symbol, now, db, cfg, llm, bars, env) -> tuple[int, dict]:
    from lab.ratings import on_demand, rater
    con = common.connect(db)
    try:
        left = on_demand.allowance(con, now, env)
    finally:
        con.close()
    if not left['cap']:
        return 503, {'error': 'off', 'reason': 'On-demand ratings are off (RATINGS_ON_DEMAND_PER_DAY is 0).', **left}
    if not left['left']:
        return 429, {'error': 'daily_cap', 'reason': f'All {left["cap"]} on-demand ratings of today (UTC) are used; '
                                                     'the next one is possible after 00:00 UTC.', **left}
    cfg = one_call_config(cfg)
    if bars is None:
        from lab.data import loaders
        bars = loaders.bars
    try:
        sheet = rater.sheet_for({'symbol': symbol, 'asset': 'stock'}, (now - timedelta(hours=12)).date(), bars, [], [], {})
    except Exception as e:  # noqa: BLE001 - no price history for this ticker: refused with the reason, no call
        common.log_event(on_demand.JOB, 'sheet_error', e, db, now)
        return 422, {'error': 'no_bars', 'reason': f'No price history for {symbol}: {type(e).__name__}.', **left}
    inputs = {'symbol': symbol, 'sheet': sheet}
    res = common.run_job(on_demand.JOB, inputs, lambda i: [f'on_demand:{i["symbol"]}'], prompt, rater.SYSTEM, db=db,
                         cfg=cfg, llm=llm, now=now, response_format=answer_format(sheet))
    con = common.connect(db)
    try:
        left = on_demand.allowance(con, now, env)
    finally:
        con.close()
    if res.status == 'budget_skip':
        return 429, {'error': 'budget', 'reason': f'Not called: {res.output}.', **left}
    if res.status == 'no_llm':
        return 503, {'error': 'no_llm', 'reason': 'No model key is set, so no rating can be made.', **left}
    if res.status != 'llm':
        return 502, {'error': 'llm_error', 'reason': f'The model call failed: {common.redact(str(res.output))[:160]}',
                     **left}
    try:
        rating = checked(res, sheet, on_demand.JOB, db, now, cfg)
    except ValueError as e:  # schema.Refused included
        common.log_event(on_demand.JOB, 'rejected', f'answer refused: {e}', db, now)
        return 422, {'error': 'refused', 'reason': f'The answer broke the rating contract: {e}'[:240], **left}
    con = common.connect(db)
    try:
        on_demand.add(con, rating, res.run_id)
    finally:
        con.close()
    return 200, {'stored': True, 'rating': rating, 'label': on_demand.LABEL, 'cost_usd': round(res.cost, 4), **left}


def batch_on(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return env.get('RATINGS_BATCH') == '1'


def stale_hours(env: dict | None = None) -> float:
    env = os.environ if env is None else env
    try:
        return max(0.0, float(env.get('RATINGS_BATCH_STALE_HOURS', BATCH_STALE_HOURS)))
    except ValueError:
        return BATCH_STALE_HOURS


def book() -> list[dict]:
    """Every rated name: the stock universe and the coins, as universe rows."""
    from lab.ratings import crypto, universe
    rows = {r['symbol']: r for r in universe.load()}
    rows.update({c: {'symbol': c, 'asset': 'crypto'} for c in crypto.SYMBOLS})
    return list(rows.values())


def due(con, now: datetime, rows: list[dict], hours: float) -> list[dict]:
    """The names of ``rows`` not rated within ``hours``: never rated first, then the stalest (by symbol on a tie)."""
    from lab.ratings import store
    newest = {r['symbol']: r['at'] for r in store.newest(con)}
    cutoff = (now - timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%SZ')
    out = [r for r in rows if newest.get(r['symbol'], '') < cutoff]
    return sorted(out, key=lambda r: (newest.get(r['symbol'], ''), r['symbol']))


def batch_cost(model: str, cfg: common.LLMConfig, tokens_in: int, tokens_out: int) -> float:
    """USD of a batch on ``model``: ``BATCH_DISCOUNT`` of its ``PRICES_BY_MODEL`` rate (else ``cfg``'s)."""
    usd_in, usd_out = common.PRICES_BY_MODEL.get(model, (cfg.usd_in, cfg.usd_out))
    return (tokens_in * usd_in + tokens_out * usd_out) / 1e6 * BATCH_DISCOUNT


def request_for(custom_id: str, sheet: dict, cfg: common.LLMConfig):
    """One batch request: ``rater``'s system prompt and user message, the sheet's grammar as Claude's JSON format
    (``anthropic.transform_schema`` moves the bounds Claude does not enforce into descriptions; ``rater.finish``
    still checks them)."""
    import anthropic
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    from lab.ratings import rater
    fmt = {'type': 'json_schema', 'schema': anthropic.transform_schema(rater.grammar_for(sheet))}
    return Request(custom_id=custom_id, params=MessageCreateParamsNonStreaming(
        model=cfg.model, max_tokens=BATCH_MAX_TOKENS, system=rater.SYSTEM,
        messages=[{'role': 'user', 'content': rater.prompt(sheet)}],
        output_config={'effort': cfg.effort, 'format': fmt}))


def worst_case(request, cfg: common.LLMConfig) -> float:
    """The most one request can cost: its whole body as input (``CHARS_PER_TOKEN``), ``BATCH_MAX_TOKENS`` out."""
    chars = len(json.dumps(request['params'], default=str))
    return batch_cost(cfg.model, cfg, chars // common.CHARS_PER_TOKEN + 1, BATCH_MAX_TOKENS)


def make_client(cfg: common.LLMConfig):
    import anthropic
    return anthropic.Anthropic(api_key=cfg.api_key, base_url=cfg.base_url, timeout=BATCH_TIMEOUT_S, max_retries=2)


def open_batch(con) -> dict | None:
    """The job's batch still to collect, from its ``batch_open`` row in ``job_runs``, or None."""
    row = con.execute("SELECT id, run_id, model, cost_usd, output FROM job_runs WHERE job = ? AND status = 'batch_open' "
                      'ORDER BY id DESC LIMIT 1', (JOB,)).fetchone()
    if row is None:
        return None
    return {'row': row[0], 'run_id': row[1], 'model': row[2], 'booked': row[3], 'doc': json.loads(row[4])}


def collect(con, opened: dict, now: datetime, cfg: common.LLMConfig, client, apply: bool) -> tuple[str, str]:
    """Read the open batch: ``(state, note)``, state ``pending``, ``error``, ``lost`` or ``collected``. Ended: every
    answer checked by ``rater.finish`` and stored, the submit row rewritten to the measured cost, the sheets dropped."""
    import anthropic
    from lab.ratings import rater, store
    batch_id = opened['doc']['batch_id']
    try:
        batch = client.messages.batches.retrieve(batch_id)
    except anthropic.NotFoundError:  # results are kept 29 days: past that the booked worst case stays as its cost
        with con:
            con.execute("UPDATE job_runs SET status = 'batch_lost' WHERE id = ?", (opened['row'],))
            con.execute('DELETE FROM rating_batch_sheets WHERE run_id = ?', (opened['run_id'],))
        return 'lost', f'batch {batch_id} is unknown to the Batches API; its booked ${opened["booked"]:.4f} stays'
    except Exception as e:  # noqa: BLE001 - network or HTTP: the row stays open, the next slot reads it again
        return 'error', f'batch {batch_id}: {type(e).__name__}: {e}'[:500]
    if batch.processing_status != 'ended':
        c = batch.request_counts
        return 'pending', (f'batch {batch_id} {batch.processing_status}: {c.processing} processing, '
                           f'{c.succeeded} succeeded, {c.errored} errored')
    sheets = {cid: json.loads(sheet) for cid, sheet in con.execute(
        'SELECT custom_id, sheet FROM rating_batch_sheets WHERE run_id = ?', (opened['run_id'],))}
    model = opened['model'] or cfg.model
    kept, refused, unanswered = [], [], {}
    t_in = t_out = 0
    try:
        for item in client.messages.batches.results(batch_id):
            kind = item.result.type
            if kind != 'succeeded':  # errored, canceled or expired: not billed, nothing stored
                unanswered[kind] = unanswered.get(kind, 0) + 1
                continue
            msg, sheet = item.result.message, sheets.get(item.custom_id)
            u = msg.usage
            t_in += (u.input_tokens or 0) + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0)
            t_out += u.output_tokens or 0
            symbol = sheet['symbol'] if sheet else item.custom_id
            try:
                if sheet is None:
                    raise ValueError('no sheet kept for this answer')
                if msg.stop_reason in ('refusal', 'max_tokens'):
                    raise ValueError(f'stop_reason {msg.stop_reason}')
                doc = common.extract_json(''.join(b.text for b in msg.content if b.type == 'text'))
                if doc is None:
                    raise ValueError('the answer holds no JSON object')
                kept.append(rater.finish(json.dumps(doc), sheet, model, [], now))
            except ValueError as e:  # schema.Refused included
                refused.append(f'{symbol}: {e}'[:160])
    except Exception as e:  # noqa: BLE001 - the results stream broke: nothing stored, the next slot reads it again
        return 'error', f'batch {batch_id} results: {type(e).__name__}: {e}'[:500]
    stored = 0
    if apply:
        for i in range(0, len(kept), store.MAX_BATCH):
            stored += store.ingest(con, {'ratings': kept[i:i + store.MAX_BATCH]}, now)[1].get('stored', 0)
    cost = batch_cost(model, cfg, t_in, t_out)
    doc = {**opened['doc'], 'stored': stored, 'checked': len(kept), 'refused': len(refused), 'unanswered': unanswered,
           'refusals': refused[:20], 'usd': round(cost, 4), 'collected_at': common.iso_z(now), 'dry_run': not apply}
    with con:
        con.execute('UPDATE job_runs SET status = ?, tokens_in = ?, tokens_out = ?, cost_usd = ?, output = ? WHERE id = ?',
                    ('llm' if t_in or t_out else 'batch_failed', t_in, t_out, cost, json.dumps(doc), opened['row']))
        con.execute('DELETE FROM rating_batch_sheets WHERE run_id = ?', (opened['run_id'],))
    return 'collected', (f'batch {batch_id}: stored {stored} of {len(kept)} checked ratings, {len(refused)} refused, '
                         f'{sum(unanswered.values())} unanswered, ${cost:.4f} (booked ${opened["booked"]:.4f})')


def _joined(*parts: str) -> str:
    return '\n'.join(p for p in parts if p)


def run_batch(now: datetime | None = None, db: Path | None = None, apply: bool = True,
              cfg: common.LLMConfig | None = None, client=None, bars=None, env: dict | None = None,
              rows: list[dict] | None = None, clock=time.monotonic) -> common.Result:
    """One slot of batch mode: collect the open batch, then submit the next one (the module docstring)."""
    from lab.ratings import rater
    now = now or datetime.now(timezone.utc)
    cfg = cfg or common.LLMConfig.from_env(job=JOB)
    ready = cfg.ready and cfg.provider == 'anthropic'
    con = common.connect(db)
    con.execute(SHEETS)
    try:
        opened, note = open_batch(con), ''
        if opened is not None:
            fired = [f'batch:{opened["doc"]["batch_id"]}']
            if not ready:
                note = 'a batch is open and no Anthropic key is set to collect it'
                common.log_run(con, JOB, now, 'no_llm', fired, output=note)
                return common.Result('no_llm', fired, note)
            client = client or make_client(cfg)
            state, note = collect(con, opened, now, cfg, client, apply)
            if state in ('pending', 'error'):
                status = f'batch_{state}'
                common.log_run(con, JOB, now, status, fired, output=note)
                return common.Result(status, fired, note)
        names = due(con, now, book() if rows is None else rows, stale_hours(env))
        if not names:
            common.log_run(con, JOB, now, 'idle', [], output=note or None)
            return common.Result('idle', [], note or None)
        fired = [f'due:{len(names)}']
        if not ready:
            out = _joined(note, f'{len(names)} names due; batch mode needs LAB_LLM_PROVIDER=anthropic and its key')
            common.log_run(con, JOB, now, 'no_llm', fired, output=out)
            return common.Result('no_llm', fired, out)
        day = now.date().isoformat()
        room = min(cap_usd(env) - spent_today(con, day), cfg.budget_usd - common.spent_today(con, day))
        if bars is None:
            from lab.data import loaders
            bars = loaders.bars
        asof = (now - timedelta(hours=12)).date()
        started, booked, built, skipped = clock(), 0.0, [], []
        for row in names[:BATCH_MAX_NAMES]:
            if clock() - started > SHEET_BUDGET_S:
                skipped.append(f'SHEET_BUDGET_S {SHEET_BUDGET_S}s reached')
                break
            try:
                sheet = rater.sheet_for(row, asof, bars, [], [], {})
            except Exception as e:  # noqa: BLE001 - no bars: that name waits for the next batch
                skipped.append(f'{row["symbol"]}: {type(e).__name__}')
                continue
            request = request_for(f'r{len(built)}', sheet, cfg)
            worst = worst_case(request, cfg)
            if booked + worst > room:
                break
            booked += worst
            built.append((request, sheet))
        if not built:
            if skipped:
                out = _joined(note, f'no sheet built: {"; ".join(skipped[:10])}')
                common.log_run(con, JOB, now, 'sheet_error', fired, output=out)
                return common.Result('sheet_error', fired, out)
            out = _joined(note, f'{JOB} batch cap: ${max(room, 0.0):.4f} left today under RATINGS_FALLBACK_USD '
                                f'${cap_usd(env):.2f} and LAB_DAILY_LLM_BUDGET_USD ${cfg.budget_usd:.2f}; '
                                f'{len(names)} names wait')
            common.log_run(con, JOB, now, 'budget_skip', fired, model=cfg.model, output=out)
            return common.Result('budget_skip', fired, out)
        if not apply:
            out = _joined(note, f'dry run: would submit {len(built)} of {len(names)} due names, booked ${booked:.4f}')
            common.log_run(con, JOB, now, 'checked', fired, model=cfg.model, output=out)
            return common.Result('checked', fired, out)
        run_id = common.new_run_id()
        with con:
            con.executemany('INSERT INTO rating_batch_sheets(run_id, custom_id, sheet) VALUES (?,?,?)',
                            [(run_id, r['custom_id'], json.dumps(s)) for r, s in built])
        client = client or make_client(cfg)
        try:
            batch = client.messages.batches.create(requests=[r for r, _ in built])
        except Exception as e:  # noqa: BLE001 - nothing submitted, nothing booked: the next slot tries again
            with con:
                con.execute('DELETE FROM rating_batch_sheets WHERE run_id = ?', (run_id,))
            out = _joined(note, f'{type(e).__name__}: {e}'[:500])
            common.log_run(con, JOB, now, 'llm_error', fired, model=cfg.model, output=out, run_id=run_id)
            return common.Result('llm_error', fired, out, run_id=run_id)
        doc = {'batch_id': batch.id, 'names': len(built), 'due': len(names), 'booked_usd': round(booked, 4),
               'submitted_at': common.iso_z(now), 'skipped': skipped[:20]}
        common.log_run(con, JOB, now, 'batch_open', fired, model=cfg.model, cost=booked, output=json.dumps(doc),
                       run_id=run_id)
        out = _joined(note, f'submitted batch {batch.id}: {len(built)} of {len(names)} due names, booked ${booked:.4f}')
        return common.Result('batch_open', fired, out, booked, run_id)
    finally:
        con.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dry-run', action='store_true', help='call and check, store nothing')
    args = parser.parse_args(argv)
    return common.report(JOB, run(apply=not args.dry_run))


if __name__ == '__main__':
    raise SystemExit(main())
