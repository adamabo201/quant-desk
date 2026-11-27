"""ops/gcp_restore_drill.sh, the owner-run full restore drill (#2249, docs/operations/backup-restore.md).

The drill runs end to end against a local directory target (``DRILL_TARGET``), a fake gcloud (``DRILL_GCLOUD``),
a stand-in service (``DRILL_SERVICE``) and a Python (``DRILL_PYTHON``) that answers ``-m lab fence status`` from the
restored marker and hands every other call to the real interpreter: the real terminal's start time depends on the
machine, so CI would time it, not the drill, and ``python -m lab`` needs numpy, which the ops job does not install
(lab.trading.live.restore_fence has its own tests). The stand-in records the environment the script gives it and answers /healthz from that environment the
way terminal/service.py does. The tests pin the drill's safety: the backup target is never written, gcloud is only
asked for the snapshot list and the one scratch disk, the scratch disk is deleted on failure too, the service gets
only the scrubbed variables (paused, staged, dev, no backup, the scratch copy), the restore is fenced, no token is
printed, and the script refuses production.
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lab.core import backup

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'ops' / 'gcp_restore_drill.sh'
TOKEN = 'ya29.drill-test-token-never-printed'
FAKE_GCLOUD = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_GCLOUD_LOG"
case "$1 $2 $3" in
  "compute snapshots list") printf 'desk-prod-data-snap-1\t2026-11-10T19:00:31.123-08:00\n' ;;
  "compute disks describe") [[ "${FAKE_GCLOUD_FAIL:-}" != describe ]] || exit 1; echo READY ;;
esac
'''

# Starts only on what the drill's scrubbed environment allows, like terminal/service.py under STAGING=1 (which refuses
# to boot with a strategy key); records that environment; serves /healthz from it.
SERVICE = r'''import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
Path(RECORD).write_text(json.dumps(dict(os.environ)))
if any(k.startswith(('ALPACA_', 'BACKUP_GCS_')) for k in os.environ):
    sys.exit(2)
fence = Path(os.environ['LAB_LIVE_DIR']) / 'restore-fence.json'


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {'ok': True, **({'paused': True} if os.environ.get('DESK_PAUSE') == '1' else {}),
                **({'orders': 'skipped: staging'} if os.environ.get('STAGING') == '1' else {}),
                'restore_fence': {'fenced': fence.is_file()}}
        out = json.dumps(body).encode()
        self.send_response(200 if self.path == '/healthz' else 404)
        self.end_headers()
        self.wfile.write(out)


HTTPServer(('127.0.0.1' if os.environ.get('DESK_ENV') == 'dev' else '0.0.0.0', int(os.environ['PORT'])), H).serve_forever()
'''
# ``-m lab fence status --dir D`` as lab/__main__.py answers it (no state.json: exit 3; else the marker's ``fenced``),
# without importing lab (numpy); anything else execs the real interpreter with the environment untouched.
FAKE_PYTHON = r'''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[:4] != ['-m', 'lab', 'fence', 'status']:
    os.execv(sys.executable, [sys.executable, *args])
if args[4:5] != ['--dir'] or not (Path(args[5]) / 'state.json').is_file():
    sys.exit(3)
print(json.dumps({'fenced': (Path(args[5]) / 'restore-fence.json').is_file()}))
'''
SCRUBBED = {'PATH', 'HOME', 'DESK_ENV', 'DESK_PAUSE', 'STAGING', 'LAB_BACKUP', 'DESK_DATA_DIR', 'LAB_LIVE_DIR',
            'LAB_CACHE', 'PORT'}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file()}


@unittest.skipIf(os.name == 'nt' or not shutil.which('bash'), 'a bash script for Linux and WSL')
class RestoreDrill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='drill-test-'))
        vol = cls.tmp / 'vol'
        (vol / 'lab-live').mkdir(parents=True)
        (vol / 'lab-live' / 'orders.jsonl').write_text('{"id": "lab-1"}\n')
        con = sqlite3.connect(vol / 'lab-live' / 'desk.sqlite')
        con.execute('CREATE TABLE t (x)')
        con.execute('INSERT INTO t VALUES (1)')
        con.commit()
        con.close()
        cls.bucket = cls.tmp / 'bucket'
        target, now = backup.DirTarget(cls.bucket), dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        # The daily two hours ago with order c1; the hourly an hour later also has c2, as production's would.
        cls.trade(vol, ['c1'], ['c1'])
        backup.run(target, vol, now - dt.timedelta(hours=2))
        cls.trade(vol, ['c1', 'c2'], ['c1', 'c2'])
        cls.hourly_key = backup.run_hourly(target, vol, now - dt.timedelta(hours=1))['key']
        # A second bucket whose newest hourly holds a state with c3 pending and no split line for it: the pair a backup
        # taken in path order could hold (lab.core.backup._copy_rank).
        cls.torn = cls.tmp / 'torn-bucket'
        shutil.copytree(cls.bucket, cls.torn)
        cls.trade(vol, ['c1', 'c2', 'c3'], ['c1', 'c2'])
        backup.run_hourly(backup.DirTarget(cls.torn), vol, now)
        cls.gcloud = cls.tmp / 'gcloud'
        cls.gcloud.write_text(FAKE_GCLOUD)
        cls.gcloud.chmod(0o755)
        cls.python = cls.tmp / 'python'
        cls.python.write_text(f'#!{sys.executable}\n' + FAKE_PYTHON)
        cls.python.chmod(0o755)
        cls.record = cls.tmp / 'service-env.json'
        cls.service = cls.tmp / 'service.py'
        cls.service.write_text(f'RECORD = {str(cls.record)!r}\n' + SERVICE)

    @staticmethod
    def trade(vol: Path, pending: list, logged: list) -> None:
        """state.json with ``pending`` orders and their outbox cleared; fill_splits.jsonl with ``logged``'s lines."""
        (vol / 'lab-live' / 'state.json').write_text(json.dumps({'sleeves': {}, 'fill_book': {
            'pending': {c: {'symbol': 'SPY', 'submitted_at': '2026-11-24T14:00:00+00:00'} for c in pending},
            'split_outbox': []}}))
        (vol / 'lab-live' / 'fill_splits.jsonl').write_text(''.join(json.dumps({'cid': c}) + '\n' for c in logged))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=self.tmp))
        self.log = self.work / 'gcloud.log'

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('BACKUP_', 'DRILL_', 'DESK_', 'LAB_'))}
        env.update(TMPDIR=str(self.work), DRILL_TARGET=f'dir:{self.bucket}', DRILL_GCLOUD=str(self.gcloud),
                   DRILL_PYTHON=str(self.python), DRILL_PORT=str(_free_port()), FAKE_GCLOUD_LOG=str(self.log),
                   DRILL_SERVICE=str(self.service),
                   BACKUP_GCS_TOKEN=TOKEN,
                   # The stand-in, like the real service under STAGING=1, refuses to boot with a key in its environment.
                   ALPACA_STRATEGY_KEY='PKDRILLTESTNOTAKEY', ALPACA_STRATEGY_SECRET='drill-test-secret')
        env.update(extra)
        return env

    def run_drill(self, *args, **extra):
        return subprocess.run(['bash', str(SCRIPT), *args], cwd=ROOT, env=self.env(**extra), capture_output=True,
                              text=True, timeout=400)

    def sourced(self, snippet: str, **extra):
        return subprocess.run(['bash', '-c', f'source "$1"; {snippet}', 'drill-test', str(SCRIPT)], cwd=ROOT, env=self.env(**extra),
                              capture_output=True, text=True, timeout=120)

    def gcloud_calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def assert_only_allowed_gcloud(self):
        for call in self.gcloud_calls():
            words = call.split()
            self.assertTrue(words[:3] == ['compute', 'snapshots', 'list'] or
                            (words[:2] == ['compute', 'disks'] and words[2] in ('create', 'describe', 'delete')
                             and words[3] == 'desk-drill-scratch'), call)

    def test_full_drill_restores_serves_fences_and_cleans_up(self):
        before = _tree(self.bucket)
        p = self.run_drill()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        tsv = list(self.work.glob('desk-restore-drill-*.tsv'))
        self.assertEqual(len(tsv), 1)
        rows = [line.split('\t') for line in tsv[0].read_text().splitlines()[1:]]
        self.assertEqual([r[0] for r in rows], ['list', 'restore_daily', 'restore_hourly', 'overlay', 'coherence', 'serve',
                                                'fence', 'snapshot'])
        notes = {r[0]: r[3] for r in rows}
        self.assertEqual(notes['overlay'], 'overlaid=true')
        self.assertEqual(notes['coherence'], 'databases_ok=1;fence=restored;pending=2;missing=0')
        self.assertIn('| hourly laid over the daily | yes |', p.stdout)
        self.assertIn('fenced=true', notes['fence'])
        self.assertIn('paused=true;staging=true;healthz_fenced=true', notes['serve'])
        seen = json.loads(self.record.read_text())
        lib = {'LD_LIBRARY_PATH'} if os.environ.get('LD_LIBRARY_PATH') else set()
        self.assertEqual(set(seen) - {'LC_CTYPE'}, SCRUBBED | lib, 'the service saw more than the scrubbed environment')
        self.assertEqual({k: seen[k] for k in ('DESK_ENV', 'DESK_PAUSE', 'STAGING', 'LAB_BACKUP')},
                         {'DESK_ENV': 'dev', 'DESK_PAUSE': '1', 'STAGING': '1', 'LAB_BACKUP': '0'})
        self.assertIn('/desk-restore-drill.', seen['DESK_DATA_DIR'])
        self.assertTrue(seen['LAB_LIVE_DIR'].startswith(seen['DESK_DATA_DIR'] + '/'))
        self.assertIn('disk_deleted=true', notes['snapshot'])
        self.assertIn('compute disks delete desk-drill-scratch --zone=europe-west4-a --quiet', self.gcloud_calls())
        self.assert_only_allowed_gcloud()
        self.assertEqual(_tree(self.bucket), before, 'the drill wrote the backup target')
        self.assertEqual(list(self.work.glob('desk-restore-drill.*')), [], 'the scratch directory was left behind')
        for text in (p.stdout, p.stderr):
            self.assertNotIn('Bearer', text)
            self.assertNotIn(TOKEN, text)
            self.assertNotIn('desk-prod-data-snap-1', text)
        self.assertIn('| RPO data-disk snapshot |', p.stdout)
        self.assertIn('| RTO total, archive path (estimated) |', p.stdout)

    def test_the_hourly_is_laid_over_the_daily_as_the_recovery_does(self):
        p = self.run_drill('--no-snapshot', '--keep')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        kept = Path(p.stdout.split('kept: ')[1].strip())
        live = kept / 'volume' / 'lab-live'
        state = json.loads((live / 'state.json').read_text())
        self.assertEqual(sorted(state['fill_book']['pending']), ['c1', 'c2'])  # the hourly's state, not the daily's
        self.assertEqual((live / 'fill_splits.jsonl').read_text().count('cid'), 2)
        fence = json.loads((live / 'restore-fence.json').read_text())
        self.assertEqual((fence['status'], fence['backup']['key']), ('restored', self.hourly_key))
        self.assertTrue((live / 'orders.jsonl').exists())

    def test_a_merged_volume_whose_state_outruns_its_split_log_fails_the_drill(self):
        p = self.run_drill('--no-snapshot', DRILL_TARGET=f'dir:{self.torn}')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('1 pending orders without their split record', p.stderr)
        self.assertIn('the restored volume is not coherent', p.stderr)
        self.assertEqual(list(self.work.glob('desk-restore-drill.*')), [], 'the scratch directory was left behind')

    def test_an_hourly_older_than_the_daily_is_not_laid_over_it(self):
        p = self.sourced('drill_init; DAILY_CREATED=2026-11-24T06:30:00+00:00; HOURLY_CREATED=2026-11-24T05:00:00+00:00; '
                         'HOURLY_KEY=hourly/2026-11-24T05.tar.gz; phase_overlay; cat "$TSV"')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('overlay\t', p.stdout)
        self.assertIn('skipped=hourly_not_newer', p.stdout)

    def test_the_scrubbed_environment_keeps_the_library_path(self):
        # #2552: a toolcache Python needs LD_LIBRARY_PATH to load libpython; env -i dropped it (exit 127 on the runner).
        lib = ':'.join(filter(None, [os.environ.get('LD_LIBRARY_PATH'), str(self.work)]))
        p = self.sourced('drill_init; scrubbed env', LD_LIBRARY_PATH=lib)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f'LD_LIBRARY_PATH={lib}', p.stdout.splitlines())
        self.assertNotIn('PKDRILLTESTNOTAKEY', p.stdout)

    def test_a_failed_snapshot_still_deletes_the_scratch_disk(self):
        p = self.sourced('drill_init; phase_snapshot', FAKE_GCLOUD_FAIL='describe')
        self.assertNotEqual(p.returncode, 0)
        calls = self.gcloud_calls()
        self.assertIn('compute disks create desk-drill-scratch', ' | '.join(calls))
        self.assertTrue(calls[-1].startswith('compute disks delete desk-drill-scratch'), calls)
        self.assert_only_allowed_gcloud()
        self.assertEqual(list(self.work.glob('desk-restore-drill.*')), [])

    def test_lab_backup_is_only_listed_and_restored_into_scratch(self):
        before = _tree(self.bucket)
        for call in ('backup_ro run --root /tmp', 'backup_ro run --hourly', 'backup_ro restore --to /tmp/elsewhere',
                     'backup_ro restore --to "$SCRATCH/../escape"', 'backup_ro'):
            p = self.sourced(f'drill_init; {call}')
            self.assertEqual(p.returncode, 2, call)
            self.assertIn('refused' if 'run' in call or call == 'backup_ro' else 'scratch directory', p.stderr, call)
        self.assertEqual(_tree(self.bucket), before)

    def test_gcloud_is_refused_anything_but_the_snapshot_list_and_the_scratch_disk(self):
        for call in ('compute disks delete desk-prod-data --zone=europe-west4-a --quiet',
                     'compute disks create desk-prod-data', 'compute instances stop desk-prod',
                     'compute snapshots delete desk-prod-data-snap-1', 'storage rm gs://x/volume/a.tar.gz',
                     'compute ssh desk-prod'):
            p = self.sourced(f'gcloud_ro {call}')
            self.assertEqual(p.returncode, 2, call)
            self.assertIn('refused', p.stderr, call)
        self.assertEqual(self.gcloud_calls(), [], 'a refused call reached gcloud')

    def test_refuses_to_run_on_production(self):
        marker = self.work / 'mnt-disks-desk'
        marker.mkdir()
        p = self.run_drill(DRILL_PROD_MARKERS=str(marker))
        self.assertEqual(p.returncode, 2)
        self.assertIn('refusing to run', p.stderr)
        self.assertEqual(self.gcloud_calls(), [])
        self.assertEqual(list(self.work.glob('desk-restore-drill*')), [])

    def test_needs_a_backup_target(self):
        env = self.env()
        env.pop('DRILL_TARGET')
        p = subprocess.run(['bash', str(SCRIPT), '--no-snapshot'], cwd=ROOT, env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn('set BACKUP_GCS_BUCKET', p.stderr)


if __name__ == '__main__':
    unittest.main()
