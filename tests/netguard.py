"""No network in tests. The Docker build runs the suites before every deploy, and venues region-block or time out
there, so a test that reaches the internet is flaky at best and leaks requests at worst.

``install()`` refuses every connect or DNS lookup to a host that is not loopback (it raises OSError, as an
offline machine would, so the code under test takes its offline path), records the attempt with the stack that
made it, and fails the test that was running. The failure fires even when the code under test swallows the
OSError, and even when the attempt came from a server thread the test started. Test servers bind to 127.0.0.1,
so they keep working. ``tests/__init__.py`` installs it for the whole ``tests`` package, and
``tests/terminal/test_service.py`` installs it for the service tests.
"""
from __future__ import annotations

import socket
import threading
import traceback
import unittest

_LOOPBACK_NAMES = {'localhost', 'localhost.localdomain', 'ip6-localhost', 'ip6-loopback'}
_lock = threading.Lock()
_attempts: list[str] = []
_installed = False


def loopback(host) -> bool:
    """True for loopback (127/8, ::1, localhost), for wildcard binds and for unix sockets. Only these are allowed."""
    if host is None or not isinstance(host, (str, bytes)):
        return True
    host = host.decode() if isinstance(host, bytes) else host
    host = host.strip('[]').lower()
    return (host in ('', '0.0.0.0', '::', '::1') or host in _LOOPBACK_NAMES or host.startswith('127.')
            or host.startswith('::ffff:127.') or host.startswith('/'))


def _refuse(what: str, host) -> None:
    stack = ''.join(traceback.format_stack(limit=12)[:-2])
    with _lock:
        _attempts.append(f'{what} {host!r} from {threading.current_thread().name}\n{stack}')
    raise OSError(f'tests.netguard: network access to {host!r} is disabled in tests')


def _address_host(address):
    return address[0] if isinstance(address, tuple) and address else None


def install() -> None:
    """Patch the socket module (idempotent) and make every unittest test fail if it tried the network."""
    global _installed
    if _installed:
        return
    _installed = True
    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def guarded_connect(self, address):
        if not loopback(_address_host(address)):
            _refuse('connect', address)
        return connect(self, address)

    def guarded_connect_ex(self, address):
        if not loopback(_address_host(address)):
            _refuse('connect', address)
        return connect_ex(self, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if not loopback(host):
            _refuse('DNS lookup of', host)
        return getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    socket.getaddrinfo = guarded_getaddrinfo  # socket.create_connection and urllib resolve through this

    # Every TestCase checks at cleanup (after tearDown, so server threads have been joined). _callSetUp is the
    # hook unittest has used since 3.8; without it the guard still refuses, it just cannot fail the test.
    call_set_up = getattr(unittest.TestCase, '_callSetUp', None)
    if call_set_up is not None:
        def _callSetUp(self):
            reset()
            self.addCleanup(_check, self)
            call_set_up(self)
        unittest.TestCase._callSetUp = _callSetUp


def reset() -> None:
    with _lock:
        _attempts.clear()


def attempts() -> list[str]:
    with _lock:
        return list(_attempts)


def _check(test: unittest.TestCase) -> None:
    seen = attempts()
    reset()
    if seen:
        test.fail(f'{len(seen)} network attempt(s) outside loopback; stub the source (tests/netguard.py).\n'
                  f'First one: {seen[0]}')
