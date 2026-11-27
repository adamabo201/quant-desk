"""terminal/dev_proxy.py (#551): owner-only routes are answered locally with a labelled 404, never forwarded."""
import importlib.util, io, json, unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('dev_proxy', Path(__file__).resolve().parents[1] / 'terminal' / 'dev_proxy.py')
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)   # importing starts no server (the __main__ guard)


class Handler(proxy.H):
    def __init__(self, path):   # no socket: drive do_GET directly
        self.path, self.wfile, self.sent = path, io.BytesIO(), []
    def send_response(self, code, message=None): self.sent.append(code)
    def send_header(self, *a): pass
    def end_headers(self): pass


class OwnerOnlyRoutes(unittest.TestCase):
    def test_owner_only_paths_with_queries_and_trailing_slash(self):
        for p in ('/api/notifications', '/api/notifications?limit=50&cursor=x', '/api/notifications/'):
            self.assertTrue(proxy.owner_only(p), p)
        for p in ('/api/desk', '/api/notificationsx', '/api/system?view=sources', '/notifications', '/'):
            self.assertFalse(proxy.owner_only(p), p)

    def test_answered_locally_with_a_labelled_404_and_nothing_forwarded(self):
        with mock.patch.object(proxy.urllib.request, 'urlopen', side_effect=AssertionError('forwarded')):
            for p in ('/api/notifications?limit=50', '/api/notifications'):
                h = Handler(p)
                with mock.patch.dict(proxy.os.environ, {}, clear=True):   # never needs the token for these
                    h.do_GET()
                self.assertEqual(h.sent, [404], p)
                body = json.loads(h.wfile.getvalue())
                self.assertEqual(body['error'], 'unavailable_in_dev_proxy')
                self.assertIn('#551', body['detail'])

    def test_other_api_routes_still_forward_with_the_analyst_token(self):
        seen = {}
        class R(io.BytesIO):
            status = 200
            headers = {'Content-Type': 'application/json'}
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake(req, timeout):
            seen['url'], seen['auth'] = req.full_url, req.get_header('Authorization')
            return R(b'{}')
        h = Handler('/api/desk')
        with mock.patch.object(proxy.urllib.request, 'urlopen', fake), \
                mock.patch.dict(proxy.os.environ, {'DESK_ANALYST_TOKEN': 'test-token'}):
            h.do_GET()
        self.assertEqual(h.sent, [200])
        self.assertEqual(seen['url'], proxy.PROD + '/api/desk')
        self.assertEqual(seen['auth'], 'Bearer test-token')


if __name__ == '__main__':
    unittest.main()


class SessionRoute(unittest.TestCase):
    def test_auth_session_is_a_local_read_only_viewer_never_forwarded(self):
        with mock.patch.object(proxy.urllib.request, 'urlopen', side_effect=AssertionError('forwarded')):
            h = Handler('/auth/session')
            with mock.patch.dict(proxy.os.environ, {}, clear=True):   # needs no token
                h.do_GET()
        self.assertEqual(h.sent, [200])
        state = json.loads(h.wfile.getvalue())
        self.assertEqual((state['authenticated'], state['role']), (True, 'viewer'))   # never 'owner': no owner-only controls
        self.assertEqual(state['csrf'], '')
