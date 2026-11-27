"""ops/live_smoke.sh: the live smoke check ops/release.sh runs once a release is live (step 7)."""
import json
import os
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'terminal'))
import dev_proxy  # noqa: E402


FAKE_TOKEN = 'fake-smoke-token-2665'
BOM, CRLF = bytes([0xEF, 0xBB, 0xBF]), bytes([13, 10])


def _without_token():
    return {k: v for k, v in os.environ.items() if k not in ('DESK_ANALYST_TOKEN', 'DESK_ANALYST_TOKEN_FILE')}


class LiveSmoke(unittest.TestCase):
    def test_without_the_read_token_it_says_it_could_not_run(self):
        with tempfile.TemporaryDirectory() as home:  # an empty HOME: no token file either
            env = {**_without_token(), 'HOME': home}
            r = subprocess.run(['bash', 'ops/live_smoke.sh', 'HEAD'], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('DESK_ANALYST_TOKEN is not set', r.stdout)

    def _run_with_token_file(self, home, extra_env):
        # #2665: ops/release.sh runs non-interactively, so ~/.bashrc never exported the token and every release
        # printed "could not run". The fake Python records the token it was given and stops the run there.
        seen = Path(home) / 'seen'
        fake = Path(home) / 'python'
        fake.write_text(f'#!/bin/sh\nprintf %s "$DESK_ANALYST_TOKEN" > {seen}\nexit 1\n')
        fake.chmod(0o755)
        env = {**_without_token(), 'HOME': home, 'DESK_PYTHON': str(fake), **extra_env}
        r = subprocess.run(['bash', '-x', 'ops/live_smoke.sh', 'HEAD'], cwd=ROOT, env=env,
                           capture_output=True, text=True)
        out = r.stdout + r.stderr
        self.assertNotIn('is not set', out)
        self.assertIn('is not a working Linux Python', out)  # got past the token check
        self.assertNotIn(FAKE_TOKEN, out)  # never printed, not even under bash -x
        self.assertEqual(seen.read_text(), FAKE_TOKEN)  # BOM, CR and LF stripped

    def test_it_reads_the_token_from_its_file_when_the_variable_is_unset(self):
        with tempfile.TemporaryDirectory() as home:
            token = Path(home) / '.config' / 'desk' / 'analyst_token'
            token.parent.mkdir(parents=True)
            token.write_bytes(BOM + FAKE_TOKEN.encode() + CRLF)
            self._run_with_token_file(home, {})

    def test_desk_analyst_token_file_points_at_another_file(self):
        with tempfile.TemporaryDirectory() as home:
            token = Path(home) / 'elsewhere'
            token.write_bytes(FAKE_TOKEN.encode() + b'\n')
            self._run_with_token_file(home, {'DESK_ANALYST_TOKEN_FILE': str(token)})

    def test_a_python_that_is_not_linux_is_refused_not_used(self):
        # #2233: a Windows python.exe reached through WSL interop never sees the token, so the proxy died silently.
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / 'python'
            fake.write_text('#!/bin/sh\nexit 1\n')  # what a Windows Python answers to the platform probe
            fake.chmod(0o755)
            env = {**os.environ, 'DESK_ANALYST_TOKEN': 'x', 'DESK_PYTHON': str(fake)}
            r = subprocess.run(['bash', 'ops/live_smoke.sh', 'HEAD'], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('is not a working Linux Python', r.stdout)

    def test_the_proxy_forwards_healthz_for_the_system_page(self):
        # The System page reads /healthz for the live commit; unforwarded it was a 404 on every live check.
        self.assertTrue(dev_proxy.forwarded('/healthz'))
        self.assertTrue(dev_proxy.forwarded('/api/system?x=1'))
        self.assertFalse(dev_proxy.forwarded('/desk-view.js'))

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_a_browser_that_cannot_start_is_could_not_run_not_page_problems(self):
        # #3285: headless Chromium died on a missing libnspr4, node exited 1 on the uncaught error and the release
        # comment read "pages have problems" with no page checked.
        script = (f"const m = await import({json.dumps((ROOT / 'qa' / 'live' / 'smoke.mjs').as_uri())});"
                  "process.exit(await m.main(['http://127.0.0.1:9'], async () => { throw new Error("
                  "'browserType.launch: libnspr4.so: cannot open shared object file\\nCall log: ...'); }));")
        run = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assertEqual(run.stdout.strip(), 'live smoke could not run: browserType.launch: libnspr4.so: cannot open shared object file')
        sh = (ROOT / 'ops' / 'live_smoke.sh').read_text()
        self.assertIn('[ "$rc" -le 1 ] || rc=2', sh)  # anything but pass or page problems leaves the script as 2
        release = (ROOT / 'ops' / 'release.sh').read_text()
        self.assertIn('1) smoke_text="**pages have problems', release)  # only exit 1 says so
        self.assertIn('*) smoke_text="could not run', release)

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_the_smoke_scripts_own_tests_pass(self):
        # qa/live/smoke-test.mjs (blank charts, CSP findings, the per-page timeout, #3323) runs in no other suite.
        run = subprocess.run(['node', '--test', 'qa/live/smoke-test.mjs'], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])

    def test_it_checks_the_public_pages_signed_out_on_production(self):
        sh = (ROOT / 'ops' / 'live_smoke.sh').read_text()
        self.assertIn('--public "${SMOKE_PUBLIC_URL:-https://example.com}"', sh)

    def test_release_runs_it_after_the_deploy_is_live_and_comments_it(self):
        text = (ROOT / 'ops' / 'release.sh').read_text()
        live, smoke = text.index('echo "live $short"'), text.index('ops/live_smoke.sh "$sha"')
        self.assertLess(live, smoke)  # never before /healthz serves the merge
        self.assertIn('Live smoke check', text[smoke:])
        self.assertIn('rc=7', text[smoke:])


if __name__ == '__main__':
    unittest.main()
