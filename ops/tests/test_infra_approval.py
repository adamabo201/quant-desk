"""ops/gcp/infra.sh's remote-approval path, run for real against stubs (#3250): fake ``curl`` (GitHub, Google sign-in,
the state bucket, Secret Manager), ``sha256sum`` and ``unzip`` (which leaves a fake ``terraform``) on PATH. What it
proves: a held plan applies only on the owner's hash and code, each code works once, and nothing typed is printed."""
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ops' / 'gcp'))
import tf_guard  # noqa: E402

SEED = base64.b32encode(b'12345678901234567890').decode()   # RFC 6238's test key, built here: no secret-shaped literal
CREATED = 1795392059            # 2026-11-23T00:00:59Z, the approving run's start
HELD = {'resource_changes': [{'address': 'google_project_iam_member.deployer', 'change': {'actions': ['update'], 'before': {'role': 'a'}, 'after': {'role': 'b'}}}]}

CURL = r'''#!/usr/bin/env python3
import json, os, sys
stub, args = os.environ['STUB'], sys.argv[1:]
url = [a for a in args if a.startswith('http')][-1]
opt = lambda flag: args[args.index(flag) + 1] if flag in args else None
with open(f'{stub}/calls', 'a') as f:
    f.write(url + '\n')
def out(text, code='200'):
    if opt('-o'):
        open(opt('-o'), 'w').write(text)
    else:
        sys.stdout.write(text)
    if opt('-w'):
        sys.stdout.write(code)
    sys.exit(0)
def fail():
    sys.exit(22)
if 'oidc.test' in url: out('{"value": "oidc"}')
if 'sts.googleapis.com' in url: out('{"access_token": "federated"}')
if 'iamcredentials' in url: out('{"accessToken": "google-token"}')
if 'releases.hashicorp.com' in url: out('zip')
if 'workflows/deploy.yml/runs' in url: out('{"workflow_runs": []}')
if 'workflows/infra.yml/runs' in url:
    out(open(f'{stub}/runs.json').read()) if os.path.exists(f'{stub}/runs.json') else fail()
if 'upload/storage' in url:
    name = url.split('name=remote-approvals/')[1].split('&')[0]
    path = f'{stub}/bucket/{name}'
    if os.path.exists(path): out('', '412')
    os.makedirs(f'{stub}/bucket', exist_ok=True)
    open(path, 'w').write(opt('--data'))
    out('', '200')
if 'remote-approvals%2F' in url:
    out(open(f"{stub}/bucket/{url.split('remote-approvals%2F')[1].split('?')[0]}").read())
if 'secretmanager' in url:
    out(json.dumps({'payload': {'data': open(f'{stub}/seed').read()}})) if os.path.exists(f'{stub}/seed') else fail()
sys.exit(7)
'''
UNZIP = r'''#!/bin/sh
dest=$4
cat > "$dest/terraform" <<'TF'
#!/bin/sh
case "$2" in
  show) cat "$STUB/plan.json";;
  apply) echo applied >> "$STUB/applied";;
esac
TF
chmod +x "$dest/terraform"
'''


