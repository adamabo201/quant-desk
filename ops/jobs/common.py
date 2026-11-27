"""The shared run loop of the routine jobs (``ops/jobs/``): triggers, the daily LLM budget and the one-call cap.

A job is three pure parts: ``load()`` fetches its inputs, ``triggers(inputs)`` returns what fired (deterministic, no
network, no AI), ``prompt(inputs, fired)`` builds the one prompt. ``run_job`` then:

1. Nothing fired -> a 0-token row in ``job_runs`` (status ``idle``) and exit 0. Most runs end here. Fired checks
   that need no judgment (``needs_llm``) -> ``checked``, still 0 tokens.
2. Something fired -> the daily ceiling ``LAB_DAILY_LLM_BUDGET_USD`` (default 1.00) is checked against what
   ``job_runs`` has spent today (UTC) plus this call's worst case (prompt estimate + ``max_tokens``, output price).
   Over it -> status ``budget_skip``, no call, exit 0. The breaker trips before any spend, never after.
3. Otherwise exactly one LLM call (``OneCall`` refuses a second), ``max_tokens`` capped at ``HARD_MAX_TOKENS``, and
   its real usage and cost logged. No API key -> status ``no_llm``: the triggers and prompt are still recorded.

Every ``job_runs`` row carries a ``run_id``; the rows a job writes after its call at the same ``now`` (``acted``,
``rejected``, ``act_error``, ...) inherit it, so an answer links to what was done with it. A call row also records
``latency_ms``, ``fallback`` (why AI Studio did not answer: its error class, HTTP code and Google's status word, never
a message or key) and ``prompt_hash``, the key of the prompt kept in ``llm_prompts`` (secret values and e-mail
addresses redacted; at most ``PROMPT_KEEP_DAYS`` days and ``PROMPT_KEEP_ROWS`` rows, except the jobs in
``PROMPT_KEEP_LONG``, kept longer for their journal). An AI Studio answer costs 0 while
``LAB_LLM_AISTUDIO_FREE`` is not ``0`` (the free tier); the breaker still prices its worst case at the paid rate.

What a job writes after the call happens only with ``--apply`` (CLI) or in the scheduler (``LAB_ROUTINE_APPLY=0``
turns that off); a dry run still logs to ``job_runs``. No job places an order. Fired checks are ``anomalies`` rows,
and the Live Control Tower (#1220, ``control_tower.py``) is the one place they are shown on GitHub. ``job_runs`` lives in ``desk.sqlite`` but is
created here (``IF NOT EXISTS``), not as a numbered migration, so it cannot collide with ADR 0028 steps 4/5.

Env: ``LAB_LLM_PROVIDER`` (``anthropic`` default, ``openai`` for any OpenAI-compatible endpoint, ``gemini`` for Google
AI Studio with Vertex AI behind its 429, or ``vertex`` for Vertex AI alone; see ``LLMConfig.from_env``),
``LAB_LLM_BASE_URL``, ``LAB_LLM_API_KEY`` (falls back to ``ANTHROPIC_API_KEY``/``OPENAI_API_KEY``), ``LAB_LLM_MODEL``
(default ``claude-sonnet-5-5``), ``LAB_LLM_MAX_TOKENS`` (default 1024), ``LAB_LLM_USD_PER_MTOK_IN``/``_OUT`` (defaults:
the model's ``PRICES_BY_MODEL`` row, else the provider's ``PRICES`` row; set them when the model is in neither),
``LAB_LLM_EFFORT`` (Claude's effort, default ``ANTHROPIC_EFFORT``). Per job, ``LAB_LLM_MODEL_<JOB>`` and
``LAB_LLM_EFFORT_<JOB>`` (the job name upper-cased, e.g. ``LAB_LLM_MODEL_FORECASTER``) win over the desk-wide ones.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import uuid
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lab.core import desk_db  # noqa: E402

DEFAULT_BUDGET_USD = 1.00
DEFAULT_MODEL = 'claude-sonnet-5-5'
# Google's current Flash (aistudio.google.com/docs/deprecations, read 2026-11-11: gemini-3.5-flash is gone from AI Studio).
GEMINI_MODEL = 'gemini-3.6-flash'
# Vertex AI retires Gemini 3.6 Flash on 2026-11-19 and names 3.8 Flash its successor (Vertex model page, read
# 2026-11-11), so the fallback defaults to 3.8 Flash, at the same list price; LAB_LLM_MODEL or LAB_LLM_VERTEX_MODEL
# set the Vertex model instead.
GEMINI_VERTEX_MODEL = 'google/gemini-3.8-flash'
GEMINI_REASONING = 'low'  # Gemini counts its reasoning in max_tokens: at the default a brief was cut off mid-JSON and refused
# Claude Sonnet 5.5 always thinks, and its thinking counts against max_tokens: low effort keeps a short job's
# answer inside the cap (risk review of #3158; production also raises LAB_LLM_MAX_TOKENS).
ANTHROPIC_EFFORT = 'low'
# The effort levels Claude accepts (Opus 5.5 takes all five; it cannot turn thinking off). Anything else falls back to
# ANTHROPIC_EFFORT, the cheapest, so a typo in an env var never makes a call dearer.
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
GEMINI_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta/openai'
METADATA_TOKEN = 'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token'
KEY_ENV = {'anthropic': 'ANTHROPIC_API_KEY', 'openai': 'OPENAI_API_KEY', 'gemini': 'GEMINI_API_KEY'}
# USD per million tokens (input, output) when LAB_LLM_USD_PER_MTOK_IN/_OUT are unset: the default models' list prices.
# AI Studio's free tier costs nothing and its answers are logged at 0 (LAB_LLM_AISTUDIO_FREE), but the breaker prices
# every worst case at the paid rate, since the same call may fall over to paid Vertex.
# Gemini 3.6/3.8 Flash: $0.75/$3.75 through 2026-12-31, $1.50/$7.50 from GEMINI_PRICE_STEP, the same on Vertex AI's
# global endpoint (aistudio.google.com/docs/pricing and cloud.google.com/vertex-ai/generative-ai/pricing, read
# 2026-11-13; output includes thinking tokens). Batch mode is half that with a 24 h target, but not on AI Studio's free
# tier for these models, and no job here can wait a day, so the jobs stay on standard calls (#2472).
# Claude Sonnet 5.5 (DEFAULT_MODEL): $2/$10 (Anthropic's model table, read 2026-11-21).
PRICES = {'anthropic': (2.0, 10.0), 'openai': (3.0, 15.0), 'gemini': (0.75, 3.75), 'vertex': (0.75, 3.75)}
# Per Claude model (Anthropic's model table, read 2026-11-21): a known model is priced here whatever the provider row
# or LAB_LLM_USD_PER_MTOK_* say, so a per-job model (LAB_LLM_MODEL_<JOB>) is never priced at another model's rate.
PRICES_BY_MODEL = {'claude-sonnet-5-5': (2.0, 10.0), 'claude-opus-5-5': (4.0, 20.0), 'claude-haiku-5-5': (0.10, 0.50)}
# The desk's monthly share of the owner's Claude API credit (docs/decisions/LEDGER.md, 2026-11-27, #3690; was the
# whole $200 from 2026-11-21): what Settings measures the month against.
# The daily breaker (LAB_DAILY_LLM_BUDGET_USD) is what bounds spend; this is a yardstick, not a cap.
MONTHLY_CREDIT_USD = 25.0
GEMINI_PRICE_STEP = (date(2027, 1, 1), (1.50, 7.50))
DEFAULT_MAX_TOKENS = 1024
HARD_MAX_TOKENS = 4096
CHARS_PER_TOKEN = 3          # conservative: overestimates prompt tokens, so the breaker trips early rather than late
TIMEOUT_S = 60
PROMPT_KEEP_DAYS = 14        # llm_prompts keeps a prompt this long after its last use ...
PROMPT_KEEP_ROWS = 500       # ... and at most this many prompts, the most recently used
PROMPT_KEEP_LONG = {'desk_ideas': 400}  # days: the ideas journal joins each scored idea to its prompt (#2483);
# one call a weekday, so about 260 prompts a year, outside the row cap above
PROMPT_MAX_CHARS = 60_000    # a longer prompt is stored cut; ``chars`` keeps its full length
SECRET_NAME = re.compile(r'KEY|TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIALS', re.I)
EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')

SCHEMA = """CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    day         TEXT NOT NULL,
    status      TEXT NOT NULL,
    triggers    TEXT NOT NULL,
    model       TEXT,
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0,
    output      TEXT,
    run_id      TEXT,
    latency_ms  INTEGER,
    fallback    TEXT,
    prompt_hash TEXT
) STRICT"""
# Added after job_runs first shipped: connect() adds the ones an older table lacks.
RUN_COLUMNS = (('run_id', 'TEXT'), ('latency_ms', 'INTEGER'), ('fallback', 'TEXT'), ('prompt_hash', 'TEXT'))
PROMPTS = """CREATE TABLE IF NOT EXISTS llm_prompts (
    prompt_hash TEXT PRIMARY KEY,
    job         TEXT NOT NULL,
    first_at    TEXT NOT NULL,
    last_at     TEXT NOT NULL,
    chars       INTEGER NOT NULL,
    system      TEXT NOT NULL,
    prompt      TEXT NOT NULL
) STRICT"""
ANOMALIES = """CREATE TABLE IF NOT EXISTS anomalies (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    at          TEXT NOT NULL,
    check_name  TEXT NOT NULL,
    subject     TEXT NOT NULL,
    detail      TEXT NOT NULL CHECK (json_valid(detail))
) STRICT"""


def connect(db: Path | None = None) -> sqlite3.Connection:
    con = desk_db.connect(db)
    con.execute(SCHEMA)
    con.execute(ANOMALIES)
    con.execute(PROMPTS)
    have = {r[1] for r in con.execute('PRAGMA table_info(job_runs)')}
    for name, kind in RUN_COLUMNS:
        if name not in have:
            con.execute(f'ALTER TABLE job_runs ADD COLUMN {name} {kind}')
    return con


def spent_today(con: sqlite3.Connection, day: str) -> float:
    return float(con.execute('SELECT COALESCE(SUM(cost_usd), 0) FROM job_runs WHERE day = ?', (day,)).fetchone()[0])


def new_run_id() -> str:
    return uuid.uuid4().hex[:16]


def log_run(con: sqlite3.Connection, job: str, now: datetime, status: str, fired: list[str], model: str | None = None,
            tokens_in: int = 0, tokens_out: int = 0, cost: float = 0.0, output: str | None = None, *,
            run_id: str | None = None, latency_ms: int | None = None, fallback: str | None = None,
            prompt_hash: str | None = None) -> str:
    """One ``job_runs`` row; returns its ``run_id`` (a new one unless given)."""
    run_id = run_id or new_run_id()
    with con:
        con.execute('INSERT INTO job_runs(job, started_at, day, status, triggers, model, tokens_in, tokens_out, '
                    'cost_usd, output, run_id, latency_ms, fallback, prompt_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (job, now.isoformat(timespec='seconds'), now.date().isoformat(), status, json.dumps(fired),
                     model, tokens_in, tokens_out, cost, output, run_id, latency_ms, fallback, prompt_hash))
    return run_id


def redact(text: str, env: dict | None = None) -> str:
    """``text`` with the value of every secret-named env var (``*KEY*``, ``*TOKEN*``, ``*SECRET*``, ...; 8+ characters)
    and every e-mail address replaced by a marker."""
    env = os.environ if env is None else env
    for name, value in env.items():
        if value and len(value) >= 8 and SECRET_NAME.search(name) and value in text:
            text = text.replace(value, f'[redacted:{name}]')
    return EMAIL.sub('[email]', text)


def save_prompt(con: sqlite3.Connection, job: str, now: datetime, system: str, prompt: str,
                env: dict | None = None) -> str:
    """Keep the redacted prompt under its hash, prune ``llm_prompts`` to its bounds, return the hash."""
    system, prompt = redact(system, env), redact(prompt, env)
    digest = hashlib.sha256(f'{system}\n\n{prompt}'.encode()).hexdigest()[:16]
    at = now.isoformat(timespec='seconds')
    cutoff = (now - timedelta(days=PROMPT_KEEP_DAYS)).isoformat(timespec='seconds')
    with con:
        con.execute('INSERT INTO llm_prompts(prompt_hash, job, first_at, last_at, chars, system, prompt) '
                    'VALUES (?,?,?,?,?,?,?) ON CONFLICT(prompt_hash) DO UPDATE SET last_at = excluded.last_at',
                    (digest, job, at, at, len(prompt), system[:PROMPT_MAX_CHARS], prompt[:PROMPT_MAX_CHARS]))
        kept = sorted(PROMPT_KEEP_LONG)
        marks = ','.join('?' * len(kept))
        con.execute(f'DELETE FROM llm_prompts WHERE last_at < ? AND job NOT IN ({marks})', (cutoff, *kept))
        con.execute(f'DELETE FROM llm_prompts WHERE job NOT IN ({marks}) AND prompt_hash NOT IN (SELECT prompt_hash FROM '
                    f'llm_prompts WHERE job NOT IN ({marks}) ORDER BY last_at DESC LIMIT ?)', (*kept, *kept, PROMPT_KEEP_ROWS))
        for name, days in PROMPT_KEEP_LONG.items():
            con.execute('DELETE FROM llm_prompts WHERE job = ? AND last_at < ?',
                        (name, (now - timedelta(days=days)).isoformat(timespec='seconds')))
    return digest


@dataclass
class LLMConfig:
    provider: str = 'anthropic'
    base_url: str = ''
    api_key: str = ''
    model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    usd_in: float = 3.0
    usd_out: float = 15.0
    budget_usd: float = DEFAULT_BUDGET_USD
    vertex_project: str = ''
    vertex_region: str = 'global'
    vertex_model: str = ''
    aistudio_free: bool = True  # AI Studio's free tier: its answers cost 0 (LAB_LLM_AISTUDIO_FREE=0 prices them)
    effort: str = ANTHROPIC_EFFORT  # Claude's output_config.effort (LAB_LLM_EFFORT[_<JOB>])

    @property
    def ready(self) -> bool:
        """A call can be made: a key, or (``gemini``/``vertex``) a Vertex project, whose token needs no key."""
        return bool(self.api_key) or (self.provider in ('gemini', 'vertex') and bool(self.vertex_project))

    @property
    def vertex_url(self) -> str:
        host = 'aiplatform.googleapis.com' if self.vertex_region == 'global' else f'{self.vertex_region}-aiplatform.googleapis.com'
        return (f'https://{host}/v1/projects/{self.vertex_project}/locations/{self.vertex_region}'
                '/endpoints/openapi/chat/completions')

    @classmethod
    def from_env(cls, env: dict | None = None, today: date | None = None, job: str | None = None) -> 'LLMConfig':
        """The endpoint from the environment, for ``job`` when given: ``LAB_LLM_MODEL_<JOB>`` and
        ``LAB_LLM_EFFORT_<JOB>`` (``job`` upper-cased) win over ``LAB_LLM_MODEL`` and ``LAB_LLM_EFFORT``. A model in
        ``PRICES_BY_MODEL`` takes that price; any other takes ``LAB_LLM_USD_PER_MTOK_*`` or the provider's row. ``LAB_LLM_PROVIDER`` is ``anthropic`` (default), ``openai`` (any
        OpenAI-compatible endpoint: ``LAB_LLM_BASE_URL`` or ``OPENAI_BASE_URL``) or ``gemini`` (Google AI Studio's
        OpenAI-compatible layer, ``GEMINI_BASE_URL``, key ``GEMINI_API_KEY``, model ``GEMINI_MODEL`` unless
        ``LAB_LLM_MODEL`` says otherwise, priced at its list price on ``today`` (UTC) unless ``LAB_LLM_USD_PER_MTOK_*`` say otherwise, so
        the breaker still bounds a paid tier). Fallback: the default provider with no Anthropic key but a
        ``GEMINI_API_KEY`` runs on Gemini instead of logging ``no_llm``. It is chosen before the call, so a run still
        makes at most one call; a failed call is never retried on the other provider.

        Vertex AI: with ``LAB_LLM_VERTEX_PROJECT`` set, a ``gemini`` call that AI Studio fails with any HTTP error
        (429, 4xx, 5xx), network error or timeout goes once to Vertex AI's OpenAI-compatible endpoint in that
        project, inside the same transport call, so ``OneCall`` still sees one call. An error from Vertex itself is not retried.
        ``vertex`` (or ``gemini`` without a key) goes straight there. ``LAB_LLM_VERTEX_REGION`` defaults to ``global``,
        ``LAB_LLM_VERTEX_MODEL`` to ``GEMINI_VERTEX_MODEL``
        (``google/<model>`` when ``LAB_LLM_MODEL`` is set). No key: the token is the VM service account's, from the metadata
        server, or ``LAB_LLM_VERTEX_TOKEN`` (local runs: ``gcloud auth print-access-token``)."""
        env = os.environ if env is None else env
        provider = env.get('LAB_LLM_PROVIDER', 'anthropic').lower()
        key = env.get('LAB_LLM_API_KEY') or env.get(KEY_ENV.get(provider, 'OPENAI_API_KEY'), '')
        if provider == 'anthropic' and not key and env.get('GEMINI_API_KEY') and not env.get('LAB_LLM_BASE_URL'):
            provider, key = 'gemini', env['GEMINI_API_KEY']
        if provider == 'gemini':
            key = key or env.get('OPENAI_API_KEY', '')
        if provider == 'vertex':
            key = ''
        base = env.get('LAB_LLM_BASE_URL') or {
            'anthropic': 'https://api.anthropic.com',
            'gemini': env.get('GEMINI_BASE_URL') or GEMINI_BASE_URL,
        }.get(provider) or env.get('OPENAI_BASE_URL') or 'https://api.openai.com'
        price = PRICES.get(provider, PRICES['anthropic'])
        google = provider in ('gemini', 'vertex')
        if google and (today or datetime.now(timezone.utc).date()) >= GEMINI_PRICE_STEP[0]:
            price = GEMINI_PRICE_STEP[1]
        own = job.upper() if job else None
        model = ((own and env.get(f'LAB_LLM_MODEL_{own}')) or env.get('LAB_LLM_MODEL')
                 or (GEMINI_MODEL if google else DEFAULT_MODEL))
        effort = ((own and env.get(f'LAB_LLM_EFFORT_{own}')) or env.get('LAB_LLM_EFFORT') or ANTHROPIC_EFFORT).lower()
        usd_in = float(env.get('LAB_LLM_USD_PER_MTOK_IN', price[0]))
        usd_out = float(env.get('LAB_LLM_USD_PER_MTOK_OUT', price[1]))
        if model in PRICES_BY_MODEL:
            usd_in, usd_out = PRICES_BY_MODEL[model]
        return cls(provider=provider, base_url=base.rstrip('/'), api_key=key, model=model,
                   vertex_project=env.get('LAB_LLM_VERTEX_PROJECT', '') if google else '',
                   vertex_region=env.get('LAB_LLM_VERTEX_REGION') or 'global',
                   vertex_model=env.get('LAB_LLM_VERTEX_MODEL') or (f'google/{model}' if env.get('LAB_LLM_MODEL')
                                                                    else GEMINI_VERTEX_MODEL),
                   max_tokens=min(int(env.get('LAB_LLM_MAX_TOKENS', DEFAULT_MAX_TOKENS)), HARD_MAX_TOKENS),
                   usd_in=usd_in, usd_out=usd_out,
                   budget_usd=float(env.get('LAB_DAILY_LLM_BUDGET_USD', DEFAULT_BUDGET_USD)),
                   aistudio_free=env.get('LAB_LLM_AISTUDIO_FREE', '1') != '0',
                   effort=effort if effort in EFFORTS else ANTHROPIC_EFFORT)

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        return (tokens_in * self.usd_in + tokens_out * self.usd_out) / 1e6

    def worst_case(self, prompt: str) -> float:
        return self.cost(len(prompt) // CHARS_PER_TOKEN + 1, self.max_tokens)


def chat_url(base: str) -> str:
    """The chat-completions URL of an OpenAI-compatible base: ``<base>/chat/completions`` when the base already ends in
    its version path (Google's ``.../v1beta/openai``, or ``.../v1``), else ``<base>/v1/chat/completions``."""
    base = base.rstrip('/')
    return f'{base}/chat/completions' if base.endswith(('/openai', '/v1')) else f'{base}/v1/chat/completions'


def _post(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json', **headers})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.load(r)


def _chat(data: dict) -> tuple[str, int, int]:
    u = data.get('usage', {})
    return (data['choices'][0]['message']['content'] or '', int(u.get('prompt_tokens', 0)),
            int(u.get('completion_tokens', 0)))


def vertex_token(env: dict | None = None) -> str:
    """An OAuth access token for Vertex AI: ``LAB_LLM_VERTEX_TOKEN``, else the VM service account's from the
    metadata server."""
    env = os.environ if env is None else env
    if env.get('LAB_LLM_VERTEX_TOKEN'):
        return env['LAB_LLM_VERTEX_TOKEN']
    req = urllib.request.Request(METADATA_TOKEN, headers={'Metadata-Flavor': 'Google'})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)['access_token']


def fallback_reason(err: BaseException) -> str:
    """Why AI Studio did not answer, safe to store: the error class, the HTTP code and Google's status word
    (``aistudio HTTPError 429 RESOURCE_EXHAUSTED``), or the class of a network error's cause. Never a message, URL
    or key."""
    if isinstance(err, urllib.error.HTTPError):
        try:
            status = str((json.loads(err.read() or b'{}').get('error') or {}).get('status') or '')
        except Exception:  # no body, or not Google's JSON error: the code alone
            status = ''
        return f'aistudio HTTPError {err.code}' + (f' {status}' if re.fullmatch(r'[A-Z_]{1,40}', status) else '')
    if isinstance(err, urllib.error.URLError) and isinstance(err.reason, BaseException):
        return f'aistudio URLError {type(err.reason).__name__}'
    return f'aistudio {type(err).__name__}'


def google_call(cfg: LLMConfig, system: str, prompt: str, post: Callable = _post,
                token: Callable[[], str] = vertex_token,
                response_format: dict | None = None) -> tuple[str, int, int, str, str | None]:
    """``gemini``/``vertex``: AI Studio first (``gemini`` with a key), Vertex AI once on any AI Studio
    HTTP error, network error or timeout (when the Vertex project is set), or when there is no key. The fallback is
    the same call's retry: the one-call cap and the budget see one call, costed at the backend that answered.
    Returns ``(text, input tokens, output tokens, the backend:model that answered, why AI Studio did not or None)``;
    an error from Vertex carries that reason as its ``fallback`` attribute."""
    messages = [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]
    reason = None
    if cfg.provider == 'gemini' and cfg.api_key:
        body = {'model': cfg.model, 'max_tokens': cfg.max_tokens, 'messages': messages, 'reasoning_effort': GEMINI_REASONING}
        if response_format:
            body['response_format'] = response_format
        try:
            return (*_chat(post(chat_url(cfg.base_url), {'Authorization': f'Bearer {cfg.api_key}'}, body)),
                    f'aistudio:{cfg.model}', None)
        except (urllib.error.URLError, TimeoutError, OSError) as err:  # HTTPError (any 4xx/5xx), no route, timeout
            reason = fallback_reason(err)
            sys.stderr.write(f'{reason}: falling back to vertex\n')
            if not cfg.vertex_project:
                raise
    elif cfg.provider == 'gemini':
        reason = 'aistudio skipped: no GEMINI_API_KEY'
    if not cfg.vertex_project:
        raise RuntimeError('vertex: LAB_LLM_VERTEX_PROJECT is not set')
    body = {'model': cfg.vertex_model, 'max_tokens': cfg.max_tokens, 'messages': messages, 'reasoning_effort': GEMINI_REASONING}
    if response_format:
        body['response_format'] = response_format
    try:
        return (*_chat(post(cfg.vertex_url, {'Authorization': f'Bearer {token()}'}, body)), f'vertex:{cfg.vertex_model}',
                reason)
    except Exception as err:  # the run logs it as llm_error, with why AI Studio was skipped
        err.fallback = reason
        raise


def http_call(cfg: LLMConfig, system: str, prompt: str, response_format: dict | None = None) -> tuple:
    """One request to the configured endpoint: ``(text, input tokens, output tokens)``, plus the backend that
    answered for ``gemini``/``vertex``."""
    if cfg.provider in ('gemini', 'vertex'):
        return google_call(cfg, system, prompt, response_format=response_format)
    if cfg.provider == 'anthropic':
        url = f'{cfg.base_url}/v1/messages'
        headers = {'x-api-key': cfg.api_key, 'anthropic-version': '2023-06-01'}
        body = {'model': cfg.model, 'max_tokens': cfg.max_tokens, 'system': system,
                'messages': [{'role': 'user', 'content': prompt}], 'output_config': {'effort': cfg.effort}}
    else:
        url = chat_url(cfg.base_url)
        headers = {'Authorization': f'Bearer {cfg.api_key}'}
        body = {'model': cfg.model, 'max_tokens': cfg.max_tokens,
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]}
        if response_format:
            body['response_format'] = response_format
    data = _post(url, headers, body)
    if cfg.provider == 'anthropic':
        text = ''.join(b.get('text', '') for b in data.get('content', []) if b.get('type') == 'text')
        u = data.get('usage', {})
        return text, int(u.get('input_tokens', 0)), int(u.get('output_tokens', 0))
    return _chat(data)


