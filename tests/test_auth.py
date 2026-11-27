"""Offline adversarial dashboard authentication tests; never use real credentials."""
import base64
from contextlib import contextmanager
from email.message import Message
import hashlib
import io
import json
import math
import os
import statistics
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from terminal import auth

OWNER = 'fixture-owner-password-with-32-characters'
CODEX = 'fixture-codex-password-with-32-characters'
CLAUDE = 'fixture-claude-password-with-32-characters'
ANALYST = 'fixture-analyst-token-with-32-characters'
ORIGIN = 'https://desk.example.test'


def headers(**values):
    result = Message()
    for key, value in {'Host': 'desk.example.test', 'X-Forwarded-Proto': 'https', **values}.items():
        result[key] = value
    return result


def body_headers(body, **values):
    return headers(**{'Origin': ORIGIN, 'Content-Type': 'application/json',
                      'Content-Length': str(len(body)), 'X-Desk-Login': '1', **values})


def cookie(response):
    return response.headers['Set-Cookie'].split(';', 1)[0]


class AuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.codex_hash = auth.password_hash(CODEX, b'0123456789abcdef')
        cls.claude_hash = auth.password_hash(CLAUDE, b'fedcba9876543210')

    def setUp(self):
        self.env = {'DESK_DASHBOARD_PASSWORD': OWNER, 'DESK_CODEX_PASSWORD_HASH': self.codex_hash,
                    'DESK_CLAUDE_PASSWORD_HASH': self.claude_hash, 'DESK_ANALYST_TOKEN': ANALYST,
                    'DESK_AUTH_ORIGIN': ORIGIN}
        self.now = 1000.0
        self.manager = auth.AuthManager(self.env, clock=lambda: self.now)

    def login(self, name='desk', password=OWNER, cookie_value=None, extra=None, client='test'):
        body = json.dumps({'username': name, 'password': password}).encode()
        h = body_headers(body, **(extra or {}))
        if cookie_value:
            h['Cookie'] = cookie_value
        return self.manager.response('POST', '/auth/login', h, body, client)

    def state(self, value):
        return self.manager.response('GET', '/auth/session', headers(Cookie=value))

    @contextmanager
    def paused_viewer_hashes(self, *workers, errors=None):
        """Hold named requests inside verification, never by sleeping.

        Warm collision validation first. Events establish the interleaving; the
        waits are only deadlock guards. Always release/join, including on the old
        implementation where an owner operation cannot complete while held.
        """
        self.manager.validate_config()
        entered = {name: threading.Event() for name in workers}
        release = {name: threading.Event() for name in workers}
        threads = []
        original = auth.Credential.matches

        def matches(credential, password):
            name = threading.current_thread().name
            if credential.salt is not None and name in entered and not entered[name].is_set():
                entered[name].set()
                if not release[name].wait(15):
                    raise AssertionError('test did not release viewer verification')
                if errors and name in errors:
                    raise errors[name]
            return original(credential, password)

        def start(name, request):
            future, done = Future(), threading.Event()
            def run():
                try:
                    future.set_result(request())
                except BaseException as error:
                    future.set_exception(error)
                finally:
                    done.set()
            thread = threading.Thread(target=run, name=name, daemon=True)
            threads.append(thread)
            thread.start()
            return future, done

        with patch.object(auth.Credential, 'matches', new=matches):
            try:
                yield start, entered, release
            finally:
                for event in release.values():
                    event.set()
                for thread in threads:
                    thread.join(5)
                    self.assertFalse(thread.is_alive(), 'test request did not finish after release')

    def test_three_profiles_are_read_only_and_session_id_stays_in_cookie(self):
        for name, password, role in (('desk', OWNER, 'owner'), ('codex', CODEX, 'viewer'), ('claude', CLAUDE, 'viewer')):
            with self.subTest(name=name):
                result = self.login(name, password)
                self.assertEqual(result.status, 200)
                value = cookie(result)
                token = value.split('=', 1)[1]
                self.assertRegex(token, r'^[A-Za-z0-9_-]{43}$')
                for attr in ('Path=/', 'Secure', 'HttpOnly', 'SameSite=Strict', 'Max-Age='):
                    self.assertIn(attr, result.headers['Set-Cookie'])
                self.assertNotIn('Domain=', result.headers['Set-Cookie'])
                state = self.state(value)
                self.assertEqual(state.status, 200)
                self.assertEqual((state.body['principal'], state.body['role'], state.body['scope']), (name, role, 'dashboard:read'))
                self.assertNotIn(token, json.dumps(state.body))
                self.assertNotIn(password, json.dumps(state.body))
                for path in ('/', '/api/desk', '/api/evidence'):
                    self.assertEqual(self.manager.authorize(headers(Cookie=value), 'GET', path), name)
                self.assertIsNone(self.manager.authorize(headers(Cookie=value), 'GET', '/api/inbox'))
                for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'TRACE'):
                    self.assertIsNone(self.manager.authorize(headers(Cookie=value), method, '/api/desk'))

    def test_missing_disabled_wrong_and_bearer_credentials_cannot_log_in(self):
        for name, password in (('desk', 'incorrect'), ('unknown', OWNER), ('Desk', OWNER), ('codex', ANALYST),
                               ('desk', ANALYST), ('claude', CODEX)):
            self.assertEqual(self.login(name, password).status, 401)
        self.env.pop('DESK_CODEX_PASSWORD_HASH')
        self.assertEqual(self.login('codex', CODEX).status, 401)
        self.assertEqual(self.state(auth.COOKIE + '=' + 'x' * 43).body, {'authenticated': False, 'legacy_basic_active': False})
        for value in ('Bearer ' + ANALYST, 'Bearer ' + OWNER):
            self.assertIsNone(self.manager.authorize(headers(Authorization=value)))

    def test_explicit_owner_basic_compatibility_can_be_disabled_and_is_never_a_challenge(self):
        def basic(name, value):
            return 'Basic ' + base64.b64encode((name + ':' + value).encode()).decode()
        owner = headers(Authorization=basic('desk', OWNER))
        self.assertEqual(self.manager.authorize(owner), 'desk')
        self.assertIsNone(self.manager.authorize(headers(Authorization=basic('codex', CODEX))))
        self.env['DESK_AUTH_LEGACY_BASIC'] = '0'
        self.assertIsNone(self.manager.authorize(owner))
        for response in (self.login(password='wrong'), self.manager.response('GET', '/auth/login', headers())):
            self.assertNotIn('WWW-Authenticate', response.headers)

    def test_cached_owner_basic_migrates_to_viewer_without_promoting_cookie_identity(self):
        basic = 'Basic ' + base64.b64encode(('desk:' + OWNER).encode()).decode()
        result = self.login('codex', CODEX, extra={'Authorization': basic})
        self.assertEqual(result.status, 200)
        value = cookie(result)
        mixed = headers(Cookie=value, Authorization=basic)
        state = self.manager.response('GET', '/auth/session', mixed)
        self.assertEqual((state.body['principal'], state.body['legacy_basic_active']), ('codex', True))
        self.assertEqual(self.manager.authorize(mixed), 'codex')
        self.assertIsNone(self.manager.authorize(mixed, 'POST', '/api/inbox'))
        self.assertIsNone(self.manager.authorize(mixed, 'GET', '/api/inbox'))
        # An attached valid owner header cannot replace the submitted password.
        self.assertEqual(self.login('codex', 'wrong', extra={'Authorization': basic}).status, 401)
        logout_headers = body_headers(b'{}', Cookie=value, Authorization=basic,
                                      **{'X-CSRF-Token': state.body['csrf']})
        logged_out = self.manager.response('POST', '/auth/logout', logout_headers, b'{}')
        self.assertEqual(logged_out.status, 200)
        self.assertTrue(logged_out.body['legacy_basic_active'])
        # A presented expired cookie is authoritative failure, never Basic fallback.
        self.assertIsNone(self.manager.authorize(mixed))
        self.assertEqual(self.manager.response('GET', '/auth/session', mixed).body,
                         {'authenticated': False, 'legacy_basic_active': True})
        # The server cannot clear the browser's Basic cache. Once the cookie is
        # absent, the explicit legacy header still works until the migration ends.
        self.assertEqual(self.manager.authorize(headers(Authorization=basic)), 'desk')
        self.env['DESK_AUTH_LEGACY_BASIC'] = '0'
        self.assertIsNone(self.manager.authorize(headers(Authorization=basic)))
        self.assertEqual(self.login(extra={'Authorization': basic}).status, 400)

    def test_basic_carryover_cannot_logout_without_cookie_and_matching_csrf(self):
        basic = 'Basic ' + base64.b64encode(('desk:' + OWNER).encode()).decode()
        h = body_headers(b'{}', Authorization=basic, **{'X-CSRF-Token': 'not-a-session'})
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, b'{}').status, 403)
        value = cookie(self.login())
        h = body_headers(b'{}', Cookie=value, Authorization=basic, **{'X-CSRF-Token': 'wrong'})
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, b'{}').status, 403)
        for invalid in ('Bearer ' + ANALYST, 'Basic bad', ''):
            self.assertEqual(self.login(extra={'Authorization': invalid}).status, 400)
        for origin in ('https://evil.example', 'null'):
            self.assertEqual(self.login(extra={'Authorization': basic, 'Origin': origin}).status, 403)

    def test_session_ids_rotate_old_cookie_cannot_be_reused_and_failure_does_not_logout(self):
        first = cookie(self.login())
        self.assertEqual(self.login(password='wrong', cookie_value=first).status, 401)
        self.assertTrue(self.state(first).body['authenticated'])
        second = cookie(self.login(cookie_value=first))
        self.assertNotEqual(first, second)
        self.assertFalse(self.state(first).body['authenticated'])
        self.assertTrue(self.state(second).body['authenticated'])

    def test_session_fixation_is_rejected_and_restart_invalidates_all_sessions(self):
        attacker_cookie = auth.COOKIE + '=' + 'A' * 43
        result = self.login(cookie_value=attacker_cookie)
        self.assertEqual(result.status, 200)
        self.assertNotEqual(cookie(result), attacker_cookie)
        replacement = auth.AuthManager(self.env)
        self.assertIsNone(replacement.authorize(headers(Cookie=cookie(result))))

    def test_idle_expiry_boundary_and_activity_refresh(self):
        for name, password, idle in (('codex', CODEX, auth.IDLE_SECONDS), ('desk', OWNER, auth.OWNER_IDLE_SECONDS)):
            self.manager = auth.AuthManager(self.env, clock=lambda: self.now)
            value = cookie(self.login(name, password))
            self.now += idle - 1
            self.assertTrue(self.state(value).body['authenticated'], name)  # refreshes the idle timer
            self.now += idle - 1
            self.assertTrue(self.state(value).body['authenticated'], name)
            self.now += idle
            self.assertFalse(self.state(value).body['authenticated'], name)

    def test_idle_limits_are_per_principal(self):
        self.assertEqual((auth.IDLE_SECONDS, auth.OWNER_IDLE_SECONDS), (30 * 60, 7 * 24 * 3600))
        owner, viewer = cookie(self.login()), cookie(self.login('codex', CODEX))
        self.now += auth.IDLE_SECONDS
        self.assertTrue(self.state(owner).body['authenticated'])
        self.assertFalse(self.state(viewer).body['authenticated'])

    def test_absolute_expiry_survives_continuous_activity_for_owner_and_agent(self):
        for name, password, lifetime in (('desk', OWNER, auth.OWNER_SESSION_SECONDS), ('codex', CODEX, 3600)):
            self.manager = auth.AuthManager(self.env, clock=lambda: self.now)
            value = cookie(self.login(name, password))
            start = self.now
            for elapsed in range(600, lifetime, 600):
                self.now = start + elapsed
                self.assertTrue(self.state(value).body['authenticated'])
            self.now = start + lifetime
            self.assertFalse(self.state(value).body['authenticated'])

    def test_secret_rotation_and_removal_invalidate_existing_cookie_and_basic(self):
        owner_cookie = cookie(self.login())
        codex_cookie = cookie(self.login('codex', CODEX))
        self.env['DESK_DASHBOARD_PASSWORD'] = OWNER + '-rotated'
        self.assertFalse(self.state(owner_cookie).body['authenticated'])
        self.assertTrue(self.state(codex_cookie).body['authenticated'])
        self.env['DESK_CODEX_PASSWORD_HASH'] = auth.password_hash(CODEX + '-rotated')
        self.assertFalse(self.state(codex_cookie).body['authenticated'])
        next_cookie = cookie(self.login('claude', CLAUDE))
        del self.env['DESK_CLAUDE_PASSWORD_HASH']
        self.assertFalse(self.state(next_cookie).body['authenticated'])

    def test_raw_authority_collisions_block_both_sides(self):
        for other in ('DESK_ANALYST_TOKEN', 'DESK_OWNER_TOKEN'):
            with self.subTest(other=other):
                self.env[other] = OWNER
                self.assertEqual(self.login().status, 401)
                self.assertFalse(auth.credential_is_distinct(other, self.env))
                self.assertFalse(auth.credential_is_distinct('DESK_DASHBOARD_PASSWORD', self.env))
                del self.env[other]

    def test_hashed_agent_cannot_share_owner_read_or_analyst_password(self):
        for other in ('DESK_DASHBOARD_PASSWORD', 'DESK_ANALYST_TOKEN', 'DESK_OWNER_TOKEN'):
            with self.subTest(other=other):
                self.env[other] = CODEX
                self.assertEqual(self.login('codex', CODEX).status, 401)
                self.assertFalse(auth.credential_is_distinct(other, self.env))
                self.env[other] = OWNER if other == 'DESK_DASHBOARD_PASSWORD' else 'separate-fixture-token-' + other

    def test_equal_agent_passwords_with_different_salts_are_not_accepted(self):
        self.env['DESK_CLAUDE_PASSWORD_HASH'] = auth.password_hash(CODEX, b'fedcba9876543210')
        self.assertEqual(self.login('codex', CODEX).status, 401)
        self.assertEqual(self.login('claude', CODEX).status, 401)
        self.env['DESK_CLAUDE_PASSWORD_HASH'] = self.codex_hash
        self.assertEqual(self.login('codex', CODEX).status, 401)

    def test_scrypt_config_is_strict_fixed_cost_and_malformed_config_blocks_startup(self):
        for malformed in ('abc', self.codex_hash.replace('scrypt-v1', 'scrypt-v2'),
                          self.codex_hash + '=', 'scrypt$999999999999$anything'):
            self.env['DESK_CODEX_PASSWORD_HASH'] = malformed
            with self.assertRaisesRegex(auth.AuthError, 'invalid_dashboard_credentials'):
                self.manager.validate_config()
        self.env['DESK_CODEX_PASSWORD_HASH'] = self.codex_hash
        self.manager.validate_config()
        credential = self.manager._credentials()['codex']
        with patch.object(auth.hashlib, 'scrypt', wraps=auth.hashlib.scrypt) as run:
            self.assertTrue(credential.matches(CODEX))
            self.assertEqual(run.call_args.kwargs['n'], 16384)
            self.assertEqual(run.call_args.kwargs['r'], 8)
            self.assertEqual(run.call_args.kwargs['p'], 1)

    def test_cookie_requests_and_authority_checks_do_not_repeat_scrypt(self):
        value = cookie(self.login('codex', CODEX))
        auth.credential_is_distinct('DESK_ANALYST_TOKEN', self.env)
        with patch.object(auth.hashlib, 'scrypt', side_effect=AssertionError('expensive rehash on read')):
            for _ in range(5):
                self.assertTrue(self.state(value).body['authenticated'])
                self.assertTrue(auth.credential_is_distinct('DESK_ANALYST_TOKEN', self.env))
        self.env['DESK_ANALYST_TOKEN'] = CODEX
        with patch.object(auth.hashlib, 'scrypt', wraps=auth.hashlib.scrypt) as run:
            self.assertFalse(auth.credential_is_distinct('DESK_ANALYST_TOKEN', self.env))
            self.assertGreater(run.call_count, 0)

    def test_duplicate_cookie_fields_values_and_malformed_cookie_do_not_authorize(self):
        value = cookie(self.login())
        for invalid in (value + '; ' + value, value + '; ' + auth.COOKIE + '=bad',
                        auth.COOKIE + '=bad', value + '; broken', value + '; a=1; a=2'):
            self.assertIsNone(self.manager.authorize(headers(Cookie=invalid)))
            self.assertEqual(self.state(invalid).status, 400)
        duplicate = headers(Cookie=value)
        duplicate['Cookie'] = value
        self.assertIsNone(self.manager.authorize(duplicate))
        self.assertEqual(self.manager.response('GET', '/auth/session', duplicate).status, 400)

    def test_duplicate_sensitive_headers_and_mixed_credentials_fail_closed(self):
        value = cookie(self.login())
        basic = 'Basic ' + base64.b64encode(('desk:' + OWNER).encode()).decode()
        self.assertEqual(self.manager.authorize(headers(Cookie=value, Authorization=basic)), 'desk')
        for invalid in ('Bearer ' + ANALYST, 'Basic invalid', ''):
            self.assertIsNone(self.manager.authorize(headers(Cookie=value, Authorization=invalid)))
        for field, val in (('Host', 'desk.example.test'), ('Origin', ORIGIN),
                           ('X-Forwarded-Proto', 'https'), ('X-Forwarded-Host', 'desk.example.test'), ('Authorization', basic)):
            h = headers(Cookie=value)
            h[field] = val
            h[field] = val
            self.assertIsNone(self.manager.authorize(h), field)
        for field in ('Origin', 'Host', 'X-Forwarded-Proto', 'X-Forwarded-Host', 'X-Desk-Login'):
            body = json.dumps({'username': 'desk', 'password': OWNER}).encode()
            h = body_headers(body)
            if field == 'X-Forwarded-Host':
                h[field] = 'desk.example.test'
            h[field] = h[field]
            self.assertEqual(self.manager.response('POST', '/auth/login', h, body).status, 400, field)

    def test_cross_origin_missing_origin_fetch_site_and_host_mismatch_rejected(self):
        for extra in ({'Origin': 'https://evil.example'}, {'Origin': 'null'},
                      {'Host': 'evil.example'}, {'X-Forwarded-Proto': 'http'},
                      {'X-Forwarded-Proto': 'https,http'}, {'Sec-Fetch-Site': 'cross-site'},
                      {'Sec-Fetch-Site': 'same-site'}, {'X-Desk-Login': ''}):
            self.assertEqual(self.login(extra=extra).status, 403, extra)
        body = json.dumps({'username': 'desk', 'password': OWNER}).encode()
        h = body_headers(body)
        del h['Origin']
        self.assertEqual(self.manager.response('POST', '/auth/login', h, body).status, 400)
        del h['X-Forwarded-Proto']
        self.assertEqual(self.manager.response('POST', '/auth/login', h, body).status, 403)

    def test_origin_cannot_be_taken_from_untrusted_host_or_a_platform_domain(self):
        for origin in ('', 'http://desk.example.test', ORIGIN + '/', ORIGIN + '?x=1',
                       ORIGIN + '#x', 'https://desk.example.test:bad',
                       'https://person:pass@desk.example.test', 'https://desk.example.test\\@evil.example'):
            self.env['DESK_AUTH_ORIGIN'] = origin
            self.assertEqual(self.manager.response('GET', '/login', headers()).status, 503, origin)
        # #1605: DESK_AUTH_ORIGIN is the only source; a platform's domain variable is no longer read.
        self.env['DESK_AUTH_ORIGIN'] = ''
        self.env['PUBLIC_DOMAIN'] = 'desk.example.test'
        self.assertEqual(self.manager.response('GET', '/login', headers()).status, 503)

    def test_loopback_preview_mode_is_explicit_and_never_removes_cookie_security(self):
        self.env['DESK_AUTH_ORIGIN'] = 'http://127.0.0.1:4174'
        self.assertEqual(self.manager.response('GET', '/login', headers()).status, 503)
        local = auth.AuthManager(self.env, allow_loopback_http=True)
        h = Message()
        h['Host'] = '127.0.0.1:4174'
        self.assertEqual(local.response('GET', '/login', h).status, 200)
        self.assertIn('Secure', local._cookie('x' * 43, 100))
        self.env['DESK_AUTH_ORIGIN'] = 'http://example.test'
        self.assertEqual(local.response('GET', '/login', h).status, 503)

    def test_logout_requires_same_session_csrf_origin_and_exact_body(self):
        first, second = cookie(self.login()), cookie(self.login())
        csrf = self.state(first).body['csrf']
        body = b'{}'
        h = body_headers(body, Cookie=second, **{'X-CSRF-Token': csrf})
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, body).status, 403)
        h = body_headers(body, Cookie=first, **{'X-CSRF-Token': csrf, 'Origin': 'https://evil.example'})
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, body).status, 403)
        h = body_headers(body, Cookie=first, **{'X-CSRF-Token': csrf})
        result = self.manager.response('POST', '/auth/logout', h, body)
        self.assertEqual(result.status, 200)
        self.assertIn('Max-Age=0', result.headers['Set-Cookie'])
        self.assertFalse(self.state(first).body['authenticated'])
        self.assertTrue(self.state(second).body['authenticated'])
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, body).status, 403)

    def test_method_query_absolute_target_and_redirect_injection_are_rejected(self):
        for target in ('/auth/login?password=secret', '/login?next=https://evil.example', '/auth/session?token=x',
                       'https://evil.example/auth/login', '//evil.example/auth/login', '/login#password'):
            self.assertEqual(self.manager.response('GET', target, headers()).status, 400, target)
        for route in ('/auth/login', '/auth/logout'):
            self.assertEqual(self.manager.response('GET', route, headers()).status, 405)
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', 'TRACE'):
            self.assertEqual(self.manager.response(method, '/auth/session', headers()).status, 405)
        self.assertEqual(self.manager.response('GET', '/auth/anything', headers()).status, 404)
        body = json.dumps({'username': 'desk', 'password': OWNER, 'redirect': '//evil.example'}).encode()
        self.assertEqual(self.manager.response('POST', '/auth/login', body_headers(body), body).status, 400)

    def test_body_framing_is_bounded_and_strict(self):
        for length, expected in (('0', 413), ('2049', 413), ('99999', 413), ('-1', 400), ('+5', 400), ('1,1', 400), (' 5', 400)):
            h = body_headers(b'{}')
            h.replace_header('Content-Length', length)
            self.assertEqual(self.manager.response('POST', '/auth/login', h, b'{}').status, expected)
        for extra in ({'Transfer-Encoding': 'chunked'}, {'Content-Encoding': 'gzip'}):
            self.assertEqual(self.manager.response('POST', '/auth/login', body_headers(b'{}', **extra), b'{}').status, 400)
        for field in ('Content-Length', 'Content-Type'):
            h = body_headers(b'{}')
            h[field] = h[field]
            self.assertEqual(self.manager.response('POST', '/auth/login', h, b'{}').status, 400)
        h = body_headers(b'{}')
        h.replace_header('Content-Type', 'text/plain')
        self.assertEqual(self.manager.response('POST', '/auth/login', h, b'{}').status, 415)
        h = body_headers(b'{}')
        del h['Content-Length']
        self.assertEqual(self.manager.response('POST', '/auth/login', h, b'{}').status, 400)

    def test_invalid_json_unicode_duplicate_keys_and_extra_fields_fail_safely(self):
        for body in (b'not-json', b'null', b'[]', b'1', b'{"username":"desk","password":null}',
                     b'{"username":"desk","username":"codex","password":"x"}',
                     b'{"username":"desk","password":"\\ud800"}', b'{"username":"desk","password":"x","next":"/"}',
                     b'\xff', b'[' * 1000 + b']' * 1000):
            self.assertEqual(self.manager.response('POST', '/auth/login', body_headers(body), body).status, 400, body[:60])

    def test_rate_limits_bound_guessing_without_expensive_work_and_expire(self):
        for _ in range(auth.CLIENT_ATTEMPTS):
            self.assertEqual(self.login(password='wrong').status, 401)
        with patch.object(auth.Credential, 'matches', side_effect=AssertionError('hash after rate limit')):
            response = self.login()
        self.assertEqual(response.status, 429)
        self.assertGreater(int(response.headers['Retry-After']), 0)
        self.now += auth.RATE_WINDOW
        self.assertEqual(self.login().status, 200)

    def test_other_client_failures_and_agent_hash_budget_do_not_lock_out_owner(self):
        for i in range(auth.CLIENT_ATTEMPTS):
            self.assertEqual(self.login(password='wrong', client='attacker').status, 401)
        self.assertEqual(self.login(client='owner').status, 200)
        for i in range(auth.GLOBAL_ATTEMPTS):
            self.assertEqual(self.manager._rate(str(i), 'codex', self.now, expensive=True), 0)
        self.assertGreater(self.manager._rate('other', 'claude', self.now, expensive=True), 0)
        with patch.object(auth.hashlib, 'scrypt', side_effect=AssertionError('owner is cheap')):
            self.assertEqual(self.login(client='owner').status, 200)
        self.assertEqual(self.login('codex', CODEX, client='codex-user').status, 429)
        for i in range(auth.MAX_CLIENTS + 20):
            self.manager._rate(f'many-{i}', 'invalid', self.now)
        self.assertLessEqual(len(self.manager._clients), auth.MAX_CLIENTS)
        self.assertLessEqual(len(self.manager._attempts), auth.GLOBAL_ATTEMPTS)

    def test_trusted_edge_client_identity_is_single_valid_ip_other_proxies_use_socket(self):
        h = headers(**{'X-Real-IP': '203.0.113.7'})
        self.assertEqual(self.manager.client(h, '127.0.0.1'), '127.0.0.1')
        self.env['DESK_TRUST_REAL_IP'] = '1'
        self.assertEqual(self.manager.client(h, '127.0.0.1'), '203.0.113.7')
        self.assertEqual(self.manager.client(headers(), '127.0.0.1'), '127.0.0.1')
        self.assertEqual(self.manager.client(headers(**{'X-Real-IP': '2001:db8::1'}), '127.0.0.1'), '2001:db8::1')
        for value in ('unknown', '203.0.113.7,203.0.113.8', '203.0.113.7:8000'):
            with self.assertRaises(auth.AuthError):
                self.manager.client(headers(**{'X-Real-IP': value}), '127.0.0.1')
        h['X-Real-IP'] = '203.0.113.8'
        with self.assertRaises(auth.AuthError):
            self.manager.client(h, '127.0.0.1')

    def test_session_capacity_is_bounded_without_evicting_other_sessions(self):
        with patch.object(auth, 'MAX_SESSIONS', 2):
            first, second = cookie(self.login()), cookie(self.login('codex', CODEX))
            self.assertEqual(self.login('claude', CLAUDE).status, 503)
            self.assertTrue(self.state(first).body['authenticated'])
            self.assertTrue(self.state(second).body['authenticated'])
            rotated = self.login(cookie_value=first)
            self.assertEqual(rotated.status, 200)
            self.assertEqual(len(self.manager._sessions), 2)

    def test_viewers_cannot_consume_owner_capacity_or_evict_existing_sessions(self):
        with patch.object(auth, 'VIEWER_MAX_SESSIONS', 2), patch.object(auth, 'MAX_SESSIONS', 5):
            viewers = [cookie(self.login(name, password)) for name, password in
                       (('codex', CODEX), ('codex', CODEX), ('claude', CLAUDE), ('claude', CLAUDE))]
            for name, password in (('codex', CODEX), ('claude', CLAUDE)):
                self.assertEqual(self.login(name, password).status, 503)
            owner = cookie(self.login())
            for value in (*viewers, owner):
                self.assertTrue(self.state(value).body['authenticated'])
            rotated = self.login('codex', CODEX, cookie_value=viewers[0])
            self.assertEqual(rotated.status, 200)
            self.assertFalse(self.state(viewers[0]).body['authenticated'])
            self.assertTrue(self.state(viewers[1]).body['authenticated'])
            self.assertTrue(self.state(owner).body['authenticated'])
            # Switching the owner browser to a full viewer identity must not
            # invalidate the owner session before refusing the new one.
            self.assertEqual(self.login('claude', CLAUDE, cookie_value=owner).status, 503)
            self.assertTrue(self.state(owner).body['authenticated'])

    def test_concurrent_logins_have_distinct_ids_and_respect_capacity(self):
        barrier = threading.Barrier(6)
        def run(i):
            barrier.wait()
            return self.login(client=str(i))
        with patch.object(auth, 'MAX_SESSIONS', 4), ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(run, range(6)))
        accepted = [result for result in results if result.status == 200]
        self.assertEqual(len(accepted), 4)
        self.assertEqual(len({cookie(result) for result in accepted}), 4)
        self.assertEqual(len(self.manager._sessions), 4)

    def test_viewer_hash_does_not_block_owner_operations(self):
        owner = cookie(self.login())
        viewer = cookie(self.login('claude', CLAUDE))
        csrf = self.state(owner).body['csrf']
        auth.credential_is_distinct('DESK_ANALYST_TOKEN', self.env)
        def owner_operations():
            authorized = self.manager.authorize(headers(Cookie=owner), 'GET', '/api/desk')
            state = self.state(viewer)
            logged_in = self.login(client='owner-during-hash')
            h = body_headers(b'{}', Cookie=owner, **{'X-CSRF-Token': csrf})
            logged_out = self.manager.response('POST', '/auth/logout', h, b'{}')
            return authorized, state, logged_in, logged_out, auth.credential_is_distinct('DESK_ANALYST_TOKEN', self.env)

        with self.paused_viewer_hashes('held-viewer') as (start, entered, release):
            pending, _ = start('held-viewer', lambda: self.login('codex', CODEX))
            self.assertTrue(entered['held-viewer'].wait(5), 'viewer did not reach verification')
            progress, done = start('owner-operations', owner_operations)
            self.assertTrue(done.wait(5), 'owner operations blocked behind the paused viewer hash')
            authorized, state, logged_in, logged_out, distinct = progress.result()
            self.assertEqual(authorized, 'desk')
            self.assertTrue(state.body['authenticated'])
            self.assertEqual((logged_in.status, logged_out.status), (200, 200))
            self.assertTrue(distinct)
            self.assertFalse(pending.done())
            release['held-viewer'].set()
            self.assertEqual(pending.result(5).status, 200)
        self.assertFalse(self.state(owner).body['authenticated'])

    def test_viewer_hash_slots_are_bounded_nonblocking_and_reusable(self):
        owner = cookie(self.login())
        names = [f'held-{i}' for i in range(auth.MAX_HASH_LOGINS)]
        with self.paused_viewer_hashes(*names, 'replacement') as (start, entered, release):
            pending = []
            for name in names:
                request, _ = start(name, lambda name=name: self.login('codex', CODEX, client=name))
                pending.append(request)
                self.assertTrue(entered[name].wait(5))
            extra, done = start('excess-viewer', lambda: self.login('codex', CODEX, cookie_value=owner, client='excess'))
            self.assertTrue(done.wait(5), 'excess viewer waited for a hash slot')
            self.assertEqual(extra.result().status, 429)
            self.assertEqual(extra.result().headers.get('Retry-After'), '1')
            self.assertNotIn('Set-Cookie', extra.result().headers)
            self.assertTrue(self.state(owner).body['authenticated'])
            self.assertEqual(len(self.manager._hash_inflight), auth.MAX_HASH_LOGINS)
            self.assertEqual(len(self.manager._attempts), auth.MAX_HASH_LOGINS)
            release[names[0]].set()
            self.assertEqual(pending[0].result(5).status, 200)
            replacement, _ = start('replacement', lambda: self.login('claude', CLAUDE, client='replacement'))
            self.assertTrue(entered['replacement'].wait(5))
            self.assertEqual(len(self.manager._hash_inflight), auth.MAX_HASH_LOGINS)
            for name in (*names, 'replacement'):
                release[name].set()
            self.assertEqual(replacement.result(5).status, 200)
            self.assertTrue(all(request.result(5).status == 200 for request in pending))
        self.assertEqual(self.manager._hash_inflight, {})

    def test_success_does_not_clear_other_inflight_client_reservations(self):
        # A third global slot makes the per-client reservation check independent
        # of global saturation: success must not clear the other pending request.
        with patch.object(auth, 'MAX_HASH_LOGINS', 3), patch.object(auth, 'CLIENT_ATTEMPTS', 2):
            with self.paused_viewer_hashes('first', 'second', 'third') as (start, entered, release):
                first, _ = start('first', lambda: self.login('codex', CODEX, client='same-client'))
                self.assertTrue(entered['first'].wait(5))
                second, _ = start('second', lambda: self.login('codex', 'wrong', client='same-client'))
                self.assertTrue(entered['second'].wait(5))
                release['first'].set()
                self.assertEqual(first.result(5).status, 200)
                third, _ = start('third', lambda: self.login('codex', CODEX, client='same-client'))
                self.assertTrue(entered['third'].wait(5))
                fourth, done = start('fourth', lambda: self.login('codex', CODEX, client='same-client'))
                self.assertTrue(done.wait(5))
                self.assertEqual(fourth.result().body, {'error': 'rate_limited'})
                self.assertEqual(len(self.manager._hash_inflight), 2)
                self.assertEqual(len(self.manager._attempts), 3)
                release['third'].set()
                self.assertEqual(third.result(5).status, 200)
                release['second'].set()
                self.assertEqual(second.result(5).status, 401)
        self.assertEqual(len(self.manager._bucket('same-client', 'codex', self.now)), 1)
        self.assertEqual(self.manager._hash_inflight, {})

    def test_viewer_commit_rejects_any_credential_change_without_rehash_or_cookie_eviction(self):
        different_salt_same_password = auth.password_hash(CODEX, b'new-viewer-salt!')
        changes = [(key, CODEX) for key in auth.CREDENTIAL_KEYS]
        changes += [('DESK_CLAUDE_PASSWORD_HASH', different_salt_same_password),
                    ('DESK_CODEX_PASSWORD_HASH', different_salt_same_password),
                    ('DESK_CODEX_PASSWORD_HASH', ''), ('DESK_CLAUDE_PASSWORD_HASH', 'malformed'),
                    ('DESK_ANALYST_TOKEN', ANALYST + '-unrelated-rotation')]
        initial = self.env.copy()
        for key, value in changes:
            with self.subTest(key=key, value_kind='removed' if not value else 'changed'):
                self.env = initial.copy()
                self.manager = auth.AuthManager(self.env, clock=lambda: self.now)
                prior = cookie(self.login())
                token = prior.split('=', 1)[1]
                with self.paused_viewer_hashes('stale') as (start, entered, release):
                    with patch.object(auth.hashlib, 'scrypt', wraps=auth.hashlib.scrypt) as hashes:
                        pending, _ = start('stale', lambda: self.login('codex', CODEX, cookie_value=prior))
                        self.assertTrue(entered['stale'].wait(5))
                        self.env[key] = value
                        release['stale'].set()
                        response = pending.result(5)
                        self.assertEqual(response.status, 401)
                        self.assertNotIn('Set-Cookie', response.headers)
                        # Two checks of the admission snapshot, no costly cache
                        # refresh while rejecting changed authority/configuration.
                        self.assertEqual(hashes.call_count, 2)
                self.assertEqual(set(self.manager._sessions), {auth.token_id(token)})
                self.assertEqual(self.manager._hash_inflight, {})

    def test_viewer_commit_uses_fresh_time_to_prune_and_start_its_session(self):
        with patch.object(auth, 'MAX_SESSIONS', 1):
            prior = cookie(self.login('claude', CLAUDE))  # a viewer: idle after 30 minutes
            with self.paused_viewer_hashes('slow') as (start, entered, release):
                pending, _ = start('slow', lambda: self.login('codex', CODEX))
                self.assertTrue(entered['slow'].wait(5))
                self.now += auth.IDLE_SECONDS
                release['slow'].set()
                response = pending.result(5)
            self.assertEqual(response.status, 200)
            session = self.manager._sessions[auth.token_id(cookie(response).split('=', 1)[1])]
            self.assertEqual((session.created, session.touched), (self.now, self.now))
            self.assertEqual(self.state(cookie(response)).body['expires_in_s'], 3600)
            self.assertFalse(self.state(prior).body['authenticated'])

    def test_viewer_commit_rechecks_capacity_after_concurrent_owner_login(self):
        with patch.object(auth, 'MAX_SESSIONS', 1):
            with self.paused_viewer_hashes('viewer') as (start, entered, release):
                pending, _ = start('viewer', lambda: self.login('codex', CODEX))
                self.assertTrue(entered['viewer'].wait(5))
                owner = cookie(self.login(client='owner'))
                release['viewer'].set()
                response = pending.result(5)
            self.assertEqual(response.body, {'error': 'session_capacity'})
            self.assertNotIn('Set-Cookie', response.headers)
            self.assertTrue(self.state(owner).body['authenticated'])
            self.assertEqual(len(self.manager._sessions), 1)
            self.assertEqual(self.manager._hash_inflight, {})

    def test_concurrent_viewers_sharing_prior_cookie_cannot_exceed_capacity_or_evict_winner(self):
        with patch.object(auth, 'MAX_SESSIONS', 1):
            prior = cookie(self.login())
            with self.paused_viewer_hashes('first', 'second') as (start, entered, release):
                first, _ = start('first', lambda: self.login('codex', CODEX, cookie_value=prior, client='first'))
                self.assertTrue(entered['first'].wait(5))
                second, _ = start('second', lambda: self.login('claude', CLAUDE, cookie_value=prior, client='second'))
                self.assertTrue(entered['second'].wait(5))
                release['first'].set()
                winner = first.result(5)
                self.assertEqual(winner.status, 200)
                winner_cookie = cookie(winner)
                self.assertFalse(second.done())
                self.assertEqual(set(self.manager._sessions), {auth.token_id(winner_cookie.split('=', 1)[1])})
                release['second'].set()
                refused = second.result(5)
                self.assertEqual((refused.status, refused.body), (503, {'error': 'session_capacity'}))
                self.assertNotIn('Set-Cookie', refused.headers)
            self.assertEqual(set(self.manager._sessions), {auth.token_id(winner_cookie.split('=', 1)[1])})
            self.assertTrue(self.state(winner_cookie).body['authenticated'])
            self.assertEqual(self.state(winner_cookie).body['principal'], 'codex')
            self.assertFalse(self.state(prior).body['authenticated'])
            self.assertEqual(self.manager._hash_inflight, {})

    def test_viewer_hash_exception_releases_slot_without_session_or_cookie_change(self):
        owner = cookie(self.login())
        for error in (ValueError('fixture scrypt failure'), MemoryError(), RuntimeError('unexpected fixture failure')):
            with self.subTest(error=type(error).__name__), patch.object(auth, 'MAX_HASH_LOGINS', 1):
                with self.paused_viewer_hashes('failed', errors={'failed': error}) as (start, entered, release):
                    pending, _ = start('failed', lambda: self.login('codex', CODEX, cookie_value=owner))
                    self.assertTrue(entered['failed'].wait(5))
                    self.assertTrue(self.state(owner).body['authenticated'])
                    release['failed'].set()
                    if isinstance(error, RuntimeError):
                        with self.assertRaises(RuntimeError):
                            pending.result(5)
                    else:
                        response = pending.result(5)
                        self.assertEqual((response.status, response.body), (503, {'error': 'authentication_unavailable'}))
                        self.assertNotIn('Set-Cookie', response.headers)
                self.assertEqual(self.manager._hash_inflight, {})
                self.assertTrue(self.state(owner).body['authenticated'])
                self.assertEqual(self.login('codex', CODEX).status, 200)

    def test_public_login_page_is_accessible_without_data_or_secrets(self):
        self.env.update(STAGING='1', DESK_COMMIT_SHA='aaf916ef16aca59b')
        page = self.manager.response('GET', '/login', headers())
        self.assertEqual(page.status, 200)
        text = page.body.decode()
        self.assertIn('Staging · paper &amp; demo', text)
        self.assertIn('build aaf916e', text)
        self.assertIn('autocomplete="username"', text)
        self.assertIn('autocomplete="current-password"', text)
        self.assertIn('role="status"', text)
        for value in (OWNER, CODEX, CLAUDE, ANALYST, self.codex_hash):
            self.assertNotIn(value, text)
        self.env['DESK_COMMIT_SHA'] = '<script'
        self.assertIn(b'build unknown', self.manager.response('GET', '/login', headers()).body)
        script = self.manager.response('GET', '/login.js', headers()).body.decode()
        self.assertNotIn('localStorage', script)
        self.assertNotIn('sessionStorage', script)
        self.assertNotIn('innerHTML', script)
        # C1: the field is never cleared (password managers), the form has stable ids and no username hint.
        self.assertNotIn("password.value = ''", script)
        self.assertIn('id="username" name="username"', text)
        self.assertIn('id="password" name="password"', text)
        self.assertIn('id="show-password"', text)
        self.assertNotIn('desk, codex or claude', text)

    def test_public_legal_page_needs_no_session_and_the_login_links_it(self):
        page = self.manager.response('GET', '/legal', headers())
        self.assertEqual((page.status, page.content_type), (200, 'text/html; charset=utf-8'))
        text = page.body.decode()
        for line in ('All rights reserved', 'not investment', 'paper', 'Data sources', 'Lightweight Charts'):
            self.assertIn(line, text)
        self.assertNotIn('<script', text)
        self.assertTrue(auth.handles('/legal'))
        self.assertIn('href="/legal"', self.manager.response('GET', '/login', headers()).body.decode())


