"""The test-suite network guard (tests/netguard.py): no test reaches a host outside loopback."""
import socket
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests import netguard


def _ipv6_sockets() -> bool:
    """True when this host can open an AF_INET6 socket: ``socket.has_ipv6`` only says Python was built with it, and a
    container without IPv6 still raises EAFNOSUPPORT on ``socket.socket(AF_INET6)``."""
    if not socket.has_ipv6:
        return False
    try:
        socket.socket(socket.AF_INET6).close()
    except OSError:
        return False
    return True


IPV6 = _ipv6_sockets()


class NetGuard(unittest.TestCase):
    def test_outside_hosts_are_refused_and_recorded(self):
        for call in (lambda: socket.create_connection(('api.binance.com', 443), timeout=1),
                     lambda: socket.getaddrinfo('api.elections.kalshi.com', 443),
                     lambda: socket.socket().connect(('93.184.216.34', 80)),
                     # no proxy: an HTTPS_PROXY on loopback (a sandboxed container's) would be allowed, and hide the host
                     lambda: urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                         'https://api.exchange.coinbase.com/products', timeout=1)):
            with self.assertRaises(OSError):
                call()
        self.assertEqual(len(netguard.attempts()), 4)
        netguard.reset()  # expected attempts: do not fail this test at cleanup

    def test_connect_ex_ipv6_and_bytes_hosts_are_refused_too(self):
        """QA: the paths the first test does not take (connect_ex, IPv6 literals, bytes hostnames)."""
        with socket.socket() as s, self.assertRaises(OSError):
            s.connect_ex(('1.1.1.1', 443))
        if IPV6:
            with socket.socket(socket.AF_INET6) as s, self.assertRaises(OSError):
                s.connect(('2606:4700:4700::1111', 443, 0, 0))
        with self.assertRaises(OSError):
            socket.getaddrinfo(b'api.elections.kalshi.com', 443)
        self.assertEqual(len(netguard.attempts()), 3 if IPV6 else 2)
        netguard.reset()

    def test_a_network_attempt_in_setup_still_fails_the_test(self):
        class LeakySetUp(unittest.TestCase):
            def setUp(self):
                try:
                    socket.create_connection(('1.1.1.1', 443), timeout=1)
                except OSError:
                    pass

            def test_nothing(self):
                pass
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(LeakySetUp).run(result)
        self.assertEqual([t.id().rsplit('.', 1)[1] for t, _ in result.failures], ['test_nothing'])
        self.assertIn('1.1.1.1', result.failures[0][1])

    def test_loopback_still_works(self):
        class Ok(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.end_headers(); self.wfile.write(b'ok')

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Ok)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            for host in ('127.0.0.1', 'localhost'):
                with urllib.request.urlopen(f'http://{host}:{server.server_port}/', timeout=5) as r:
                    self.assertEqual(r.read(), b'ok')
        finally:
            server.shutdown(); server.server_close(); thread.join()
        self.assertEqual(netguard.attempts(), [])
        self.assertTrue(all(netguard.loopback(h) for h in ('127.0.0.1', '::1', '[::1]', 'localhost', '0.0.0.0', None)))
        self.assertFalse(any(netguard.loopback(h) for h in ('api.binance.com', '8.8.8.8', '128.0.0.1', 'localhost.evil.com')))

    def test_a_test_that_tries_the_network_fails_even_when_the_error_is_swallowed_in_a_thread(self):
        class Leaky(unittest.TestCase):
            def test_swallowed(self):
                def fetch():
                    try:
                        socket.create_connection(('api.bybit.com', 443), timeout=1)
                    except OSError:
                        pass  # production code falls back quietly, as kalshi_names.name does
                t = threading.Thread(target=fetch)
                t.start(); t.join()

            def test_offline(self):
                pass
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Leaky).run(result)
        self.assertEqual(result.testsRun, 2)
        self.assertEqual([t.id().rsplit('.', 1)[1] for t, _ in result.failures], ['test_swallowed'])
        self.assertIn("api.bybit.com", result.failures[0][1])
        self.assertEqual(result.errors, [])


if __name__ == '__main__':
    unittest.main()


class ShellCredentials(unittest.TestCase):
    """#3109: with the owner's paper keys exported in the shell, the Bybit ledger and the warm-restart tests built a real
    Alpaca client and reached the network. The run strips them (tests/__init__.py CREDENTIAL_ENV)."""

    def test_the_two_tests_stay_hermetic_with_dummy_keys_in_the_shell(self):
        import os
        import subprocess
        import sys
        from pathlib import Path
        keys = ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET', 'DESK_ANALYST_TOKEN')
        env = {**os.environ, **{name: 'dummy-not-a-key' for name in keys}, 'PYTHONDONTWRITEBYTECODE': '1'}
        out = subprocess.run([sys.executable, '-m', 'unittest', '-q',
                              'tests.accounting.test_ledger_bybit.BybitLedger.test_the_account_is_named_and_the_default_view_is_unchanged',
                              'tests.test_scheduler_warm_restart.TraderReadsNoRestoredValue'],
                             cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertFalse(set(keys) & set(os.environ))  # this run's own environment is stripped too