class CallCapExceeded(RuntimeError):
    """A job tried a second LLM call in one run."""


@dataclass
class OneCall:
    """Wraps the transport so a run can make exactly one call."""
    transport: Callable[..., tuple] = http_call
    calls: int = field(default=0)

    def __call__(self, cfg: LLMConfig, system: str, prompt: str, response_format: dict | None = None) -> tuple:
        if self.calls >= 1:
            raise CallCapExceeded('at most one LLM call per run')
        self.calls += 1
        if response_format is not None:
            try:
                return self.transport(cfg, system, prompt, response_format=response_format)
            except TypeError:
                return self.transport(cfg, system, prompt)
        return self.transport(cfg, system, prompt)


@dataclass
class Result:
    status: str
    fired: list[str]
    output: str | None = None
    cost: float = 0.0
    run_id: str = ''
    prompt_hash: str | None = None  # the key of the prompt in ``llm_prompts`` (a call's answer links to its inputs)


def run_job(job: str, inputs: dict, triggers: Callable[[dict], list[str]], prompt: Callable[[dict, list[str]], str],
            system: str, *, db: Path | None = None, cfg: LLMConfig | None = None, llm: OneCall | None = None,
            now: datetime | None = None, needs_llm: Callable[[list[str]], bool] | None = None,
            response_format: dict | None = None) -> Result:
    """Triggers, then at most one call. ``needs_llm(fired)`` False (checks that act without judgment, e.g. a
    settlement or a repeat anomaly) logs the fired checks as ``checked`` at 0 tokens and makes no call."""
    now = now or datetime.now(timezone.utc)
    cfg = cfg or LLMConfig.from_env(job=job)
    run_id = new_run_id()
    con = connect(db)
    try:
        fired = triggers(inputs)
        if not fired:
            log_run(con, job, now, 'idle', [], run_id=run_id)
            return Result('idle', [], run_id=run_id)
        if needs_llm is not None and not needs_llm(fired):
            log_run(con, job, now, 'checked', fired, run_id=run_id)
            return Result('checked', fired, run_id=run_id)
        text = prompt(inputs, fired)
        if not cfg.ready:
            log_run(con, job, now, 'no_llm', fired, output=text, run_id=run_id)
            return Result('no_llm', fired, text, run_id=run_id)
        digest = save_prompt(con, job, now, system, text)
        spent = spent_today(con, now.date().isoformat())
        if spent + cfg.worst_case(text) > cfg.budget_usd:
            note = f'daily LLM budget: spent ${spent:.4f} + worst case ${cfg.worst_case(text):.4f} > ${cfg.budget_usd:.2f}'
            log_run(con, job, now, 'budget_skip', fired, model=cfg.model, output=note, run_id=run_id, prompt_hash=digest)
            return Result('budget_skip', fired, note, run_id=run_id)
        llm = llm or OneCall()
        started = time.monotonic()
        try:
            answer = llm(cfg, system, text, response_format=response_format)
            out, t_in, t_out = answer[:3]
        except CallCapExceeded:
            raise
        except Exception as e:  # network, HTTP or a malformed answer: logged, never retried in the same run
            log_run(con, job, now, 'llm_error', fired, model=cfg.model, output=f'{type(e).__name__}: {e}', run_id=run_id,
                    latency_ms=round((time.monotonic() - started) * 1000), fallback=getattr(e, 'fallback', None),
                    prompt_hash=digest)
            return Result('llm_error', fired, str(e), run_id=run_id)
        latency = round((time.monotonic() - started) * 1000)
        model = answer[3] if len(answer) > 3 else cfg.model  # gemini/vertex: the backend that answered
        fallback = answer[4] if len(answer) > 4 else None
        cost = 0.0 if cfg.aistudio_free and model.startswith('aistudio:') else cfg.cost(t_in, t_out)
        log_run(con, job, now, 'llm', fired, model=model, tokens_in=t_in, tokens_out=t_out, cost=cost, output=out,
                run_id=run_id, latency_ms=latency, fallback=fallback, prompt_hash=digest)
        return Result('llm', fired, out, cost, run_id, digest)
    finally:
        con.close()