class LegacyBasicThrottleTests(unittest.TestCase):
    """#522 step 2 (SEC155 AUTH-1): an explicit legacy owner Basic check is a sign-in attempt. Its failures count in the
    JSON form's own (client, 'desk') bucket, on every path that checks the header. While that bucket is full, every
    Basic check answers 429 before comparing anything, the right password included. A right one clears nothing: only a
    successful form sign-in clears the bucket. Before, no Basic check was counted. Invented credentials only."""

    def setUp(self):
        self.env = {'DESK_DASHBOARD_PASSWORD': OWNER, 'DESK_ANALYST_TOKEN': ANALYST,
                    'DESK_AUTH_ORIGIN': ORIGIN}
        self.now = 1000.0
        self.manager = auth.AuthManager(self.env, clock=lambda: self.now)

    @staticmethod
    def basic(password, name='desk'):
        return 'Basic ' + base64.b64encode((name + ':' + password).encode()).decode()

    def read(self, password, client='attacker', **extra):
        """A dashboard page or API read (authorize): the principal, None, or the (status, code, wait) it raises."""
        try:
            return self.manager.authorize(headers(Authorization=self.basic(password), **extra), 'GET', '/api/desk', client)
        except auth.AuthError as error:
            return error.status, error.code, error.retry_after

    def form(self, password, client='attacker', name='desk', **extra):
        body = json.dumps({'username': name, 'password': password}).encode()
        return self.manager.response('POST', '/auth/login', body_headers(body, **extra), body, client)

    def failures(self, client):
        return len(self.manager._clients.get(hashlib.sha256((client + '\x00desk').encode()).digest(), ()))

    def test_after_ten_failed_basic_checks_the_next_is_refused_even_when_right(self):
        for _ in range(auth.CLIENT_ATTEMPTS):
            self.assertIsNone(self.read('wrong-guess'))
        for password in ('wrong-guess', OWNER):
            status, code, wait = self.read(password)
            self.assertEqual((status, code), (429, 'rate_limited'), password)
            self.assertTrue(0 < wait <= auth.RATE_WINDOW + 1, password)
        # Every other path that checks Basic, and the form itself, answer the form's 429 with Retry-After.
        session = self.manager.response('GET', '/auth/session', headers(Authorization=self.basic(OWNER)), client='attacker')
        carried = self.form(OWNER, Authorization=self.basic(OWNER))
        for where, response in (('session', session), ('login carryover', carried), ('form', self.form(OWNER))):
            self.assertEqual((response.status, response.body), (429, {'error': 'rate_limited'}), where)
            self.assertGreater(int(response.headers['Retry-After']), 0, where)
            self.assertNotIn('WWW-Authenticate', response.headers, where)
            self.assertNotIn('Set-Cookie', response.headers, where)
        self.assertEqual(self.failures('attacker'), auth.CLIENT_ATTEMPTS)  # a refusal is not a new failure, as in the form
        self.now += auth.RATE_WINDOW
        self.assertEqual(self.read(OWNER), 'desk')

    def test_every_path_that_checks_basic_counts_one_failure_per_request(self):
        wrong = self.basic('wrong-guess')
        value = cookie(self.form(OWNER, client='owner'))
        paths = {
            'page or API read': lambda h: self.manager.authorize(h, 'GET', '/', 'c1'),
            'read with a session cookie': lambda h: self.manager.authorize(headers(Cookie=value, Authorization=wrong), 'GET', '/', 'c2'),
            'session state': lambda h: self.manager.response('GET', '/auth/session', h, client='c3'),
            'login carryover': lambda h: self.form(OWNER, client='c4', Authorization=wrong),
            'logout carryover': lambda h: self.manager.response('POST', '/auth/logout', body_headers(
                b'{}', Cookie=value, Authorization=wrong, **{'X-CSRF-Token': 'x'}), b'{}', 'c5'),
            'viewer basic': lambda h: self.manager.authorize(headers(Authorization=self.basic(CODEX, 'codex')), 'GET', '/', 'c6'),
        }
        for client, (where, check) in zip(('c1', 'c2', 'c3', 'c4', 'c5', 'c6'), paths.items()):
            result = check(headers(Authorization=wrong))
            self.assertIn(getattr(result, 'status', result), (None, 400), where)
            self.assertEqual(self.failures(client), 1, where)
        # A right header checked several times in one request (session state checks it twice) leaves nothing counted.
        state = self.manager.response('GET', '/auth/session', headers(Cookie=value, Authorization=self.basic(OWNER)), client='c7')
        self.assertEqual((state.status, state.body['legacy_basic_active'], self.failures('c7')), (200, True, 0))

    def test_form_and_basic_guesses_share_one_bucket(self):
        for i in range(auth.CLIENT_ATTEMPTS):
            if i % 2:
                self.assertEqual(self.form('wrong-guess').status, 401)
            else:
                self.assertIsNone(self.read('wrong-guess'))
        self.assertEqual(self.form(OWNER).status, 429)
        self.assertEqual(self.read(OWNER)[0], 429)

    def test_another_client_is_not_limited_and_a_trusted_edge_keys_on_x_real_ip(self):
        for _ in range(auth.CLIENT_ATTEMPTS):
            self.read('wrong-guess')
        self.assertEqual(self.read(OWNER, client='owner'), 'desk')
        self.assertEqual(self.form(OWNER, client='owner').status, 200)
        self.env['DESK_TRUST_REAL_IP'] = '1'
        for _ in range(auth.CLIENT_ATTEMPTS):  # one edge peer, the visitor in X-Real-IP (docs/operations/auth.md)
            self.read('wrong-guess', client='10.0.0.1', **{'X-Real-IP': '203.0.113.7'})
        self.assertEqual(self.read(OWNER, client='10.0.0.1', **{'X-Real-IP': '203.0.113.7'})[0], 429)
        self.assertEqual(self.read(OWNER, client='10.0.0.1', **{'X-Real-IP': '203.0.113.8'}), 'desk')
        # A malformed visitor header fails closed before any compare, as it does for the form.
        self.assertIsNone(self.read(OWNER, client='10.0.0.1', **{'X-Real-IP': 'unknown'}))

    def test_only_a_form_sign_in_clears_the_bucket_never_a_basic_success(self):
        for _ in range(auth.CLIENT_ATTEMPTS - 1):
            self.read('wrong-guess')
        self.assertEqual(self.read(OWNER), 'desk')
        self.assertEqual(self.failures('attacker'), auth.CLIENT_ATTEMPTS - 1)  # a Basic success refunds nothing
        self.assertIsNone(self.read('wrong-guess'))
        self.assertEqual((self.read(OWNER)[0], self.form(OWNER).status), (429, 429))
        self.now += auth.RATE_WINDOW
        for _ in range(auth.CLIENT_ATTEMPTS - 1):
            self.read('wrong-guess')
        self.assertEqual(self.form(OWNER).status, 200)  # a form success clears Basic failures
        self.assertEqual(self.failures('attacker'), 0)
        for _ in range(auth.CLIENT_ATTEMPTS - 1):
            self.assertEqual(self.form('wrong-guess').status, 401)
        self.assertEqual(self.read(OWNER), 'desk')  # and a Basic success does not clear form failures
        self.assertEqual(self.failures('attacker'), auth.CLIENT_ATTEMPTS - 1)

    def test_owner_basic_reads_do_not_buy_an_attacker_more_compared_guesses(self):
        """QA #533 round 2: with the old clear-on-success, six owner reads gave an attacker sharing the owner's client key
        64 compared guesses in one window instead of 10."""
        compares = []
        real = auth.hmac.compare_digest
        def spy(a, b):
            compares.extend([a] if a.startswith(b'Basic ') else [])
            return real(a, b)
        attacker = []
        with patch.object(auth.hmac, 'compare_digest', side_effect=spy):
            for _ in range(auth.CLIENT_ATTEMPTS - 1):
                attacker.append(self.read('wrong-guess', client='shared'))
            self.assertEqual(self.read(OWNER, client='shared'), 'desk')  # the owner's read succeeds, clears nothing
            attacker.append(self.read('wrong-guess', client='shared'))  # the 10th failure
            attacker.append(self.read('wrong-guess', client='shared'))  # the 11th: refused
            owner_reads = [self.read(OWNER, client='shared') for _ in range(6)]
            for _ in range(50):
                attacker.append(self.read('wrong-guess', client='shared'))
        self.assertEqual(attacker[:auth.CLIENT_ATTEMPTS], [None] * auth.CLIENT_ATTEMPTS)
        self.assertEqual(attacker[auth.CLIENT_ATTEMPTS:], [(429, 'rate_limited', auth.RATE_WINDOW + 1)] * 51)
        self.assertEqual(owner_reads, [(429, 'rate_limited', auth.RATE_WINDOW + 1)] * 6)  # the documented shared-key edge
        self.assertEqual(len(compares), auth.CLIENT_ATTEMPTS + 1)  # ten guesses plus the owner's one compared read
        self.assertEqual(self.failures('shared'), auth.CLIENT_ATTEMPTS)

    def test_an_owner_on_basic_with_occasional_typos_is_never_limited_like_the_form(self):
        """Without the refund, an owner on Basic alone keeps the form's allowance: ten failures in any rolling minute,
        each ageing out after 60 s. A reader with up to nine typos a minute is never limited, as on the form. The one
        difference: ten or more typos within one minute, even between successes, wait until the oldest ages out, where
        the form's own success would have cleared them (docs/operations/auth.md)."""
        last = {}
        def form(password, client):  # a browser signing in again rotates its own session, so the cap is never reached
            response = self.form(password, client, **({'Cookie': last['cookie']} if last else {}))
            if response.status == 200:
                last['cookie'] = cookie(response)
            return response.status
        for guess, client in ((self.read, 'basic'), (form, 'form')):
            answers = []
            for i in range(300):  # a read every 2 s for 10 minutes, every fourth one a typo: 7.5 typos a minute
                self.now += 2
                answers.append(guess('typo-password' if i % 4 == 3 else OWNER, client))
            self.assertEqual(set(answers), {None, 'desk'} if client == 'basic' else {401, 200}, client)
            self.now += auth.RATE_WINDOW
            for _ in range(auth.CLIENT_ATTEMPTS):  # the boundary: ten typos in one minute, each followed by a success
                self.now += 1
                guess('typo-password', client)
                guess(OWNER, client)
            wait = auth.RATE_WINDOW - (auth.CLIENT_ATTEMPTS - 1) + 1  # until the first of the ten ages out
            self.assertEqual(guess(OWNER, client), (429, 'rate_limited', wait) if client == 'basic' else 200, client)

    def test_bearer_tokens_and_disabled_basic_are_never_counted(self):
        for _ in range(3 * auth.CLIENT_ATTEMPTS):  # the analyst's bearer reads /api/* after authorize declines it
            self.assertIsNone(self.manager.authorize(headers(Authorization='Bearer ' + ANALYST), 'GET', '/api/desk', 'analyst'))
        self.assertEqual(self.failures('analyst'), 0)
        self.env['DESK_AUTH_LEGACY_BASIC'] = '0'
        for _ in range(3 * auth.CLIENT_ATTEMPTS):  # no check, no oracle, nothing counted
            self.assertIsNone(self.read('wrong-guess'))
        self.assertIsNone(self.read(OWNER))
        self.assertEqual((self.failures('attacker'), self.form(OWNER).status), (0, 200))

    def test_bucket_cap_and_oldest_first_eviction_are_unchanged(self):
        """Basic creates and evicts buckets exactly as the form does (SEC155 AUTH-3, eviction of a full bucket, is a
        separate follow-up and deliberately unchanged here)."""
        for guess in (lambda password, client: self.form(password, client).status,
                      lambda password, client: self.read(password, client)):
            self.manager = auth.AuthManager(self.env, clock=lambda: self.now)
            for _ in range(auth.CLIENT_ATTEMPTS):
                guess('wrong-guess', 'first')
            self.assertIn(guess(OWNER, 'first'), (429, (429, 'rate_limited', auth.RATE_WINDOW + 1)))
            for i in range(auth.MAX_CLIENTS + 20):
                guess('wrong-guess', f'other-{i}')
            self.assertEqual(len(self.manager._clients), auth.MAX_CLIENTS)
            self.assertEqual(self.failures('first'), 0)  # evicted oldest-first
            self.assertIn(guess(OWNER, 'first'), (200, 'desk'))

    def test_while_limited_right_and_wrong_do_identical_work(self):
        for _ in range(auth.CLIENT_ATTEMPTS):
            self.read('wrong-guess')
        with patch.object(auth.hmac, 'compare_digest', side_effect=AssertionError('compared while limited')):
            self.assertEqual(self.read(OWNER), self.read('wrong-guess'))
            self.assertEqual(self.read(OWNER, Cookie=auth.COOKIE + '=' + 'A' * 43)[0], 429)
        samples = {OWNER: [], 'wrong-guess': []}
        for _ in range(400):  # interleaved, medians: a coarse check that no extra work runs for either
            for password in samples:
                start = time.perf_counter()
                self.read(password)
                samples[password].append(time.perf_counter() - start)
        ratio = statistics.median(samples[OWNER]) / statistics.median(samples['wrong-guess'])
        self.assertLess(abs(math.log(ratio)), math.log(1.5), ratio)


