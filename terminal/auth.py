"""Read-only dashboard sessions; no order or analyst authority.

The external HTTPS origin is configuration, never a value learned from a request.
Caddy on the production VM terminates TLS and supplies X-Forwarded-Proto. Direct deployments
must use an equivalent trusted edge which replaces that header. Sessions and rate limits
are process-local; restart signs everyone out. See docs/operations/auth.md.
"""
from __future__ import annotations

import base64
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import hashlib
import hmac
from html import escape
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

COOKIE = '__Host-desk_session'
OWNER_SESSION_SECONDS = 30 * 24 * 3600  # was 8 h; sessions now survive a restart
PROFILES = {'desk': ('DESK_DASHBOARD_PASSWORD', 24, OWNER_SESSION_SECONDS),
            'codex': ('DESK_CODEX_PASSWORD_HASH', 32, 3600),
            'claude': ('DESK_CLAUDE_PASSWORD_HASH', 32, 3600)}
CREDENTIAL_KEYS = ('DESK_DASHBOARD_PASSWORD', 'DESK_ANALYST_TOKEN', 'DESK_OWNER_TOKEN', 'DESK_INGEST_TOKEN', 'DESK_ALERTS_TOKEN')
HASH_KEYS = ('DESK_CODEX_PASSWORD_HASH', 'DESK_CLAUDE_PASSWORD_HASH')
SCRYPT_N = 16384  # fixed, never accepted from the serialized hash
SCRYPT_R = 8
SCRYPT_P = 1
IDLE_SECONDS = 30 * 60  # viewers
OWNER_IDLE_SECONDS = 7 * 24 * 3600  # the desk owner: a break or a weekend does not mean a new password lookup
STORE_VERSION = 1
TOUCH_SAVE_SECONDS = 60  # activity is written at most this often; a restart loses at most this much idle time
log = logging.getLogger('desk.auth')
MAX_BODY = 2048
MAX_HEADER = 8192
MAX_SESSIONS = 128
VIEWER_MAX_SESSIONS = 16  # two viewers cannot consume the owner's remaining capacity
BODY_DEADLINE_SECONDS = 5
MAX_CLIENTS = 256
RATE_WINDOW = 60
CLIENT_ATTEMPTS = 10
GLOBAL_ATTEMPTS = 60
MAX_HASH_LOGINS = 2  # fixed per-process bound; additional viewers never wait for a hash slot
SESSION_PATTERN = re.compile(r'^[A-Za-z0-9_-]{43}$')
COOKIE_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
PUBLIC_FILES = {'/login': ('login.html', 'text/html; charset=utf-8'),
                '/login.css': ('login.css', 'text/css; charset=utf-8'),
                '/login.js': ('login.js', 'text/javascript; charset=utf-8'),
                '/legal': ('legal.html', 'text/html; charset=utf-8'),  # terms, copyright and sources, readable before sign-in
                '/login-invite.js': ('login-invite.js', 'text/javascript; charset=utf-8')}  # the invite link a guest opens on /login
GUEST_ROUTES = ('/auth/guests', '/auth/guests/revoke')
AUTH_ROUTES = frozenset(('/auth/login', '/auth/logout', '/auth/session', *GUEST_ROUTES))
BODY_ROUTES = ('/auth/login', '/auth/logout', *GUEST_ROUTES)  # POSTs whose body the adapter reads
STATIC = Path(__file__).resolve().parent / 'static'
# Guest logins (docs/operations/auth.md "Guest logins"): the owner hands out 24 h read-only logins, never his password.
GUEST_PREFIX = 'guest-'
GUEST_NAME = re.compile(r'^guest-[a-z0-9]{6}$')
GUEST_SECONDS = 24 * 3600  # absolute, on the wall clock from creation: a restart never extends it
GUEST_SESSION_SECONDS = PROFILES['codex'][2]  # a guest session lasts as long as a viewer's, capped by the guest's time left
GUEST_RETAIN_SECONDS = 7 * 24 * 3600  # an expired or revoked row leaves the store after this; the audit log keeps it
GUEST_MAX_ACTIVE = 20
GUEST_CREATES_PER_HOUR = 20
GUEST_SESSIONS_EACH = 3
GUEST_MAX_SESSIONS = 40  # with the viewers' 2 x 16, the owner keeps capacity under MAX_SESSIONS
GUEST_LABEL_MAX = 40
GUEST_AUDIT_MAX_BYTES = 1_000_000  # then rotated to guest_audit.jsonl.1 (one old file kept)
GUEST_AUDIT_SHOWN = 50
GUEST_EVENTS = ('guest_created', 'guest_revoked', 'guest_login_ok', 'guest_login_failed',
                'guest_login_refused_expired', 'guest_login_refused_revoked')


class AuthError(Exception):
    """Only a fixed code is exposed; never include request content or credentials."""
    def __init__(self, code, status=400, retry_after=None):
        super().__init__(code)
        self.code, self.status, self.retry_after = code, status, retry_after

    def response(self):
        return Response(self.status, {'error': self.code},
                        headers={'Retry-After': str(self.retry_after)} if self.retry_after else {})


@dataclass(frozen=True)
class Response:
    status: int
    body: dict | bytes
    content_type: str = 'application/json'
    headers: dict = field(default_factory=dict)


@dataclass(repr=False)
class Session:
    principal: str
    fingerprint: bytes
    csrf: str
    created: float
    touched: float
    absolute_seconds: int


def single_header(headers, name, *, required=False):
    """Reject duplicate fields even when their values agree, and any CR/LF."""
    values = headers.get_all(name, []) if hasattr(headers, 'get_all') else [
        value for key, value in headers.items() if key.lower() == name.lower()]
    if len(values) > 1:
        raise AuthError('ambiguous_headers')
    value = values[0] if values else None
    if value is None:
        if required:
            raise AuthError('missing_header')
        return None
    if not isinstance(value, str) or len(value) > MAX_HEADER or any(c in value for c in '\r\n\x00'):
        raise AuthError('invalid_headers')
    return value