@unittest.skipUnless(shutil.which('jq') and shutil.which('bash'), 'needs jq and bash')
class RemoteApprovalRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / 'bin').mkdir()
        for name, text in (('curl', CURL), ('unzip', UNZIP), ('sha256sum', '#!/bin/sh\ncat >/dev/null\n')):
            path = self.tmp / 'bin' / name
            path.write_text(text)
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        (self.tmp / 'plan.json').write_text(json.dumps(HELD))
        (self.tmp / 'seed').write_text(base64.b64encode(SEED.encode()).decode())
        self.runs([{'id': 100, 'run_number': 7, 'event': 'workflow_dispatch', 'created_at': '2026-11-23T00:00:59Z'},
                   {'id': 99, 'run_number': 6, 'event': 'push', 'created_at': '2026-11-22T22:45:58Z'}])
        self.digest = tf_guard.plan_hash(HELD, 'global')
        self.code = tf_guard.totp(SEED, CREATED)

    def runs(self, rows):
        (self.tmp / 'runs.json').write_text(json.dumps({'workflow_runs': rows}))

    def infra(self, inputs=None, root='terraform/global', **env):
        (self.tmp / 'event.json').write_text(json.dumps({'inputs': inputs} if inputs is not None else {}))
        (self.tmp / 'output').write_text('')
        base = {'PATH': f"{self.tmp / 'bin'}:{os.environ['PATH']}", 'HOME': os.environ.get('HOME', ''), 'STUB': str(self.tmp),
                'PROJECT': 'proj', 'WIF_PROVIDER': 'pool', 'INFRA_SA': 'sa', 'TF_VERSION': '1', 'TF_SHA256': 'x',
                'ACTIONS_ID_TOKEN_REQUEST_URL': 'http://oidc.test/token?v=1', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 't',
                'GH_TOKEN': 'gh', 'GITHUB_REPOSITORY': 'o/r', 'GITHUB_API_URL': 'http://api.github.com',
                'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_EVENT_PATH': str(self.tmp / 'event.json'),
                'GITHUB_REF': 'refs/heads/main', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_RUN_ID': '100', 'GITHUB_RUN_NUMBER': '7',
                'GITHUB_ACTOR': 'owner', 'GITHUB_TRIGGERING_ACTOR': 'owner', 'APPROVER': 'owner',
                'GITHUB_OUTPUT': str(self.tmp / 'output')}
        r = subprocess.run(['bash', 'ops/gcp/infra.sh', 'auto', root], cwd=ROOT, capture_output=True, text=True,
                           env=base | env, timeout=120)
        r.applied = (self.tmp / 'applied').exists()
        r.output = (self.tmp / 'output').read_text().strip()
        return r

    def typed(self, **over):
        return {'approve_plan_sha256': self.digest, 'approve_code': self.code} | over

    def test_the_owners_hash_and_code_apply_the_held_plan_once(self):
        r = self.infra(self.typed())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.applied)
        self.assertEqual(r.output, 'needs_approval=false')
        self.assertIn(f'Plan sha256 (global): `{self.digest}`', r.stdout)   # the log, not only the summary
        said = (r.stdout + r.stderr).splitlines()
        self.assertEqual([line for line in said if self.code in line], [f'::add-mask::{self.code}'])  # masked, never else
        self.assertNotIn(SEED, (r.stdout + r.stderr).replace(f'::add-mask::{SEED}', ''))
        step = CREATED // 30
        self.assertEqual(sorted(p.name for p in (self.tmp / 'bucket').iterdir()), [str(step - 1), str(step), str(step + 1)])
        calls = (self.tmp / 'calls').read_text().splitlines()
        marked = next(i for i, c in enumerate(calls) if 'remote-approvals' in c)
        self.assertLess(marked, next(i for i, c in enumerate(calls) if 'releases.hashicorp.com' in c))  # before any plan
        # The code copied into a second run 21 s later, with the first run gone from the list and nothing else to
        # give it away (the run numbered before it is listed, no dispatch near it): only the marker refuses it.
        (self.tmp / 'applied').unlink()
        self.runs([{'id': 101, 'run_number': 8, 'event': 'workflow_dispatch', 'created_at': '2026-11-23T00:01:20Z'},
                   {'id': 98, 'run_number': 7, 'event': 'push', 'created_at': '2026-11-22T22:45:58Z'}])
        again = self.infra(self.typed(), GITHUB_RUN_ID='101', GITHUB_RUN_NUMBER='8')
        self.assertEqual((again.returncode, again.applied), (1, False))
        self.assertIn("already used", again.stdout)

    def test_another_job_of_the_same_run_finds_its_own_marker_and_carries_on(self):
        self.assertEqual(self.infra(self.typed()).returncode, 0)
        (self.tmp / 'applied').unlink()
        self.assertTrue(self.infra(self.typed()).applied)   # the run's own id is on the marker (prod after global)

    def test_a_hash_of_another_plan_leaves_this_one_held(self):
        r = self.infra(self.typed(approve_plan_sha256=tf_guard.plan_hash(HELD, 'prod')))
        self.assertEqual((r.returncode, r.applied, r.output), (0, False, 'needs_approval=true'))

    def test_nothing_typed_is_the_hold_of_every_day(self):
        for event, inputs in (('push', None), ('workflow_dispatch', {'approve_plan_sha256': '', 'approve_code': ''})):
            r = self.infra(inputs, GITHUB_EVENT_NAME=event)
            self.assertEqual((r.returncode, r.applied, r.output), (0, False, 'needs_approval=true'), event)
            self.assertFalse((self.tmp / 'bucket').exists())

    def test_everything_else_is_refused_and_applies_nothing(self):
        cases = {
            'a wrong code': dict(inputs=self.typed(approve_code='000000')),
            'a code that carries a workflow command': dict(inputs=self.typed(approve_code='12345\n::error::x')),
            'a short hash': dict(inputs=self.typed(approve_plan_sha256=self.digest[:20])),
            'a re-run': dict(inputs=self.typed(), GITHUB_RUN_ATTEMPT='2'),
            'a branch': dict(inputs=self.typed(), GITHUB_REF='refs/heads/develop'),
            'another actor': dict(inputs=self.typed(), GITHUB_ACTOR='someone'),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.tmp / 'bucket', ignore_errors=True)
                r = self.infra(kw.pop('inputs'), **kw)
                self.assertEqual((r.returncode, r.applied), (1, False), r.stdout + r.stderr)
                self.assertNotIn('::add-mask::12345', r.stdout)
                self.assertNotIn('::error::x', r.stdout)

    def test_a_deleted_earlier_run_a_fresh_dispatch_or_no_seed_refuses(self):
        me = {'id': 100, 'run_number': 7, 'event': 'workflow_dispatch', 'created_at': '2026-11-23T00:00:59Z'}
        states = {
            'the run before it was deleted': lambda: self.runs([me, {'id': 95, 'run_number': 4, 'event': 'push', 'created_at': '2026-11-22T10:00:00Z'}]),
            'a dispatch two minutes earlier': lambda: self.runs([me, {'id': 99, 'run_number': 6, 'event': 'workflow_dispatch', 'created_at': '2026-11-22T23:58:59Z'}]),
            'the run list cannot be read': lambda: (self.tmp / 'runs.json').unlink(),
            'no seed in Secret Manager': lambda: (self.tmp / 'seed').unlink(),
        }
        for name, arrange in states.items():
            with self.subTest(name):
                self.setUp()
                arrange()
                r = self.infra(self.typed())
                self.assertEqual((r.returncode, r.applied), (1, False), r.stdout + r.stderr)

    def test_a_retired_root_never_applies_remotely(self):
        # terraform/envs/staging went on 2026-11-24 (tag infra/staging-last): infra.sh refuses it as unknown.
        destroy = {'resource_changes': [{'address': 'google_storage_bucket.logs', 'change': {'actions': ['delete']}}]}
        (self.tmp / 'plan.json').write_text(json.dumps(destroy))
        r = self.infra({'approve_plan_sha256': tf_guard.plan_hash(destroy, 'staging'), 'approve_code': self.code},
                       root='terraform/envs/staging')
        self.assertEqual((r.returncode, r.applied), (1, False), r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