def report(job: str, res: Result) -> int:
    print(f'{job}: {res.status}' + (f' ({", ".join(res.fired)})' if res.fired else '') +
          (f' ${res.cost:.4f}' if res.cost else ''))
    if res.output:
        print(res.output)
    return 0


def get_json(url: str, token_env: str = 'DESK_ANALYST_TOKEN') -> dict | list:
    """GET JSON, with ``token_env``'s value as a Bearer token when it is set."""
    # A named user agent: Cloudflare in front of production refuses Python's default one (error 1010).
    headers = {'User-Agent': 'desk-jobs'}
    if os.environ.get(token_env):
        headers['Authorization'] = f'Bearer {os.environ[token_env]}'
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_S) as r:
        return json.load(r)


DESK = os.environ.get('DESK_URL', 'https://example.com')


def ran_since(con: sqlite3.Connection, job: str, since: datetime) -> bool:
    """A ``job_runs`` row for ``job`` at or after ``since``: the slot was already taken (survives restarts)."""
    return con.execute('SELECT 1 FROM job_runs WHERE job = ? AND started_at >= ? LIMIT 1',
                       (job, since.isoformat(timespec='seconds'))).fetchone() is not None


def extract_json(text: str | None) -> dict | None:
    """The first JSON object in a model answer (bare or inside a code fence), or None."""
    if not text:
        return None
    start = text.find('{')
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            depth += {'{': 1, '}': -1}.get(text[i], 0)
            if depth == 0:
                try:
                    out = json.loads(text[start:i + 1])
                    return out if isinstance(out, dict) else None
                except ValueError:
                    break
        start = text.find('{', start + 1)
    return None