class AdapterTests(unittest.TestCase):
    class Connection:
        def __init__(self):
            self.timeout = None
        def gettimeout(self):
            return self.timeout
        def settimeout(self, value):
            self.timeout = value

    class Handler:
        def __init__(self, target, request_headers, body=b'', method='POST'):
            self.path, self.headers, self.command = target, request_headers, method
            self.client_address = ('127.0.0.1', 12345)
            self.rfile = io.BytesIO(body)
            self.connection = AdapterTests.Connection()
            self.close_connection = False
            self.output = None
        def respond(self, status, body, content_type, headers):
            self.output = (status, body, content_type, headers)

    def setUp(self):
        self.manager = auth.AuthManager({'DESK_DASHBOARD_PASSWORD': OWNER, 'DESK_AUTH_ORIGIN': ORIGIN})

    def test_oversized_or_cross_origin_body_rejected_before_read(self):
        for h in (body_headers(b'{}', **{'Content-Length': '9999'}),
                  body_headers(b'{}', Origin='https://evil.example')):
            handler = self.Handler('/auth/login', h, b'{}')
            with patch.object(handler.rfile, 'read1', side_effect=AssertionError('body must not be read')):
                auth.handle(handler, self.manager)
            self.assertIn(handler.output[0], (403, 413))
            self.assertTrue(handler.close_connection)

    def test_carried_basic_is_counted_and_refused_before_the_body_is_read(self):
        """#522: handle() checks a carried Basic header before it reads a login body; that check counts and refuses."""
        wrong = 'Basic ' + base64.b64encode(b'desk:wrong-guess').decode()
        right = 'Basic ' + base64.b64encode(('desk:' + OWNER).encode()).decode()
        body = json.dumps({'username': 'desk', 'password': OWNER}).encode()
        for _ in range(auth.CLIENT_ATTEMPTS):
            handler = self.Handler('/auth/login', body_headers(body, Authorization=wrong), body)
            auth.handle(handler, self.manager)
            self.assertEqual(handler.output[:2], (400, {'error': 'ambiguous_credentials'}))
        handler = self.Handler('/auth/login', body_headers(body, Authorization=right), body)
        with patch.object(handler.rfile, 'read1', side_effect=AssertionError('body must not be read')):
            auth.handle(handler, self.manager)
        self.assertEqual(handler.output[:2], (429, {'error': 'rate_limited'}))
        self.assertGreater(int(handler.output[3]['Retry-After']), 0)
        self.assertEqual(handler.output[3]['Referrer-Policy'], 'no-referrer')
        self.assertEqual(len(self.manager._sessions), 0)
        # They were counted for the socket client: its dashboard reads are limited too, another peer's login is not.
        with self.assertRaises(auth.AuthError) as limited:
            self.manager.authorize(headers(Authorization=right), 'GET', '/', '127.0.0.1')
        self.assertEqual(limited.exception.status, 429)
        handler = self.Handler('/auth/login', body_headers(body, Authorization=right), body)
        handler.client_address = ('127.0.0.2', 12345)
        auth.handle(handler, self.manager)
        self.assertEqual(handler.output[0], 200)

    def test_short_and_timed_out_body_fail_safely_and_restore_timeout(self):
        h = body_headers(b'{}')
        h.replace_header('Content-Length', '20')
        handler = self.Handler('/auth/login', h, b'{}')
        auth.handle(handler, self.manager)
        self.assertEqual(handler.output[0], 400)
        handler = self.Handler('/auth/login', body_headers(b'{}'), b'{}')
        with patch.object(handler.rfile, 'read1', side_effect=TimeoutError):
            auth.handle(handler, self.manager)
        self.assertEqual(handler.output[:2], (408, {'error': 'incomplete_body'}))
        self.assertIsNone(handler.connection.timeout)
        self.assertEqual(handler.output[3]['Referrer-Policy'], 'no-referrer')
        self.assertNotIn('Access-Control-Allow-Origin', handler.output[3])

    def test_slow_trickle_has_total_deadline_not_a_resettable_idle_timeout(self):
        body = json.dumps({'username': 'desk', 'password': OWNER}).encode()
        handler = self.Handler('/auth/login', body_headers(body), body)
        clock = [1000.0]
        class Trickle:
            def __init__(self):
                self.sent = 0
            def read1(self, size):
                # Every byte arrives before the previous five-second idle limit.
                clock[0] += 0.4
                piece = body[self.sent:self.sent + 1]
                self.sent += len(piece)
                return piece
            def read(self, size):
                # Counterexample for the old buffered read(size): it waits until
                # all slowly arriving bytes are accumulated, beyond the deadline.
                clock[0] += 0.4 * size
                self.sent += size
                return body[:size]
        handler.rfile = Trickle()
        with patch.object(auth.time, 'monotonic', side_effect=lambda: clock[0]):
            auth.handle(handler, self.manager)
        self.assertEqual(handler.output[:2], (408, {'error': 'incomplete_body'}))
        self.assertLess(handler.rfile.sent, len(body))
        self.assertLess(clock[0] - 1000, 5.5)
        self.assertTrue(handler.close_connection)
        self.assertIsNone(handler.connection.timeout)
        self.assertEqual(len(self.manager._sessions), 0)