def session_cookie(headers):
    """A malformed or duplicate session cookie never falls through to Basic."""
    raw = single_header(headers, 'Cookie')
    if raw is None:
        return None
    found = None
    names = set()
    for item in raw.split(';'):
        if '=' not in item:
            raise AuthError('invalid_cookie')
        name, value = item.strip().split('=', 1)
        if not COOKIE_NAME.fullmatch(name) or name in names:
            raise AuthError('invalid_cookie')
        names.add(name)
        if name == COOKIE:
            if not SESSION_PATTERN.fullmatch(value):
                raise AuthError('invalid_cookie')
            found = value
    return found


@dataclass(frozen=True, repr=False)
class Credential:
    value: str
    salt: bytes | None = None
    digest: bytes | None = None

    def matches(self, password):
        if self.salt is None:
            return hmac.compare_digest(password.encode(), self.value.encode())
        actual = hashlib.scrypt(password.encode(), salt=self.salt, n=SCRYPT_N,
                                r=SCRYPT_R, p=SCRYPT_P, dklen=32, maxmem=32 * 1024 * 1024)
        return hmac.compare_digest(actual, self.digest)


def password_hash(password, salt=None):
    """Offline provisioning helper; caller handles its own safe interactive input.

    Format pins the cost; 16-byte random salt, 32-byte scrypt output. Do not pass
    passwords on a shell command line. This function neither prints nor persists.
    """
    if not isinstance(password, str) or not 32 <= len(password) <= 1024 or len(password.encode()) > 1024:
        raise ValueError('password_length')
    salt = secrets.token_bytes(16) if salt is None else salt
    if not isinstance(salt, bytes) or len(salt) != 16:
        raise ValueError('salt_length')
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
                            p=SCRYPT_P, dklen=32, maxmem=32 * 1024 * 1024)
    encode = lambda value: base64.urlsafe_b64encode(value).decode().rstrip('=')
    return 'scrypt-v1$' + encode(salt) + '$' + encode(digest)


def _hashed(value):
    if not isinstance(value, str) or not re.fullmatch(r'scrypt-v1\$[A-Za-z0-9_-]{22}\$[A-Za-z0-9_-]{43}', value):
        return None
    _, salt, digest = value.split('$')
    salt_bytes = base64.urlsafe_b64decode(salt + '==')
    digest_bytes = base64.urlsafe_b64decode(digest + '=')
    # Require canonical encoding, including unused base64 bits.
    if (base64.urlsafe_b64encode(salt_bytes).decode().rstrip('=') != salt or
            base64.urlsafe_b64encode(digest_bytes).decode().rstrip('=') != digest):
        return None
    return Credential(value, salt_bytes, digest_bytes)


# A well-formed hash no password reaches (an all-zero scrypt output): an unknown guest name costs one scrypt too,
# so timing does not tell which guest names exist.
_GUEST_DUMMY = _hashed('scrypt-v1$' + 'A' * 22 + '$' + 'A' * 43)


def _iso(wall):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(wall))


def is_guest(principal):
    """A guest session's principal is ``guest:<username>``; the username is ``guest-`` plus six of [a-z0-9]."""
    return isinstance(principal, str) and principal.startswith('guest:')


def _active(row, wall):
    return row['revoked'] is None and wall < row['expires']


class CredentialCache:
    """One configuration only. No scrypt on routine cookie or bearer reads."""
    def __init__(self):
        self.lock = threading.RLock()
        self.signature = None
        self.credentials = {}
        self.blocked = set()
        self.key = secrets.token_bytes(32)

    @staticmethod
    def _values(environ):
        return tuple(environ.get(key, '') for key in (*CREDENTIAL_KEYS, *HASH_KEYS))

    def _signature(self, values):
        return hmac.digest(self.key, json.dumps(values).encode(), 'sha256')

    def fingerprint(self, environ):
        """Cheap full-config comparison; never rebuild or wait on the cache."""
        return self._signature(self._values(environ))

    def snapshot(self, environ):
        """Return credentials tied to exactly the configuration we validated.

        Cold/config-changed collision validation is synchronous. The cache never
        takes an AuthManager lock; callers must not hold this lock while checking
        a submitted viewer password.
        """
        values = self._values(environ)
        signature = self._signature(values)
        with self.lock:
            if signature != self.signature:
                credentials, blocked = {}, set()
                env = dict(zip((*CREDENTIAL_KEYS, *HASH_KEYS), values))
                for key in CREDENTIAL_KEYS:
                    value = env[key]
                    if value and any(other != key and env[other] and hmac.compare_digest(value.encode(), env[other].encode())
                                     for other in CREDENTIAL_KEYS):
                        blocked.add(key)
                owner = env['DESK_DASHBOARD_PASSWORD']
                if 24 <= len(owner) <= 1024 and len(owner.encode()) <= 1024:
                    credentials['desk'] = Credential(owner)
                for name in ('codex', 'claude'):
                    key = PROFILES[name][0]
                    hashed = _hashed(env[key])
                    if env[key] and not hashed:
                        blocked.add(key)
                    if hashed:
                        credentials[name] = hashed
                        for other in CREDENTIAL_KEYS:
                            if env[other] and hashed.matches(env[other]):
                                blocked.update((key, other))
                if env[HASH_KEYS[0]] and env[HASH_KEYS[0]] == env[HASH_KEYS[1]]:
                    blocked.update(HASH_KEYS)
                self.credentials = {name: cred for name, cred in credentials.items() if PROFILES[name][0] not in blocked}
                self.blocked = blocked
                self.signature = signature
            return signature, self.credentials.copy(), self.blocked.copy()

    def get(self, environ):
        _, credentials, blocked = self.snapshot(environ)
        return credentials, blocked


_CREDENTIAL_CACHE = CredentialCache()


def credential_is_distinct(key, environ=None):
    """Analyst and owner-token guards call this *in addition to* their length/scheme gate.

    All raw authority secrets and optional dashboard password hashes participate.
    Costly collision verification is cached until any credential changes.
    """
    environ = os.environ if environ is None else environ
    _, blocked = _CREDENTIAL_CACHE.get(environ)
    return key in CREDENTIAL_KEYS and bool(environ.get(key)) and key not in blocked