def iso_z(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def log_event(job: str, status: str, error: BaseException | str, db: Path | None = None,
                now: datetime | None = None, run_id: str | None = None) -> Result:
    """One row beside the run: a failure before the call (inputs unreadable) or what the run did after it; the slot is
    then taken and the outcome visible, never retried in the same slot. Unless ``run_id`` is given, the row takes the
    ``run_id`` of ``job``'s newest row at the same ``now`` (the run whose answer it acted on), else a new one."""
    now = now or datetime.now(timezone.utc)
    text = error if isinstance(error, str) else f'{type(error).__name__}: {error}'
    con = connect(db)
    try:
        if run_id is None:
            row = con.execute('SELECT run_id FROM job_runs WHERE job = ? AND started_at = ? AND run_id IS NOT NULL '
                              'ORDER BY id DESC LIMIT 1', (job, now.isoformat(timespec='seconds'))).fetchone()
            run_id = row[0] if row else None
        run_id = log_run(con, job, now, status, [], output=text[:2000], run_id=run_id)
    finally:
        con.close()
    return Result(status, [], text, run_id=run_id)


def record_anomalies(job: str, fired: list[str], details: dict, now: datetime, db: Path | None = None) -> int:
    """One ``anomalies`` row per fired check (``kind:subject``), with its data as JSON; returns the rows written."""
    con = connect(db)
    try:
        with con:
            for check in fired:
                kind, _, subject = check.partition(':')
                con.execute('INSERT INTO anomalies(job, at, check_name, subject, detail) VALUES (?,?,?,?,?)',
                            (job, now.isoformat(timespec='seconds'), kind, subject or '-',
                             json.dumps(details.get(check) or details.get(subject) or {}, default=str)))
    finally:
        con.close()
    return len(fired)


def spend(con: sqlite3.Connection, day: str) -> list[dict]:
    """Per job on ``day``: runs, LLM calls, tokens and USD, from ``job_runs``."""
    return [dict(r) for r in con.execute(
        "SELECT job, COUNT(*) AS runs, SUM(status = 'llm') AS calls, SUM(tokens_in + tokens_out) AS tokens, "
        'ROUND(SUM(cost_usd), 4) AS usd, MAX(started_at) AS last FROM job_runs WHERE day = ? GROUP BY job ORDER BY job',
        (day,))]


def spend_month(con: sqlite3.Connection, month: str) -> list[dict]:
    """``spend`` over a UTC month (``YYYY-MM``): per job, runs, LLM calls, tokens and USD."""
    return [dict(r) for r in con.execute(
        "SELECT job, COUNT(*) AS runs, SUM(status = 'llm') AS calls, SUM(tokens_in + tokens_out) AS tokens, "
        'ROUND(SUM(cost_usd), 4) AS usd, MAX(started_at) AS last FROM job_runs WHERE substr(day, 1, 7) = ? '
        'GROUP BY job ORDER BY job', (month,))]


def month_spend(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    """The current UTC month's LLM spend for Settings and /api/system: ``{month, usd, credit_usd, jobs}``, ``jobs``
    being ``spend_month``'s rows and ``usd`` their total, against ``MONTHLY_CREDIT_USD``."""
    month = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime('%Y-%m')
    jobs = spend_month(con, month)
    return {'month': month, 'usd': round(sum(r['usd'] or 0 for r in jobs), 4), 'credit_usd': MONTHLY_CREDIT_USD,
            'jobs': jobs}


def seen_recently(job: str, fired: list[str], now: datetime, db: Path | None = None, hours: int = 24) -> set[str]:
    """The fired checks ``job`` already recorded as anomalies within ``hours``: a repeat needs no new call."""
    since = (now - timedelta(hours=hours)).isoformat(timespec='seconds')
    con = connect(db)
    try:
        rows = con.execute('SELECT check_name, subject FROM anomalies WHERE job = ? AND at >= ?', (job, since))
        known = {f'{k}:{s}' if s != '-' else k for k, s in rows}
    finally:
        con.close()
    return {f for f in fired if f in known}