class PersistedSessionTests(unittest.TestCase):
    """Sessions and the signing key survive a restart (a new AuthManager over the same directory)."""
    login = AuthenticationTests.login
    state = AuthenticationTests.state

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / 'auth'
        self.env = {'DESK_DASHBOARD_PASSWORD': OWNER, 'DESK_AUTH_ORIGIN': ORIGIN}
        self.now = 1000.0
        self.wall = 1_800_000_000.0
        self.manager = self.start()

    def start(self):
        """A new process: its monotonic clock restarts, the wall clock keeps going."""
        self.now = 50.0
        return auth.AuthManager(self.env, clock=lambda: self.now, state_dir=self.dir, wall=lambda: self.wall)

    def advance(self, seconds):
        self.now += seconds
        self.wall += seconds

    def stored(self):
        return json.loads((self.dir / 'sessions.json').read_text())['sessions']

    def test_session_and_csrf_survive_a_restart(self):
        value = cookie(self.login())
        csrf = self.state(value).body['csrf']
        self.advance(600)
        self.manager = self.start()
        again = self.state(value)
        self.assertTrue(again.body['authenticated'])
        self.assertEqual(again.body['csrf'], csrf)
        self.assertEqual(self.manager.authorize(headers(Cookie=value)), 'desk')

    def test_a_password_change_invalidates_it(self):
        value = cookie(self.login())
        self.env['DESK_DASHBOARD_PASSWORD'] = 'a-different-owner-password-1234567890'
        self.manager = self.start()
        self.assertFalse(self.state(value).body['authenticated'])
        self.assertEqual(self.manager._sessions, {})
        self.assertEqual(self.stored(), {})

    def test_logout_removes_the_entry_on_disk(self):
        value = cookie(self.login())
        csrf = self.state(value).body['csrf']
        h = body_headers(b'{}', Cookie=value, **{'X-CSRF-Token': csrf})
        self.assertEqual(self.manager.response('POST', '/auth/logout', h, b'{}').status, 200)
        self.assertEqual(self.stored(), {})
        self.manager = self.start()
        self.assertFalse(self.state(value).body['authenticated'])

    def test_rotation_replaces_the_entry_on_disk(self):
        first = cookie(self.login())
        second = cookie(self.login(cookie_value=first))
        self.assertEqual(set(self.stored()), {auth.token_id(second.split('=', 1)[1])})

    def test_expired_entries_are_dropped_on_load(self):
        value = cookie(self.login())
        self.advance(auth.OWNER_IDLE_SECONDS + 1)  # idle
        self.manager = self.start()
        self.assertEqual(self.manager._sessions, {})
        self.assertFalse(self.state(value).body['authenticated'])
        value = cookie(self.login())
        for _ in range(auth.OWNER_SESSION_SECONDS // 1700 + 2):  # active until past the absolute lifetime
            self.advance(1700)
            self.state(value)
        self.manager = self.start()
        self.assertEqual(self.manager._sessions, {})

    def test_activity_is_persisted_so_a_busy_session_is_not_idle_after_restart(self):
        value = cookie(self.login())
        for _ in range(8):
            self.advance(20 * 60)
            self.assertTrue(self.state(value).body['authenticated'])
        self.advance(5 * 60)
        self.manager = self.start()
        self.assertTrue(self.state(value).body['authenticated'])

    def test_unusable_files_mean_an_empty_store_and_a_warning(self):
        value = cookie(self.login())
        for junk in (b"{not json", b"[]", b"{\"v\":1,\"sessions\":[]}", b"{\"v\":2,\"sessions\":{}}", bytes([255, 254])):
            (self.dir / 'sessions.json').write_bytes(junk)
            with self.assertLogs('desk.auth', 'WARNING'):
                self.manager = self.start()
            self.assertEqual(self.manager._sessions, {})
            self.assertFalse(self.state(value).body['authenticated'])
        bad_rows = {'v': 1, 'sessions': {'zz': {'principal': 'desk'}, 'a' * 64: 5}}
        (self.dir / 'sessions.json').write_text(json.dumps(bad_rows))
        self.manager = self.start()
        self.assertEqual(self.manager._sessions, {})
        (self.dir / 'sessions.json').unlink()
        (self.dir / 'key').write_bytes(b'short')  # a corrupt key: a new key, so old fingerprints cannot verify
        with self.assertLogs('desk.auth', 'WARNING'):
            self.manager = self.start()
        self.assertFalse(self.state(value).body['authenticated'])
        self.login()  # the new key is written with the first session
        self.assertEqual(len((self.dir / 'key').read_bytes()), 32)

    def test_idle_boundary_per_principal_across_a_restart(self):
        self.env.update({'DESK_CODEX_PASSWORD_HASH': auth.password_hash(CODEX, b'0123456789abcdef')})
        self.manager = self.start()
        owner, viewer = cookie(self.login()), cookie(self.login('codex', CODEX))
        self.advance(auth.IDLE_SECONDS - 1)
        self.manager = self.start()
        self.assertTrue(self.state(viewer).body['authenticated'])
        self.assertTrue(self.state(owner).body['authenticated'])
        self.advance(auth.IDLE_SECONDS)  # the viewer has been idle for the limit, the owner for 30 minutes
        self.manager = self.start()
        self.assertEqual({s.principal for s in self.manager._sessions.values()}, {'desk'})
        self.assertFalse(self.state(viewer).body['authenticated'])
        self.assertTrue(self.state(owner).body['authenticated'])
        self.advance(auth.OWNER_IDLE_SECONDS - 1)
        self.manager = self.start()
        self.assertTrue(self.state(owner).body['authenticated'])
        self.advance(auth.OWNER_IDLE_SECONDS)
        self.manager = self.start()
        self.assertEqual(self.manager._sessions, {})

    def test_attach_loads_a_store_after_construction_and_writes_nothing_until_a_login(self):
        value = cookie(self.login())
        late = auth.AuthManager(self.env, clock=lambda: self.now, wall=lambda: self.wall)
        self.assertEqual(late._sessions, {})
        late.attach(self.dir)
        self.assertEqual(late.response('GET', '/auth/session', headers(Cookie=value)).body['authenticated'], True)
        fresh = Path(self.tmp.name) / 'other'
        late.attach(fresh)
        self.assertFalse(fresh.exists())

    def test_the_file_holds_no_raw_token(self):
        value = cookie(self.login())
        token = value.split('=', 1)[1]
        text = (self.dir / 'sessions.json').read_text()
        self.assertNotIn(token, text)
        self.assertIn(auth.token_id(token), text)
        self.assertNotIn(OWNER, text)

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_files_are_private(self):
        self.login()
        for name in ('sessions.json', 'key'):
            self.assertEqual((self.dir / name).stat().st_mode & 0o777, 0o600)

    def test_without_a_state_dir_nothing_is_written(self):
        manager = auth.AuthManager(self.env, clock=lambda: self.now)
        self.assertIsNone(manager._dir)

    def test_owner_session_lasts_thirty_days(self):
        self.assertEqual(auth.OWNER_SESSION_SECONDS, 30 * 24 * 3600)
        self.assertEqual(auth.PROFILES['desk'][2], auth.OWNER_SESSION_SECONDS)


if __name__ == '__main__':
    unittest.main()
