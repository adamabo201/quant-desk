"""Dev-only read-only proxy for reviewing the real UI with live data (usage, with DESK_ANALYST_TOKEN exported from
Secret Manager: `python3 terminal/dev_proxy.py <static dir> [port]`): serves terminal/static locally and forwards GET /api/* and /healthz to production with the
analyst read token (from the environment, never printed). No POST is forwarded.

Routes that only a dashboard session or owner Basic may read (#531: ``OWNER_ONLY``) are not forwarded: the analyst token
is refused there with 401, and a 401 ends the page's session (session-access.js). The proxy answers them itself with a
labelled 404, which the page shows as "unavailable" (notifications.js), so a local preview keeps its shell (#551).
Those panels are therefore not reviewed through the proxy; the hosted staging session run covers them.

``/auth/session`` is answered locally as a read-only viewer (``VIEWER_SESSION``), because the proxy holds only a read
token: the pages then show what a viewer sees (no owner-only menu line), instead of logging a 404 for the route."""
import os, sys, json, urllib.request, urllib.error, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
PROD = 'https://example.com'
OWNER_ONLY = ('/api/notifications',)
UNAVAILABLE = {'error': 'unavailable_in_dev_proxy',
               'detail': 'This route needs a dashboard session or owner Basic (#531); the dev proxy holds only the analyst '
                         'token, so it is not forwarded (#551). Review it on the hosted staging session run.'}


VIEWER_SESSION = {'authenticated': True, 'legacy_basic_active': False, 'principal': 'dev-proxy', 'role': 'viewer',
                  'scope': 'dashboard:read', 'csrf': '', 'expires_in_s': 0}


def forwarded(path: str) -> bool:
    """Whether ``path`` goes to production: the API, and /healthz, which the System page reads for the live commit (#2224)."""
    return path.startswith('/api/') or path.split('?', 1)[0] == '/healthz'


def owner_only(path: str) -> bool:
    """Whether ``path`` (with any query) is a route the proxy answers itself instead of forwarding."""
    return path.split('?', 1)[0].rstrip('/') in OWNER_ONLY


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if owner_only(self.path):
            body, code, ct = json.dumps(UNAVAILABLE).encode(), 404, 'application/json'
        elif self.path.split('?', 1)[0] == '/auth/session':
            body, code, ct = json.dumps(VIEWER_SESSION).encode(), 200, 'application/json'
        elif forwarded(self.path):
            req = urllib.request.Request(PROD + self.path, headers={'Authorization': 'Bearer ' + os.environ['DESK_ANALYST_TOKEN'], 'User-Agent': 'desk-dev-proxy'})
            try:
                with urllib.request.urlopen(req, timeout=60) as r: body, code, ct = r.read(), r.status, r.headers.get('Content-Type', 'application/json')
            except urllib.error.HTTPError as e: body, code, ct = e.read(), e.code, 'application/json'
        elif self.path.split('?')[0] == '/v2.html':  # as the service: the old preview URL redirects to /
            self.send_response(302); self.send_header('Location', '/'); self.end_headers(); return
        else:
            rel = self.path.split('?')[0].lstrip('/') or 'index.html'; rel = {'vendor/lightweight-charts.js': 'vendor/lightweight-charts.standalone.production.js'}.get(rel, rel)
            f = (STATIC / rel).resolve()
            if not str(f).startswith(str(STATIC.resolve())) or not f.is_file():
                self.send_response(404); self.end_headers(); return
            body, code = f.read_bytes(), 200
            ct = {'.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.html': 'text/html; charset=utf-8'}.get(f.suffix, mimetypes.guess_type(f.name)[0] or 'application/octet-stream')
        self.send_response(code); self.send_header('Content-Type', ct); self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(body)


if __name__ == '__main__':
    STATIC = Path(sys.argv[1])
    os.environ['DESK_ANALYST_TOKEN']  # fail at start, as before, when the token is missing
    ThreadingHTTPServer(('127.0.0.1', int(sys.argv[2]) if len(sys.argv) > 2 else 8799), H).serve_forever()