def content_length(headers):
    """Call before reading: no chunking, duplicate length, sign, or implicit body."""
    if single_header(headers, 'Transfer-Encoding') is not None:
        raise AuthError('unsupported_transfer_encoding')
    if single_header(headers, 'Content-Encoding') is not None:
        raise AuthError('unsupported_content_encoding')
    length = single_header(headers, 'Content-Length', required=True)
    if not re.fullmatch(r'[0-9]{1,5}', length):
        raise AuthError('invalid_content_length')
    size = int(length)
    if not 0 < size <= MAX_BODY:
        raise AuthError('body_too_large', 413)
    content_type = single_header(headers, 'Content-Type', required=True)
    if content_type.lower() not in ('application/json', 'application/json; charset=utf-8'):
        raise AuthError('json_required', 415)
    return size


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AuthError('invalid_body')
        result[key] = value
    return result


def idle_seconds(principal):
    return OWNER_IDLE_SECONDS if principal == 'desk' else IDLE_SECONDS


def token_id(token):
    """What is stored and indexed for a session: the SHA-256 of the cookie token, never the token."""
    return hashlib.sha256(token.encode()).hexdigest()


def _write_private(path, data):
    """Atomic replace of a 0600 file (the mode is set at creation, so it is never briefly wider)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


class AuthManager:
    def __init__(self, environ=None, clock=time.monotonic, *, allow_loopback_http=False, state_dir=None, wall=time.time):
        self.environ = os.environ if environ is None else environ
        self.clock = clock
        self.allow_loopback_http = allow_loopback_http
        self.wall = wall
        self._dir = Path(state_dir) if state_dir else None  # None: sessions stay in memory (tests, dev)
        self._saved = float('-inf')
        self._key_unsaved = False
        self._key = self._load_key()
        self._sessions = {}  # token_id(cookie token) -> Session
        self._guests = {}  # username -> {hash, label, created, expires, revoked}; wall-clock seconds
        self._audit = deque(maxlen=GUEST_AUDIT_SHOWN)  # the newest guest audit rows, for the account page
        self._load_guests()
        self._load_sessions()
        self._clients = OrderedDict()
        self._attempts = deque()
        self._hash_inflight = {}  # request token -> client/principal bucket key; at most MAX_HASH_LOGINS
        self._lock = threading.RLock()
        self._credential_cache = CredentialCache()

    def attach(self, state_dir):
        """Start persisting under ``state_dir`` (the scheduler passes the volume's ``auth/`` at start-up, before the
        server serves): its key and unexpired sessions replace the in-memory ones. Nothing is written until a login."""
        with self._lock:
            self._dir = Path(state_dir)
            self._saved = float('-inf')
            self._key_unsaved = False
            self._key = self._load_key()
            self._sessions = {}
            self._load_guests()
            self._load_sessions()

    def _load_key(self):
        if self._dir:
            path = self._dir / 'key'
            try:
                key = path.read_bytes()
                if len(key) == 32:
                    return key
                log.warning('auth key file has the wrong size; a new key signs everyone out')
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.warning('auth key file unreadable (%s); a new key signs everyone out', exc)
            self._key_unsaved = True  # written with the first session, so importing the service writes nothing
        return secrets.token_bytes(32)

    def _load_sessions(self):
        """Any problem means an empty store (everyone logs in again), never a crash and never an accepted session."""
        if not self._dir:
            return
        try:
            doc = json.loads((self._dir / 'sessions.json').read_text(encoding='utf-8'))
            if doc['v'] != STORE_VERSION or not isinstance(doc['sessions'], dict):
                raise ValueError('unknown layout')
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning('auth session file unusable (%s); starting with no sessions', exc)
            return
        now, wall = self.clock(), self.wall()
        for tid, row in doc['sessions'].items():
            try:
                absolute = int(row['absolute'])
                created = now - max(0.0, wall - float(row['created']))
                touched = now - max(0.0, wall - float(row['touched']))
                session = Session(str(row['principal']), bytes.fromhex(row['fingerprint']), str(row['csrf']),
                                  created, touched, absolute)
                known = session.principal in PROFILES or (
                    is_guest(session.principal) and session.principal[6:] in self._guests)
                if (not re.fullmatch(r'[0-9a-f]{64}', tid) or not known or
                        len(session.fingerprint) != 32 or now - created >= absolute or now - touched >= idle_seconds(session.principal)):
                    continue
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            if len(self._sessions) < MAX_SESSIONS:
                self._sessions[tid] = session

    def _load_guests(self):
        """``guests.json`` and the audit tail; any problem means no guests (none can sign in), never a crash."""
        self._guests = {}
        self._audit.clear()
        if not self._dir:
            return
        self._audit.extend(self._audit_tail())
        try:
            doc = json.loads((self._dir / 'guests.json').read_text(encoding='utf-8'))
            if doc['v'] != STORE_VERSION or not isinstance(doc['guests'], dict):
                raise ValueError('unknown layout')
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning('guest file unusable (%s); starting with no guests', exc)
            return
        for name, row in doc['guests'].items():
            try:
                created, expires = float(row['created']), float(row['expires'])
                revoked = None if row['revoked'] is None else float(row['revoked'])
                label = row['label']
                if (not isinstance(name, str) or not GUEST_NAME.fullmatch(name) or not _hashed(row['hash']) or
                        not isinstance(label, str) or not 0 < len(label) <= GUEST_LABEL_MAX or not label.isprintable() or
                        not all(map(math.isfinite, (created, expires, revoked or 0.0)))):
                    continue
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            # The stored expiry can only shorten a guest's 24 hours, never lengthen them.
            self._guests[name] = {'hash': row['hash'], 'label': label, 'created': created,
                                  'expires': min(expires, created + GUEST_SECONDS), 'revoked': revoked}

    def _save_guests(self):
        if not self._dir:
            return True
        try:
            _write_private(self._dir / 'guests.json',
                           json.dumps({'v': STORE_VERSION, 'guests': self._guests}, separators=(',', ':')).encode())
            return True
        except OSError as exc:
            log.warning('guest file not written (%s)', exc)
            return False

    def _audit_tail(self):
        rows = []
        for path in (self._dir / 'guest_audit.jsonl.1', self._dir / 'guest_audit.jsonl'):
            try:
                lines = path.read_bytes().decode('utf-8').splitlines()
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:  # history only: an unreadable log never stops the start-up
                log.warning('guest audit log unreadable (%s)', exc)
                continue
            for line in lines[-GUEST_AUDIT_SHOWN:]:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get('event') in GUEST_EVENTS:
                    rows.append({key: str(row.get(key, '')) for key in ('ts', 'event', 'guest', 'label', 'client')})
        return rows[-GUEST_AUDIT_SHOWN:]

    def _audit_event(self, event, guest, label, client):
        """One line per guest event: never a password, hash, cookie or CSRF value."""
        row = {'ts': _iso(self.wall()), 'event': event, 'guest': guest, 'label': label, 'client': str(client)[:128]}
        self._audit.append(row)
        log.info('guest audit %s', json.dumps(row, sort_keys=True))
        if not self._dir:
            return
        line = (json.dumps(row, separators=(',', ':')) + '\n').encode()
        path = self._dir / 'guest_audit.jsonl'
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size + len(line) > GUEST_AUDIT_MAX_BYTES:
                    os.replace(path, path.with_name(path.name + '.1'))
            except FileNotFoundError:
                pass
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'ab') as f:
                f.write(line)
        except OSError as exc:
            log.warning('guest audit line not written (%s)', exc)

    def _guest_secret(self, principal, wall):
        """The stored hash a guest session is bound to, or None once the guest is revoked, expired or gone."""
        row = self._guests.get(principal[6:])
        return row['hash'] if row and _active(row, wall) else None

    def _save(self, now=None):
        if not self._dir:
            return
        now = self.clock() if now is None else now
        wall = self.wall()
        if self._key_unsaved:
            try:
                _write_private(self._dir / 'key', self._key)
                self._key_unsaved = False
            except OSError as exc:
                log.warning('auth key file not written (%s); sessions will not survive a restart', exc)
                return
        rows = {tid: {'principal': s.principal, 'fingerprint': s.fingerprint.hex(), 'csrf': s.csrf,
                      'created': wall - (now - s.created), 'touched': wall - (now - s.touched),
                      'absolute': s.absolute_seconds} for tid, s in self._sessions.items()}
        try:
            _write_private(self._dir / 'sessions.json',
                           json.dumps({'v': STORE_VERSION, 'sessions': rows}, separators=(',', ':')).encode())
            self._saved = now
        except OSError as exc:
            log.warning('auth session file not written (%s); sessions will not survive a restart', exc)

    def origin(self):
        explicit = self.environ.get('DESK_AUTH_ORIGIN', '')
        raw = explicit
        try:
            value = urlsplit(raw)
            port = value.port
        except (TypeError, ValueError):
            raise AuthError('authentication_not_configured', 503) from None
        host = value.hostname or ''
        valid = (bool(host) and raw.isascii() and raw == raw.strip() and
                 not value.username and not value.password and not value.path and
                 not value.query and not value.fragment and '\\' not in raw and
                 value.netloc == value.netloc.lower() and port != 0)
        if value.scheme != 'https':
            loopback = host == 'localhost'
            try:
                loopback = loopback or ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
            valid = valid and self.allow_loopback_http and loopback and value.scheme == 'http'
        if not valid:
            raise AuthError('authentication_not_configured', 503)
        return raw

    def validate_config(self):
        self.origin()
        if not self._credentials().get('desk'):
            raise AuthError('dashboard_authentication_required', 503)
        for principal, (key, _, _) in PROFILES.items():
            if self.environ.get(key) and principal not in self._credentials():
                raise AuthError('invalid_dashboard_credentials', 503)

    def _credentials(self):
        return self._credential_cache.get(self.environ)[0]

    def _fingerprint(self, principal, value):
        return hmac.digest(self._key, (principal + '\x00' + value).encode(), 'sha256')

    def _transport(self, headers):
        origin = self.origin()
        host = single_header(headers, 'Host', required=True)
        if host.lower() != urlsplit(origin).netloc:
            raise AuthError('invalid_host', 403)
        forwarded_host = single_header(headers, 'X-Forwarded-Host')
        if forwarded_host is not None and forwarded_host.lower() != urlsplit(origin).netloc:
            raise AuthError('invalid_host', 403)
        proto = single_header(headers, 'X-Forwarded-Proto')
        scheme = urlsplit(origin).scheme
        if scheme == 'https' and proto != 'https':
            raise AuthError('https_required', 403)
        if scheme == 'http' and proto not in (None, 'http'):
            raise AuthError('invalid_transport', 403)
        return origin

    def _post_guard(self, headers, route, client):
        origin = self._transport(headers)
        if single_header(headers, 'Origin', required=True) != origin:
            raise AuthError('same_origin_required', 403)
        site = single_header(headers, 'Sec-Fetch-Site')
        if site not in (None, 'same-origin'):
            raise AuthError('same_origin_required', 403)
        self._carryover(headers, client)
        session_cookie(headers)
        if route == '/auth/login' and single_header(headers, 'X-Desk-Login') != '1':
            raise AuthError('login_header_required', 403)

    def _legacy_basic(self, header, client):
        """Explicit owner Basic is a `desk` sign-in attempt in the form's (client, 'desk') bucket (#522, SEC155 AUTH-1).

        A failure counts, as in login(). A success clears nothing: only a successful form sign-in does, so an
        attacker sharing the owner's client key gets ten compared guesses a window however often the owner reads.
        While the bucket is full the header is refused with the form's 429 before it is compared, so right and
        wrong get the same answer. Other schemes can never match and are not counted: the analyst's bearer reads
        /api/* after this declines it.
        """
        owner = self._credentials().get('desk')
        if (header is None or self.environ.get('DESK_AUTH_LEGACY_BASIC', '1') != '1' or not owner or
                header.split(' ', 1)[0].lower() != 'basic'):
            return False
        with self._lock:
            now = self.clock()
            wait = self._rate(client, 'desk', now)
            if wait:
                raise AuthError('rate_limited', 429, wait)
            expected = 'Basic ' + base64.b64encode(('desk:' + owner.value).encode()).decode()
            valid = hmac.compare_digest(header.encode(), expected.encode())
            if not valid:
                self._bucket(client, 'desk', now).append(now)
            return valid

    def _carryover(self, headers, client):
        """Only a valid legacy owner Basic header may accompany a browser session.

        It never authenticates a form POST or promotes the cookie's identity.
        Browsers may attach a previously cached Basic header automatically; the
        server cannot erase that browser cache when it deletes a session.
        """
        header = single_header(headers, 'Authorization')
        if header is None:
            return False
        if not self._legacy_basic(header, client):
            raise AuthError('ambiguous_credentials')
        return True

    def _prune(self, now, credentials=None):
        if credentials is None:
            credentials = self._credentials()
        dropped = False
        wall = self.wall()
        for tid, session in list(self._sessions.items()):
            if is_guest(session.principal):
                current = self._guest_secret(session.principal, wall)
            else:
                current = getattr(credentials.get(session.principal), 'value', None)
            if (now - session.created >= session.absolute_seconds or
                    now - session.touched >= idle_seconds(session.principal) or not current or
                    not hmac.compare_digest(session.fingerprint, self._fingerprint(session.principal, current))):
                del self._sessions[tid]
                dropped = True
        if dropped:
            self._save(now)

    def _find(self, headers, client, *, touch=True):
        token = session_cookie(headers)
        self._carryover(headers, client)
        self._transport(headers)
        site = single_header(headers, 'Sec-Fetch-Site')
        origin = single_header(headers, 'Origin')
        if site == 'cross-site' or (origin is not None and origin != self.origin()):
            raise AuthError('same_origin_required', 403)
        now = self.clock()
        self._prune(now)
        tid = token_id(token) if token else ''
        session = self._sessions.get(tid)
        if session and touch:
            session.touched = now
            if now - self._saved >= TOUCH_SAVE_SECONDS:
                self._save(now)
        return tid, session

    def authorize(self, headers, method='GET', path='/', peer='unknown'):
        """Return a dashboard principal for safe reads only, otherwise None.

        Callers must not reuse this result for the inbox or future writes. The one
        AuthError it raises is the sign-in limit's 429 for an explicit Basic header (#522).
        """
        if method not in ('GET', 'HEAD') or path == '/api/inbox':
            return None
        try:
            with self._lock:
                token = session_cookie(headers)
                header = single_header(headers, 'Authorization')
                # Even legacy Basic fails closed on ambiguous framing headers.
                for name in ('Host', 'Origin', 'X-Forwarded-Proto', 'X-Forwarded-Host'):
                    single_header(headers, name)
                # The sign-in client key, only when a credential is checked: cookie-only reads never read X-Real-IP.
                client = None if header is None else self.client(headers, peer)
                if token:
                    return (session.principal if (session := self._find(headers, client)[1]) else None)
                if header is None:
                    return None
                # Exact explicitly supplied Basic is compatibility only: never emit a challenge.
                if self._legacy_basic(header, client):
                    return 'desk'
        except AuthError as error:
            if error.status == 429:
                raise
            return None
        return None

    def client(self, headers, peer):
        """X-Real-IP is trusted only with DESK_TRUST_REAL_IP=1, set where the edge (Caddy) replaces it with the
        connecting client; arbitrary proxies are not trusted.

        Otherwise the socket peer is the bounded fallback. Never use a
        user-controlled X-Forwarded-For chain or accept malformed/multiple IPs.
        """
        value = single_header(headers, 'X-Real-IP')
        if value is not None:
            try:
                parsed = str(ipaddress.ip_address(value))
            except ValueError:
                raise AuthError('invalid_client_header') from None
            if self.environ.get('DESK_TRUST_REAL_IP') == '1':
                return parsed
        return str(peer)[:128]

    @staticmethod
    def _bucket_key(client, principal):
        name = (principal if principal in PROFILES else
                'guest' if isinstance(principal, str) and principal.startswith(GUEST_PREFIX) else 'invalid')
        return hashlib.sha256((str(client)[:128] + '\x00' + name).encode()).digest()

    def _bucket(self, client, principal, now):
        key = self._bucket_key(client, principal)
        while self._attempts and now - self._attempts[0] >= RATE_WINDOW:
            self._attempts.popleft()
        for queue in self._clients.values():
            while queue and now - queue[0] >= RATE_WINDOW:
                queue.popleft()
        if key not in self._clients:
            if len(self._clients) >= MAX_CLIENTS:
                self._clients.popitem(last=False)
            self._clients[key] = deque()
        self._clients.move_to_end(key)
        return self._clients[key]

    def _rate(self, client, principal, now, *, expensive=False):
        """Per-client/principal failures; global budget only for expensive hashes.

        Owner verification is a cheap constant-time compare and cannot be locked
        out by other clients exhausting the agent scrypt budget.
        """
        local = self._bucket(client, principal, now)
        waits = []
        pending = sum(key == self._bucket_key(client, principal) for key in self._hash_inflight.values())
        if len(local) + pending >= CLIENT_ATTEMPTS:
            waits.append(RATE_WINDOW - (now - local[0]) if local else 1)
        if expensive and len(self._attempts) >= GLOBAL_ATTEMPTS:
            waits.append(RATE_WINDOW - (now - self._attempts[0]))
        if waits:
            return max(1, int(max(waits)) + 1)
        if expensive:
            self._attempts.append(now)
        return 0

    def _cookie(self, token='', age=0):
        # __Host- requires Secure, Path=/ and no Domain attribute.
        return f'{COOKIE}={token}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict'

    def state(self, headers, client):
        with self._lock:
            _, session = self._find(headers, client)
            legacy = self._carryover(headers, client)
            if not session:
                return {'authenticated': False, 'legacy_basic_active': legacy}
            guest = is_guest(session.principal)
            return {'authenticated': True, 'legacy_basic_active': legacy,
                    'principal': 'guest' if guest else session.principal,
                    'role': 'owner' if session.principal == 'desk' else 'guest' if guest else 'viewer',
                    'scope': 'dashboard:read', 'csrf': session.csrf,
                    'expires_in_s': max(0, int(session.created + session.absolute_seconds - self.clock()))}

    def login(self, headers, body, client):
        self._post_guard(headers, '/auth/login', client)
        size = content_length(headers)
        if not isinstance(body, bytes) or len(body) != size:
            raise AuthError('invalid_body')
        try:
            doc = json.loads(body.decode('utf-8'), object_pairs_hook=_object_pairs)
        except (ValueError, UnicodeError, RecursionError):
            raise AuthError('invalid_body') from None
        if (not isinstance(doc, dict) or set(doc) != {'username', 'password'} or
                not isinstance(doc['username'], str) or not isinstance(doc['password'], str) or
                len(doc['username']) > 32 or len(doc['password']) > 1024):
            raise AuthError('invalid_body')
        try:
            if len(doc['password'].encode()) > 1024:
                raise AuthError('invalid_body')
        except UnicodeError:
            raise AuthError('invalid_body') from None
        principal = doc['username']
        viewer = principal in ('codex', 'claude')
        guest = principal.startswith(GUEST_PREFIX)  # every guest-* name takes the hash path, known or not
        expensive = viewer or guest
        reservation = None
        try:
            with self._lock:
                if expensive and len(self._hash_inflight) >= MAX_HASH_LOGINS:
                    return Response(429, {'error': 'authentication_busy'}, headers={'Retry-After': '1'})
                wait = self._rate(client, principal, self.clock(), expensive=expensive)
                if wait:
                    return Response(429, {'error': 'rate_limited'}, headers={'Retry-After': str(wait)})
                if expensive:
                    reservation = object()
                    self._hash_inflight[reservation] = self._bucket_key(client, principal)
                if guest:
                    row = self._guests.get(principal)
                    stored = row['hash'] if row else None
                    target = _hashed(stored) if stored else _GUEST_DUMMY
                else:
                    signature, credentials, _ = self._credential_cache.snapshot(self.environ)
                if not expensive:
                    # Config collision checks are cached; warm owner login is a
                    # cheap compare and uses neither viewer slots nor CPU budget.
                    matches = ['desk'] if (principal == 'desk' and credentials.get('desk') and
                                          credentials['desk'].matches(doc['password'])) else []
                    return self._complete_login(headers, client, principal, signature, credentials, matches)
            if guest:
                try:  # outside the lock, as for the viewers
                    ok = target.matches(doc['password'])
                except (ValueError, MemoryError):
                    return Response(503, {'error': 'authentication_unavailable'})
                with self._lock:
                    return self._complete_guest(headers, client, principal, stored, ok)
            try:
                # Different salts can hide equal agent passwords until supplied;
                # compare against both agent hashes and refuse ambiguous matches.
                # Neither the session lock nor the credential-cache lock is held.
                matches = [name for name, credential in credentials.items()
                           if name != 'desk' and credential.matches(doc['password'])]
            except (ValueError, MemoryError):
                return Response(503, {'error': 'authentication_unavailable'})
            with self._lock:
                return self._complete_login(headers, client, principal, signature, credentials, matches)
        finally:
            if reservation is not None:
                with self._lock:
                    del self._hash_inflight[reservation]

    def _complete_login(self, headers, client, principal, signature, credentials, matches):
        """Commit under _lock, using fresh time and only a still-current snapshot."""
        now = self.clock()
        # Include BOTH viewer hashes and every raw authority secret. Rebuilding
        # the collision cache here could hash under _lock after a config change;
        # reject that in-flight result instead, even if this user's hash is equal.
        current = self._credential_cache.fingerprint(self.environ)
        if not hmac.compare_digest(signature, current) or matches != [principal]:
            self._bucket(client, principal, now).append(now)
            return Response(401, {'error': 'invalid_credentials'})
        self._bucket(client, principal, now).clear()
        expected = self._fingerprint(principal, credentials[principal].value)
        self._prune(now, credentials)
        prior = session_cookie(headers)
        prior = token_id(prior) if prior else ''
        viewer_count = sum(session.principal == principal and tid != prior
                           for tid, session in self._sessions.items())
        if ((principal != 'desk' and viewer_count >= VIEWER_MAX_SESSIONS) or
                (len(self._sessions) >= MAX_SESSIONS and prior not in self._sessions)):
            return Response(503, {'error': 'session_capacity'})
        lifetime = PROFILES[principal][2]
        token = self._issue(prior, principal, expected, lifetime, now)
        return Response(200, {'ok': True, 'principal': principal, 'redirect': '/'},
                        headers={'Set-Cookie': self._cookie(token, lifetime)})

    def _issue(self, prior, principal, fingerprint, lifetime, now):
        """A new session under _lock; the presented one is discarded only after successful authentication."""
        if prior:
            self._sessions.pop(prior, None)
        token = secrets.token_urlsafe(32)
        while token_id(token) in self._sessions:
            token = secrets.token_urlsafe(32)
        self._sessions[token_id(token)] = Session(principal, fingerprint, secrets.token_urlsafe(32), now, now, lifetime)
        self._save(now)
        return token

    def _complete_guest(self, headers, client, username, stored, ok):
        """Commit a guest sign-in under _lock: the guest must still hold the hash that was checked."""
        now, wall = self.clock(), self.wall()
        row = self._guests.get(username)
        name = username if GUEST_NAME.fullmatch(username) else 'unknown'  # never log free text typed as a name
        label = row['label'] if row else ''
        refused = ('guest_login_failed' if not ok or not row or row['hash'] != stored else
                   'guest_login_refused_revoked' if row['revoked'] is not None else
                   'guest_login_refused_expired' if wall >= row['expires'] else None)
        if refused:
            self._bucket(client, username, now).append(now)
            self._audit_event(refused, name, label, client)
            return Response(401, {'error': 'invalid_credentials'})
        self._bucket(client, username, now).clear()
        principal = 'guest:' + username
        self._prune(now)
        prior = session_cookie(headers)
        prior = token_id(prior) if prior else ''
        others = [s.principal for tid, s in self._sessions.items() if tid != prior]
        if (others.count(principal) >= GUEST_SESSIONS_EACH or sum(map(is_guest, others)) >= GUEST_MAX_SESSIONS or
                (len(self._sessions) >= MAX_SESSIONS and prior not in self._sessions)):
            return Response(503, {'error': 'session_capacity'})
        lifetime = max(1, min(GUEST_SESSION_SECONDS, int(row['expires'] - wall)))
        token = self._issue(prior, principal, self._fingerprint(principal, row['hash']), lifetime, now)
        self._audit_event('guest_login_ok', name, label, client)
        return Response(200, {'ok': True, 'principal': 'guest', 'redirect': '/'},
                        headers={'Set-Cookie': self._cookie(token, lifetime)})

    def _owner_session(self, headers, client, *, touch):
        """Guest management needs an owner cookie session; legacy Basic, the analyst token and viewers never do."""
        _, session = self._find(headers, client, touch=touch)
        if not session:
            raise AuthError('authentication_required', 401)
        if session.principal != 'desk':
            raise AuthError('owner_required', 403)
        return session

    def _owner_post(self, headers, body, client, route, keys):
        """Same-origin JSON POST from an owner session carrying its CSRF value; returns the parsed body."""
        self._post_guard(headers, route, client)
        size = content_length(headers)
        if not isinstance(body, bytes) or len(body) != size:
            raise AuthError('invalid_body')
        try:
            doc = json.loads(body.decode('utf-8'), object_pairs_hook=_object_pairs)
        except (ValueError, UnicodeError, RecursionError):
            raise AuthError('invalid_body') from None
        session = self._owner_session(headers, client, touch=True)
        csrf = single_header(headers, 'X-CSRF-Token')
        if csrf is None or not hmac.compare_digest(csrf.encode(), session.csrf.encode()):
            raise AuthError('invalid_session', 403)
        if not isinstance(doc, dict) or set(doc) != keys or not all(isinstance(doc[k], str) for k in keys):
            raise AuthError('invalid_body')
        return doc

    def _sweep_guests(self, wall):
        """Drop rows that ended (expired or revoked) more than GUEST_RETAIN_SECONDS ago."""
        old = [name for name, row in self._guests.items()
               if wall - (row['revoked'] if row['revoked'] is not None else row['expires']) >= GUEST_RETAIN_SECONDS]
        for name in old:
            del self._guests[name]
        if old:
            self._save_guests()

    def _guest_wait(self, wall):
        """Seconds until a create fits under both caps, with the refusal's code; (0, None) when it fits now."""
        active = sorted(row['expires'] for row in self._guests.values() if _active(row, wall))
        recent = sorted(row['created'] for row in self._guests.values() if wall - row['created'] < 3600)
        if len(active) >= GUEST_MAX_ACTIVE:
            return max(1, int(active[len(active) - GUEST_MAX_ACTIVE] - wall) + 1), 'guest_limit'
        if len(recent) >= GUEST_CREATES_PER_HOUR:
            return max(1, int(recent[len(recent) - GUEST_CREATES_PER_HOUR] + 3600 - wall) + 1), 'guest_rate_limited'
        return 0, None

    def guests(self, headers, client):
        """GET /auth/guests: who holds a guest login now, and the newest audit rows. Never a password or hash."""
        with self._lock:
            self._owner_session(headers, client, touch=True)
            wall = self.wall()
            self._sweep_guests(wall)
            live = [s.principal for s in self._sessions.values()]
            rows = sorted(((name, row) for name, row in self._guests.items() if _active(row, wall)),
                          key=lambda item: item[1]['expires'])
            wait, _ = self._guest_wait(wall)
            return Response(200, {
                'active': len(rows), 'max_active': GUEST_MAX_ACTIVE, 'as_of': _iso(wall),
                'can_create': wait == 0, 'retry_after_s': wait or None,
                'guests': [{'username': name, 'label': row['label'], 'created_at': _iso(row['created']),
                            'expires_at': _iso(row['expires']), 'expires_in_s': int(row['expires'] - wall),
                            'sessions': live.count('guest:' + name)} for name, row in rows],
                'audit': list(reversed(self._audit))})

    def create_guest(self, headers, body, client):
        """POST /auth/guests: a new 24 h read-only login. Its password is in this response only, never stored."""
        doc = self._owner_post(headers, body, client, '/auth/guests', {'label'})
        label = doc['label'].strip()
        if not 0 < len(label) <= GUEST_LABEL_MAX or not label.isprintable():
            raise AuthError('invalid_label')
        with self._lock:
            wall = self.wall()
            self._sweep_guests(wall)
            wait, code = self._guest_wait(wall)
            if wait:
                raise AuthError(code, 429, wait)
        password = secrets.token_urlsafe(24)
        hashed = password_hash(password)  # one scrypt, outside the lock
        with self._lock:
            wall = self.wall()
            wait, code = self._guest_wait(wall)  # a concurrent create may have taken the last place
            if wait:
                raise AuthError(code, 429, wait)
            username = GUEST_PREFIX + ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(6))
            while username in self._guests:
                username = GUEST_PREFIX + ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(6))
            self._guests[username] = {'hash': hashed, 'label': label, 'created': wall,
                                      'expires': wall + GUEST_SECONDS, 'revoked': None}
            if not self._save_guests():
                del self._guests[username]
                raise AuthError('guest_store_unavailable', 503)
            self._audit_event('guest_created', username, label, client)
            return Response(200, {'ok': True, 'username': username, 'password': password, 'label': label,
                                  'expires_at': _iso(wall + GUEST_SECONDS), 'expires_in_s': GUEST_SECONDS,
                                  'shown_once': True})

    def revoke_guest(self, headers, body, client):
        """POST /auth/guests/revoke: the guest can no longer sign in and its sessions end now. Idempotent."""
        doc = self._owner_post(headers, body, client, '/auth/guests/revoke', {'username'})
        username = doc['username']
        if not GUEST_NAME.fullmatch(username):
            raise AuthError('invalid_body')
        with self._lock:
            row = self._guests.get(username)
            if not row:
                raise AuthError('unknown_guest', 404)
            if row['revoked'] is not None:
                return Response(200, {'ok': True, 'username': username, 'already_revoked': True})
            row['revoked'] = self.wall()
            if not self._save_guests():
                row['revoked'] = None
                raise AuthError('guest_store_unavailable', 503)
            ended = [tid for tid, s in self._sessions.items() if s.principal == 'guest:' + username]
            for tid in ended:
                del self._sessions[tid]
            self._save()
            self._audit_event('guest_revoked', username, row['label'], client)
            return Response(200, {'ok': True, 'username': username, 'already_revoked': False,
                                  'sessions_ended': len(ended)})

    def logout(self, headers, body, client):
        self._post_guard(headers, '/auth/logout', client)
        if len(body) != content_length(headers) or body != b'{}':
            raise AuthError('invalid_body')
        with self._lock:
            token, session = self._find(headers, client, touch=False)
            csrf = single_header(headers, 'X-CSRF-Token', required=True)
            if not session or not hmac.compare_digest(csrf.encode(), session.csrf.encode()):
                raise AuthError('invalid_session', 403)
            del self._sessions[token]
            self._save()
            return Response(200, {'ok': True, 'legacy_basic_active': self._carryover(headers, client)},
                            headers={'Set-Cookie': self._cookie()})

    def response(self, method, target, headers, body=b'', client='unknown'):
        """No caller-supplied redirect or query parameters are supported."""
        try:
            route = urlsplit(target)
            if route.query or route.fragment or route.netloc or route.scheme:
                raise AuthError('query_not_allowed')
            if route.path in PUBLIC_FILES:
                if method != 'GET':
                    return Response(405, {'error': 'method_not_allowed'}, headers={'Allow': 'GET'})
                self._transport(headers)
                file, mime = PUBLIC_FILES[route.path]
                data = (STATIC / file).read_bytes()
                if route.path == '/login':
                    env = 'Staging' if self.environ.get('STAGING') == '1' else 'Production'
                    from lab.core import build_info  # lazily: service.py imports this module before lab/ is on sys.path
                    version = (build_info.commit(self.environ) or 'local')[:7]
                    version = version if re.fullmatch(r'[A-Za-z0-9-]{1,7}', version) else 'unknown'
                    data = data.replace(b'{{ENVIRONMENT}}', escape(env).encode()).replace(b'{{VERSION}}', version.encode())
                return Response(200, data, mime)
            if route.path == '/auth/session' and method == 'GET':
                return Response(200, self.state(headers, client))
            if route.path == '/auth/login' and method == 'POST':
                return self.login(headers, body, client)
            if route.path == '/auth/logout' and method == 'POST':
                return self.logout(headers, body, client)
            if route.path == '/auth/guests' and method == 'GET':
                return self.guests(headers, client)
            if route.path == '/auth/guests' and method == 'POST':
                return self.create_guest(headers, body, client)
            if route.path == '/auth/guests/revoke' and method == 'POST':
                return self.revoke_guest(headers, body, client)
            if route.path in AUTH_ROUTES:
                allow = {'/auth/session': 'GET', '/auth/guests': 'GET, POST'}.get(route.path, 'POST')
                return Response(405, {'error': 'method_not_allowed'}, headers={'Allow': allow})
            return Response(404, {'error': 'not_found'})
        except AuthError as error:
            return error.response()


def handles(path):
    return path in PUBLIC_FILES or path == '/auth' or path.startswith('/auth/')


def read_body(handler, size):
    """The request body of ``size`` bytes, within ``BODY_DEADLINE_SECONDS`` however slowly it trickles in."""
    previous_timeout = handler.connection.gettimeout()
    try:
        deadline = time.monotonic() + BODY_DEADLINE_SECONDS
        chunks, remaining = [], size
        while remaining:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise AuthError('incomplete_body', 408)
            handler.connection.settimeout(timeout)
            # read1 performs at most one underlying read: a slow trickle
            # cannot reset an idle timeout forever inside read(size).
            chunk = handler.rfile.read1(min(remaining, 1024))
            if time.monotonic() >= deadline:
                raise AuthError('incomplete_body', 408)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)
    except (TimeoutError, OSError):
        raise AuthError('incomplete_body', 408) from None
    finally:
        handler.connection.settimeout(previous_timeout)


def owner_post(handler, manager, route, keys):
    """The one dashboard write outside /auth/* (``POST /api/lookup/rate``, #2941): the parsed JSON body of a same-origin
    POST from the owner's cookie session carrying its CSRF value, with exactly ``keys`` (strings). Legacy Basic, the
    analyst and ingest tokens, viewers and guests are refused, as for guest management; raises ``AuthError``."""
    path = urlsplit(handler.path)
    if path.query or path.fragment or path.scheme or path.netloc:
        raise AuthError('query_not_allowed')
    client = manager.client(handler.headers, handler.client_address[0])
    manager._post_guard(handler.headers, route, client)
    body = read_body(handler, content_length(handler.headers))
    return manager._owner_post(handler.headers, body, client, route, keys)


def handle(handler, manager):
    """Small HTTP adapter: bounded reads and timeout, no credential logging."""
    headers = {'Referrer-Policy': 'no-referrer', 'Connection': 'close',
               'Cross-Origin-Resource-Policy': 'same-origin', 'X-Frame-Options': 'DENY'}
    handler.close_connection = True
    body = b''
    try:
        route = urlsplit(handler.path)
        # First: the pre-read guard below already checks, and counts, a carried Basic header (#522).
        client = manager.client(handler.headers, handler.client_address[0])
        if route.path in BODY_ROUTES and handler.command == 'POST':
            if route.query or route.fragment or route.scheme or route.netloc:
                raise AuthError('query_not_allowed')
            manager._post_guard(handler.headers, route.path, client)
            body = read_body(handler, content_length(handler.headers))
        result = manager.response(handler.command, handler.path, handler.headers, body, client)
    except AuthError as error:
        result = error.response()
    headers.update(result.headers)
    return handler.respond(result.status, result.body, result.content_type, headers=headers)
