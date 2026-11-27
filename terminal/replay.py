"""Staging idle lifecycle and the shared redaction patterns (docs/operations/staging.md).

The production snapshot (``GET /api/snapshot``) and the staging replay of it were removed on 2026-11-09 (unused: the
staging service never set ``REPLAY``). What is left here is still read:

* **Lifecycle** (staging, ``STAGING=1``). ``Lifecycle`` records ``last_activity`` on authenticated non-health requests
  only (or, under ``STAGING_PUBLIC=1``, any request but ``/healthz`` and ``/health``, since there is no login to authenticate) and says
  when the process may exit: ``STAGING_IDLE_HOURS`` (default 3) after the last activity (no minimum lease after start;
  removed 2026-09-26). The service then exits with code 0, and Cloud Run starts a new instance on the next request
  (scale to zero).
* **Redaction patterns.** ``UUID``, ``ALPACA_ACCOUNT``, ``AUTH_VALUE``, ``EMAIL``, ``PEM``, ``LONG_DIGITS`` and
  ``env_secrets()`` are what ``lab/core/notifications.py`` ``clean_text`` and the scheduler's job-error scrub
  (``terminal/scheduler.py``) redact with. Each rule runs in linear time (``test_replay.RedactionPatterns``).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
import time

REDACTED = '[redacted]'

# ------------------------------------------------------------------ redaction patterns

# The id rules have no word boundaries (\b): an id joined to a word character ("order_<uuid>", "<uuid>_fill",
# "acct_PA3XYZ12345", "7Bearer <token>") is still an id (#424). Each rule is bounded by its own alphabet instead, and
# (#439) stops where a UUID starts (``_UUID_AT``), so ids joined to each other with nothing between them ("<uuid><uuid>",
# "PA…<uuid>", "<email><uuid>") each come out whole. Every look-ahead is bounded, so each rule runs in linear time.
_HEX = '[0-9A-Fa-f]'
_UUID_AT = rf'{_HEX}{{8}}(?:-{_HEX}{{4}}){{3}}-{_HEX}{{12}}'  # a UUID starts here
# A UUID: its hex groups, with any hex joined to either end taken as part of it, so "7<uuid>" or "<uuid>F" is
# replaced whole and a redaction is never left next to a digit. The first group starts where the hex run starts
# (a scan that began there), or is exactly 8 hex where a scan resumes inside a run just after another id. The last
# group stops where another UUID starts, so "<uuid><uuid>" is two ids (#439).
UUID = re.compile(rf'(?:(?<!{_HEX}){_HEX}{{8,}}|{_HEX}{{8}})(?:-{_HEX}{{4}}){{3}}-{_HEX}{{12}}(?:(?!{_UUID_AT}){_HEX})*')
# Alpaca paper account numbers: PA + at least 8 capitals and digits, with a digit among the first 12, wherever the PA
# starts ("acct_PA…", "7PA…"), running to the end of the capitals and digits or to a UUID that starts inside them. A
# longer run is one account too (#439: "PA3XYZ1234567" + "89", or two accounts joined), so that whole token is
# one match. What is not an account is a PA-rooted OCC options symbol, PA + up to 4 more root characters, a real YYMMDD,
# C or P and an 8-digit strike that is not the first group of a UUID, and no capital or digit after it
# (PATH261016C00015000, PANW261016P00350000 stay as they are).
_OPTION = (rf'[0-9A-Z]{{0,4}}[0-9]{{2}}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[CP](?!{_UUID_AT})[0-9]{{8}}'
           r'(?![0-9A-Z])')
_ACCOUNT_HEAD = rf'PA(?!{_OPTION})(?=[0-9A-Z]{{0,11}}[0-9])'
ALPACA_ACCOUNT = re.compile(rf'{_ACCOUNT_HEAD}(?:(?!{_UUID_AT})[0-9A-Z]){{8,}}')
_ID_AT = rf'{_UUID_AT}|{_ACCOUNT_HEAD}(?:(?!{_UUID_AT})[0-9A-Z]){{8}}'  # a UUID or an account starts here
# An auth value after its scheme word, even when the word is joined to what precedes it ("123456789012Bearer <token>").
# A value that ends in a scheme word and is followed by whitespace and another value takes that value too ("Bearer
# <token>Token <token>", #439): the second value lost its scheme word to the first, and a value that merely ends in the
# word ("Bearer abcdefgBearer next") is still redacted whole.
_SCHEME = r'(?:Bearer|Basic|Token)'
_AUTH_CHARS = r'(?:[A-Za-z0-9._~+/%=-]|[^\x00-\x7f\s])'
# Quoted values may hold spaces; an unquoted value is a run of 8+ token characters.
_QUOTED = r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`'''
_AUTH_SPACE = r'(?:\s|%20)+'
AUTH_VALUE = re.compile(rf'(?P<scheme>{_SCHEME}){_AUTH_SPACE}(?:token\s*=\s*)?(?P<value>{_QUOTED}|{_AUTH_CHARS}{{8,}})'
                        rf'(?:(?:(?<=Bearer)|(?<=Basic)|(?<=Token)){_AUTH_SPACE}{_AUTH_CHARS}{{8,}})*', re.I)
# An email (group ``email``): the local part is the whole run of its characters before the "@", or empty right after a
# redaction (an auth value or secret joined to it took the local part, #439). Its characters include every digit the
# long-number rule redacts, so that rule never leaves "[redacted]@domain" for a later pass to find. Its top-level domain
# stops where a UUID or an account starts ("alice@example.com.<uuid>", "alice@example.comPA…"); only where no split of
# the domain allows that ("ALICE@SHOP.PA<id>", "bob@example.SPAPA3…") does the top-level domain keep the capitals and
# digits joined to it, up to a UUID, so the email and that run are redacted together. Another "@domain" joined to it is
# taken too ("alice@example.combob@example.org"). Where there is no email, the rest of the run of local-part characters
# matches instead and is kept as it is: a scan never restarts inside a run it has read, so the rule is linear (#439; it
# was quadratic on a long run without an "@"). A scan only starts inside a run just after an email that ended there.
_LOCAL = r'[\w.%+\-\u0300-\u036f]'
_LETTER = r'(?:[^\W\d_]|[\u0300-\u036f])'
_LABEL = rf'(?:(?!{_UUID_AT})(?:[^\W_]|[-\u0300-\u036f]))+'
_LABELS = rf'{_LABEL}(?:\.{_LABEL})*'
_DOMAIN = (rf'(?:{_LABELS}\.(?:(?!{_ID_AT}){_LETTER}){{2,}}'
           rf'|{_LABELS}\.(?:(?!{_UUID_AT}){_LETTER}){{2,}}(?:(?!{_UUID_AT})[0-9A-Z])*'
           rf'|{_LABELS}(?=\.?{_UUID_AT}))')
_AT = r'(?:@|%40)'
EMAIL = re.compile(rf'(?P<email>(?:{_LOCAL}+|(?<={re.escape(REDACTED)})){_AT}{_DOMAIN}(?:{_AT}{_DOMAIN})*)|{_LOCAL}+')
PEM = re.compile(r'-----BEGIN [^-]*-----.*?-----END [^-]*-----', re.S)
SECRET_ENV = re.compile(r'KEY|SECRET|TOKEN|PASSWORD|PASSPHRASE|CREDENTIAL|PRIVATE')
# Journal text/source only: numeric venue order ids (OKX, Binance), the whole run of digits wherever it sits ("x<digits>",
# "<digits>_fill"), up to a UUID that starts inside it; prices are typed fields.
LONG_DIGITS = re.compile(rf'(?:(?!{_UUID_AT})\d){{12,}}')


def env_secrets(environ=None) -> list[str]:
    """Values (8+ chars) of every environment variable whose name says key, secret, token, password, passphrase,
    credential or private, including the strings inside a JSON credentials value. Longest first."""
    environ = os.environ if environ is None else environ
    found = set()

    def add(v):
        if isinstance(v, str) and len(v.strip()) >= 8:
            found.add(v.strip())
        elif isinstance(v, dict):
            for x in v.values():
                add(x)
        elif isinstance(v, list):
            for x in v:
                add(x)
    for name, value in environ.items():
        if not SECRET_ENV.search(name.upper()) or not value:
            continue
        add(value)
        if value.lstrip()[:1] in '{[':
            try:
                add(json.loads(value))
            except ValueError:
                pass
    return sorted(found, key=len, reverse=True)


# ------------------------------------------------------------------ lifecycle (staging)

IDLE_HOURS_DEFAULT = 3.0


def idle_hours(environ=None) -> float:
    environ = os.environ if environ is None else environ
    try:
        hours = float(environ.get('STAGING_IDLE_HOURS', IDLE_HOURS_DEFAULT))
    except ValueError:
        return IDLE_HOURS_DEFAULT
    return hours if hours > 0 else IDLE_HOURS_DEFAULT


def iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')


class Lifecycle:
    """When staging may stop: ``idle`` seconds after the last authenticated non-health request. No minimum lease
    (removed 2026-09-26, the owner's "no arbitrary waits" direction): staging may stop as soon as it goes idle, even
    right after starting."""

    def __init__(self, started: float | None = None, idle: float | None = None, clock=time.time):
        self.clock = clock
        self.started = clock() if started is None else started
        self.idle = idle_hours() * 3600 if idle is None else idle
        self.last_activity: float | None = None

    def touch(self, now: float | None = None) -> None:
        self.last_activity = self.clock() if now is None else now

    def deadline(self) -> float:
        return (self.last_activity or self.started) + self.idle

    def active(self, now: float | None = None) -> bool:
        return (self.clock() if now is None else now) < self.deadline()

    def view(self, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        return {'started': iso(self.started), 'uptime_s': round(now - self.started), 'last_activity': iso(self.last_activity),
                'idle_hours': round(self.idle / 3600, 3), 'idle_exit_at': iso(self.deadline())}
