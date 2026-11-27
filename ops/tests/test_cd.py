"""ops/gcp/cd.sh, the production deploy, against fake Google APIs: ``curl`` and ``sleep`` are stubbed on PATH (a fake
``curl`` answers from a JSON world file and records every call), ``git`` and ``jq`` are real, on a throwaway repository
whose ``origin/main`` holds the commits. Nothing touches GitHub, GCP or the network.
Covers: the VM gets the image by digest, a commit already in the registry is not rebuilt (a rollback is a metadata
flip), and a deploy that never goes live puts the previous image back unless the release added a migration.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.tests import gitquiet
from ops.tests.bash_env import bash_env

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'ops' / 'gcp' / 'cd.sh'
PROJECT, REGION, ZONE, VM, HOST = 'proj', 'us-central1', 'europe-west4-a', 'desk-prod', 'desk.example'
REPOSITORY = f'{REGION}-docker.pkg.dev/{PROJECT}/desk/desk'
OLD_DIGEST, NEW_DIGEST = 'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64

FAKE_CURL = r'''
import json, sys
args, world_path = sys.argv[1:], sys.argv[0].rsplit('/', 1)[0] + '/world.json'
with open(world_path) as f:
    w = json.load(f)
opts, url, i = {}, None, 0
while i < len(args):
    a = args[i]
    if a in ('-X', '-H', '-d', '--data-binary', '--max-time', '-A', '-w', '-o'):
        opts.setdefault(a, []).append(args[i + 1]); i += 2; continue
    if a.startswith('http'):
        url = a
    i += 1
method = (opts.get('-X') or ['POST' if '-d' in opts or '--data-binary' in opts else 'GET'])[0]
body = json.loads(opts['-d'][0]) if '-d' in opts and opts['-d'][0].startswith('{') else None
w['calls'].append([method, url.split('?')[0]])
vm = f"https://compute.googleapis.com/compute/v1/projects/{w['project']}/zones/{w['zone']}/instances/{w['vm']}"
code, out = 200, {}
if url.startswith('https://oidc.test/'):
    out = {'value': 'oidc-token'}
elif url.startswith('https://sts.googleapis.com/'):
    out = {'access_token': 'federated-token'}
elif url.startswith('https://iamcredentials.googleapis.com/'):
    out = {'accessToken': 'deployer-token'}
elif '/packages/desk/tags/' in url:
    tag = url.rsplit('/', 1)[1]
    if tag in w['tags']:
        out = {'name': url, 'version': f"projects/p/locations/l/repositories/desk/packages/desk/versions/{w['tags'][tag]}"}
    else:
        code, out = 404, {'error': {'code': 404}}
elif url.startswith('https://storage.googleapis.com/upload/'):
    out = {}
elif url.endswith('/builds') and method == 'POST':
    w['built'] = body['images'][0]
    out = {'metadata': {'build': {'id': 'b1'}}}
elif '/builds/' in url:
    w['tags'][w['built'].rsplit(':', 1)[1]] = w['build_digest']
    out = {'status': 'SUCCESS'}
elif url == vm and method == 'GET':
    out = {'metadata': {'fingerprint': 'fp', 'items': [{'key': 'desk-env', 'value': 'A=1'}, {'key': 'desk-image', 'value': w['image']}]}}
elif url == vm + '/setMetadata':
    w['image'] = next(i['value'] for i in body['items'] if i['key'] == 'desk-image')
    w['set'].append(w['image'])
    out = {'name': 'op1'}
elif '/operations/' in url:
    if w.get('op_errors'):
        w['op_errors'] -= 1
        code = 503
    out = {'status': 'DONE'}
elif url == f"https://{w['host']}/healthz":
    source = w['sources'].get(w['image'])
    if source is None:
        code = 502
    out = {'source': source}
else:
    code = 500
with open(world_path, 'w') as f:
    json.dump(w, f)
text = json.dumps(out)
if '-w' in opts:
    text += opts['-w'][0].replace('\\n', '\n').replace('%{http_code}', str(code))
if code >= 400 and any(o.startswith('-f') for o in args if o.startswith('-') and not o.startswith('--')):
    sys.exit(22)
sys.stdout.write(text)
'''


@unittest.skipUnless(shutil.which('jq') and shutil.which('git') and shutil.which('bash'), 'needs bash, git and jq')
class Deploy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        work = Path(self.tmp.name)
        self.repo, self.stubs = work / 'repo', work / 'stubs'
        self.stubs.mkdir()
        (self.stubs / 'fake_curl.py').write_text(FAKE_CURL, encoding='utf-8', newline='\n')
        (self.stubs / 'curl').write_text(f'#!/usr/bin/env bash\nexec python3 "{self.stubs.as_posix()}/fake_curl.py" "$@"\n',
                                         encoding='utf-8', newline='\n')
        (self.stubs / 'sleep').write_text('#!/usr/bin/env bash\n:\n', encoding='utf-8', newline='\n')
        for f in ('curl', 'sleep'):
            (self.stubs / f).chmod(0o755)
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        gitquiet.quiet(self.git)
        (self.repo / 'README').write_text('old\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'old release')
        self.old = self.git('rev-parse', 'HEAD')

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't',
               'GIT_COMMITTER_EMAIL': 't@x', 'GIT_CONFIG_GLOBAL': os.devnull}
        return subprocess.run(['git', *args], cwd=self.repo, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def release(self, files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git('add', '-A')
        self.git('commit', '-qm', 'new release')
        new = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', new)
        return new

    def deploy(self, sha, tags=None, live=True, op_errors=0, by_digest='1'):
        """One cd.sh run. ``by_digest``: DEPLOY_BY_DIGEST, None for unset (deploy.yml's default)."""
        old_ref = f'{REPOSITORY}@{OLD_DIGEST}'
        new_ref = f'{REPOSITORY}@{NEW_DIGEST}'
        world = {'project': PROJECT, 'zone': ZONE, 'vm': VM, 'host': HOST, 'calls': [], 'set': [],
                 'image': old_ref, 'tags': tags or {}, 'build_digest': NEW_DIGEST, 'op_errors': op_errors,
                 'sources': {old_ref: self.old[:7], new_ref: sha[:7] if live else None,
                             f'{REPOSITORY}:{sha[:12]}': sha[:7] if live else None}}
        (self.stubs / 'world.json').write_text(json.dumps(world))
        env = bash_env({**os.environ, 'PATH': f"{self.stubs.as_posix()}{os.pathsep}{os.environ['PATH']}"})
        env.update(PROJECT=PROJECT, WIF_PROVIDER='projects/1/locations/global/workloadIdentityPools/github/providers/github',
                   DEPLOYER='desk-deployer@proj.iam.gserviceaccount.com', REGION=REGION, ZONE=ZONE, VM=VM, HOST=HOST,
                   ACTIONS_ID_TOKEN_REQUEST_URL='https://oidc.test/token?x=1', ACTIONS_ID_TOKEN_REQUEST_TOKEN='req',
                   DEPLOY_SHA=sha, DEPLOY_LIVE_POLLS='3', DEPLOY_REVERT_POLLS='2', GITHUB_STEP_SUMMARY='')
        env.pop('GITHUB_SHA', None)
        env.pop('DEPLOY_BY_DIGEST', None)
        if by_digest is not None:
            env['DEPLOY_BY_DIGEST'] = by_digest
        p = subprocess.run(['bash', str(SCRIPT)], cwd=self.repo, env=env, capture_output=True, text=True, timeout=120)
        self.world = json.loads((self.stubs / 'world.json').read_text())
        self.builds = [c for c in self.world['calls'] if c[0] == 'POST' and c[1].endswith('/builds')]
        return p

    def test_a_new_commit_is_built_and_set_by_digest(self):
        new = self.release({'lab/x.py': 'x = 1\n'})
        p = self.deploy(new)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.builds), 1)
        self.assertEqual(self.world['built'], f'{REPOSITORY}:{new[:12]}', 'Cloud Build still tags the commit')
        self.assertEqual(self.world['set'], [f'{REPOSITORY}@{NEW_DIGEST}'], 'desk-image holds the digest, never the tag')
        self.assertIn(f'live: https://{HOST} runs {new[:7]}', p.stdout)
        self.assertNotIn('deployer-token', (p.stdout + p.stderr).replace('::add-mask::deployer-token', ''), 'only masked')

    def test_by_default_desk_image_keeps_the_tag(self):
        # Risk BLOCK on #2538: a VM start script before #2536 reads the part after the last ':' as the commit, so a
        # digest there would make every deploy read as not live and be auto-reverted. Only DEPLOY_BY_DIGEST=1 sets it.
        new = self.release({'lab/x.py': 'x = 1\n'})
        for switch in (None, '', '0', 'true'):
            p = self.deploy(new, tags={new[:12]: NEW_DIGEST}, by_digest=switch)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.world['set'], [f'{REPOSITORY}:{new[:12]}'], f'DEPLOY_BY_DIGEST={switch!r}')
            self.assertEqual(self.builds, [], 'the build is still skipped for a tag the registry holds')
        p = self.deploy(new, by_digest=None, live=False)
        self.assertEqual(self.world['set'], [f'{REPOSITORY}:{new[:12]}', f'{REPOSITORY}@{OLD_DIGEST}'],
                         'a revert writes back whatever was there before')

    def test_a_commit_already_in_the_registry_is_not_rebuilt(self):
        new = self.release({'lab/x.py': 'x = 1\n'})
        p = self.deploy(new, tags={new[:12]: NEW_DIGEST})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.builds, [], 'a rollback to a kept release is a metadata flip')
        self.assertIn('no build', p.stdout)
        self.assertEqual(self.world['set'], [f'{REPOSITORY}@{NEW_DIGEST}'])

    def test_a_deploy_that_never_goes_live_puts_the_previous_image_back(self):
        new = self.release({'lab/x.py': 'x = 1\n'})
        p = self.deploy(new, live=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.world['set'], [f'{REPOSITORY}@{NEW_DIGEST}', f'{REPOSITORY}@{OLD_DIGEST}'])
        self.assertIn('DEPLOY NOT LIVE', p.stdout)
        self.assertIn(f'REVERTED: https://{HOST} runs {self.old[:7]} again', p.stdout)

    def test_a_failed_read_of_the_metadata_operation_is_retried_not_fatal(self):
        new = self.release({'lab/x.py': 'x = 1\n'})
        p = self.deploy(new, tags={new[:12]: NEW_DIGEST}, op_errors=2)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f'live: https://{HOST} runs {new[:7]}', p.stdout)
        p = self.deploy(new, tags={new[:12]: NEW_DIGEST}, op_errors=99, live=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn('did not confirm; waiting on /healthz anyway', p.stdout)
        self.assertIn('DEPLOY NOT LIVE', p.stdout, 'the wait and the revert still run')

    def test_no_revert_when_the_release_adds_a_migration(self):
        new = self.release({'lab/core/migrations/0099_new.sql': 'create table t (x);\n'})
        p = self.deploy(new, live=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.world['set'], [f'{REPOSITORY}@{NEW_DIGEST}'], 'the older code would refuse the database')
        self.assertIn('NOT REVERTED: the release adds a migration', p.stdout)

    def test_no_revert_when_the_release_steps_the_ledger_schema(self):
        (self.repo / 'lab' / 'accounting').mkdir(parents=True)
        (self.repo / 'lab' / 'accounting' / 'ledger.py').write_text('SCHEMA = 6  # v6\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'ledger v6')
        self.old = self.git('rev-parse', 'HEAD')
        new = self.release({'lab/accounting/ledger.py': 'SCHEMA = 7  # v7\n'})
        p = self.deploy(new, live=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.world['set']), 1, 'the older code may not write the newer ledger')
        self.assertIn('NOT REVERTED: the release changes the ledger SCHEMA', p.stdout)

    def test_another_ledger_change_still_reverts(self):
        (self.repo / 'lab' / 'accounting').mkdir(parents=True)
        (self.repo / 'lab' / 'accounting' / 'ledger.py').write_text('SCHEMA = 6\nX = 1\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'ledger')
        self.old = self.git('rev-parse', 'HEAD')
        new = self.release({'lab/accounting/ledger.py': 'SCHEMA = 6\nX = 2\n'})
        p = self.deploy(new, live=False)
        self.assertEqual(len(self.world['set']), 2)
        self.assertIn('REVERTED:', p.stdout)

    def test_no_revert_when_the_release_changes_a_kill(self):
        new = self.release({'lab/trading/live.py': "SLEEVE_KILLS = {'x': 'owner'}\n"})
        p = self.deploy(new, live=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.world['set']), 1)
        self.assertIn('NOT REVERTED: the release changes a kill, pause, cap or state-file key', p.stdout)

    def test_a_commit_not_on_main_is_refused(self):
        self.release({'lab/x.py': 'x = 1\n'})
        self.git('checkout', '-qb', 'side')
        (self.repo / 'lab' / 'y.py').write_text('y = 1\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'side')
        p = self.deploy(self.git('rev-parse', 'HEAD'))
        self.assertEqual(p.returncode, 1)
        self.assertIn('is not on main: refusing to deploy it', p.stdout)
        self.assertEqual(self.world['calls'], [])


if __name__ == '__main__':
    unittest.main()
