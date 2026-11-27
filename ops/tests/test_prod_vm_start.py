"""The production VM's start scripts (terraform/prod_vm.cloud-init.yaml, #2518): the desk starts only the project's own
image and survives a registry fault on a cached one; desk-watch restarts only the unit whose metadata changed; Caddy
requires Cloudflare's origin-pull certificate only when the CA is set, and its image is pinned by digest; the
liquidation recorder (desk-liq, #3374) and the Kalshi order-book recorder (desk-kbooks, #3498) run keyless in their own
containers that a deploy does not restart, on a network that cannot reach the metadata server (#3539)."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INIT = ROOT / 'terraform/prod_vm.cloud-init.yaml'
CA = ROOT / 'terraform/origin-pull-ca.crt'
# https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem, fetched 2026-11-13 (prod_vm.tf).
CA_SHA256 = 'c14fed0ce5210db0719fea11d1f10b33750dc17d609aeaf47c75e9eff0d7b843'
POSIX = shutil.which('bash') and os.name == 'posix'
DIGEST = 'sha256:' + 'ab' * 32


def script(path: str) -> str:
    """One write_files entry's content, as cloud-init writes it."""
    body = INIT.read_text(encoding='utf-8').split(f'  - path: {path}\n', 1)[1].split('\n  - path: ', 1)[0]
    lines = body.split('\n')[2:]  # permissions, content: |
    return '\n'.join(line[6:] for line in lines).rstrip('\n') + '\n'


# The VM's tools, stubbed: the metadata server answers from $STUB_DIR/attrs/<key>; docker records each call.
CURL = r"""#!/bin/bash
for a in "$@"; do url=$a; done
case "$url" in
  */instance/attributes/) ls "$STUB_DIR/attrs" ;;
  */instance/attributes/*) f="$STUB_DIR/attrs/${url##*/}"; [ -f "$f" ] || exit 22; cat "$f" ;;
  */project/project-id) echo proj-1 ;;
  */service-accounts/default/token) echo '{"access_token": "ya29.meta-token"}' ;;
  *secretmanager*) printf '{"payload": {"data": "%s"}}\n' "$(printf 's3cret' | base64)" ;;
  *) exit 22 ;;
esac
"""
DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$STUB_DIR/calls"
case "$1 $2" in
  "pull "*|"pull -q") exit "${STUB_PULL_RC:-0}" ;;
  "image inspect") [ -n "${STUB_CACHED:-}" ] && echo sha256:cached && exit 0; exit 1 ;;
  "network inspect") [ "$3" = -f ] && { echo "${STUB_NET_IF-desk-rec0}"; exit 0; }; [ -z "${STUB_NO_NET:-}" ]; exit ;;
esac
exit 0
"""
# iptables: records each call; -C finds a rule only when STUB_RULES is set, -I fails when STUB_IPT_RC is.
IPTABLES = r"""#!/bin/bash
echo "iptables $*" >> "$STUB_DIR/calls"
[ "$1" = -C ] && { [ -n "${STUB_RULES:-}" ]; exit; }
exit "${STUB_IPT_RC:-0}"
"""
# What recorder_net must leave in DOCKER-USER (#3539): no TCP or UDP from the recorders' bridge to the metadata server
# but DNS.
METADATA_DROPS = [f'DOCKER-USER -i desk-rec0 -d 169.254.169.254 -p {p} ! --dport 53 -j DROP' for p in ('tcp', 'udp')]
RECORDERS = (('/var/lib/desk/run-liq.sh', 'desk-liq'), ('/var/lib/desk/run-kbooks.sh', 'desk-kbooks'))


@unittest.skipUnless(POSIX, 'runs the shipped bash scripts with stubbed tools')
class Scripts(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / 'attrs').mkdir()
        for name, body in (('curl', CURL), ('docker', DOCKER), ('iptables', IPTABLES),
                           ('docker-credential-gcr', '#!/bin/bash\n')):
            path = self.dir / name
            path.write_text(body)
            path.chmod(0o755)
        lib = self.dir / 'lib.sh'
        lib.write_text(script('/var/lib/desk/lib.sh'))
        self.env = {'PATH': f'{self.dir}:/usr/bin:/bin', 'STUB_DIR': str(self.dir), 'LANG': 'C.UTF-8'}

    def attrs(self, **values):
        for key, value in values.items():
            (self.dir / 'attrs' / key.replace('_', '-')).write_text(value)

    def run_script(self, path: str, **env) -> subprocess.CompletedProcess:
        text = script(path).replace('/var/lib/desk/', f'{self.dir}/').replace('/run/desk', f'{self.dir}/run')
        text = text.replace('/mnt/disks/desk', f'{self.dir}/disk')
        file = self.dir / 'script.sh'
        file.write_text(text)
        return subprocess.run(['bash', str(file)], env={**self.env, **env}, capture_output=True, text=True, timeout=30)

    def lib(self, call: str) -> subprocess.CompletedProcess:
        return subprocess.run(['bash', '-c', f'. {self.dir}/lib.sh; {call}'], env=self.env, capture_output=True,
                              text=True, timeout=30)

    def calls(self) -> str:
        path = self.dir / 'calls'
        return path.read_text() if path.exists() else ''

    def test_only_the_projects_desk_repository_by_tag_or_digest(self):
        good = ('us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab',
                f'europe-west4-docker.pkg.dev/proj-1/desk/desk@{DIGEST}')
        bad = ('docker.io/library/desk:latest', 'us-central1-docker.pkg.dev/proj-2/desk/desk:abc',
               'us-central1-docker.pkg.dev/proj-1/desk/ci-runner:abc', 'us-central1-docker.pkg.dev/proj-1/desk/desk',
               'us-central1-docker.pkg.dev/proj-1/desk/desk@sha256:short', 'us-central1-docker.pkg.dev/proj-1/desk/desk:a b',
               'evil.example/us-central1-docker.pkg.dev/proj-1/desk/desk:abc', '')
        for image in good:
            self.assertEqual(self.lib(f"image_ok '{image}' proj-1").returncode, 0, image)
        for image in bad:
            self.assertNotEqual(self.lib(f"image_ok '{image}' proj-1").returncode, 0, image)

    def test_a_foreign_image_never_reaches_docker(self):
        self.attrs(desk_image='docker.io/someone/desk:1', desk_env='A=1', desk_secrets='S')
        done = self.run_script('/var/lib/desk/run-desk.sh')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('refusing', done.stderr)
        self.assertEqual(self.calls(), '')

    def test_a_tag_sets_the_commit_and_a_digest_leaves_the_images_own(self):
        self.attrs(desk_env='A=1', desk_secrets='S')
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab')
        self.assertEqual(self.run_script('/var/lib/desk/run-desk.sh').returncode, 0)
        run = [c for c in self.calls().splitlines() if c.startswith('docker run --name desk')][-1]
        self.assertIn('-e DESK_COMMIT_SHA', run)
        (self.dir / 'calls').unlink()
        self.attrs(desk_image=f'us-central1-docker.pkg.dev/proj-1/desk/desk@{DIGEST}')
        self.assertEqual(self.run_script('/var/lib/desk/run-desk.sh').returncode, 0)
        run = [c for c in self.calls().splitlines() if c.startswith('docker run --name desk')][-1]
        self.assertNotIn('DESK_COMMIT_SHA', run)
        self.assertTrue(run.endswith(f'desk@{DIGEST}'), run)

    def test_a_failed_pull_starts_the_cached_image_and_only_that(self):
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab', desk_env='', desk_secrets='')
        done = self.run_script('/var/lib/desk/run-desk.sh', STUB_PULL_RC='1', STUB_CACHED='1')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('starting the cached', done.stderr)
        self.assertIn('docker run --name desk', self.calls())
        (self.dir / 'calls').unlink()
        done = self.run_script('/var/lib/desk/run-desk.sh', STUB_PULL_RC='1')
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn('docker run --name desk', self.calls())

    def test_the_desk_container_has_a_hard_memory_limit_and_no_swap(self):
        # #3449: with no limit a 1.25 GB trader thrashed the 2 GB VM until a reset; over the limit the kernel must kill
        # inside the container, so desk.service restarts it in seconds.
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab', desk_env='', desk_secrets='')
        self.assertEqual(self.run_script('/var/lib/desk/run-desk.sh').returncode, 0)
        run = [c for c in self.calls().splitlines() if c.startswith('docker run --name desk ')][-1]
        self.assertIn(' --memory 1350m ', run)
        self.assertIn(' --memory-swap 1350m ', run)
        # The budget behind 1350m counts the recorders at their caps: desk-liq 64m (it uses ~27 MiB), desk-kbooks 96m
        # (it peaked at 64 MiB live, #3504).
        self.assertIn(' --memory 64m ', script('/var/lib/desk/run-liq.sh'))
        self.assertIn(' --memory 96m ', script('/var/lib/desk/run-kbooks.sh'))

    def test_an_unreadable_secret_keeps_the_desk_down(self):
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab', desk_env='', desk_secrets='S')
        broken = CURL.replace("*secretmanager*) printf", "*secretmanager*) exit 22; printf")
        (self.dir / 'curl').write_text(broken)
        done = self.run_script('/var/lib/desk/run-desk.sh')
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn('docker run --name desk', self.calls())

    def test_each_attribute_restarts_only_its_unit(self):
        expected = {'desk-image': 'desk', 'desk-env': 'desk', 'desk-secrets': 'desk', 'desk-nonce': 'desk',
                    'desk-host': 'caddy', 'desk-proxies': 'caddy', 'desk-origin-ca': 'caddy',
                    'desk-liq-nonce': 'desk-liq', 'desk-kbooks-nonce': 'desk-kbooks', 'user-data': '',
                    'enable-oslogin': '', 'ssh-keys': ''}
        for key, unit in expected.items():
            self.assertEqual(self.lib(f'unit_of {key}').stdout.strip(), unit, key)
        self.attrs(desk_image='i:1', desk_host='h', desk_proxies='p', user_data='u')
        before = {u: self.lib(f'sig {u}').stdout for u in ('desk', 'caddy')}
        self.attrs(desk_proxies='p2', user_data='u2')
        after = {u: self.lib(f'sig {u}').stdout for u in ('desk', 'caddy')}
        self.assertEqual(before['desk'], after['desk'])
        self.assertNotEqual(before['caddy'], after['caddy'])
        self.attrs(desk_nonce='1')
        self.assertNotEqual(self.lib('sig desk').stdout, after['desk'])
        self.assertEqual(self.lib('sig caddy').stdout, after['caddy'])

    def test_a_deploy_never_restarts_the_recorders_and_each_nonce_restarts_only_its_own(self):
        units = ('desk', 'caddy', 'desk-liq', 'desk-kbooks')
        self.attrs(desk_image='i:1', desk_host='h')
        before = {u: self.lib(f'sig {u}').stdout for u in units}
        self.attrs(desk_image='i:2')  # what ops/gcp/cd.sh changes
        after = {u: self.lib(f'sig {u}').stdout for u in units}
        self.assertNotEqual(before['desk'], after['desk'])
        self.assertEqual([before[u] for u in units[1:]], [after[u] for u in units[1:]])
        for nonce, unit in (('desk_liq_nonce', 'desk-liq'), ('desk_kbooks_nonce', 'desk-kbooks')):
            self.attrs(**{nonce: '1'})
            last = {u: self.lib(f'sig {u}').stdout for u in units}
            self.assertNotEqual(last[unit], after[unit])
            self.assertEqual([last[u] for u in units if u != unit], [after[u] for u in units if u != unit])
            after = last
        watch = script('/var/lib/desk/watch.sh')
        self.assertIn('systemctl restart desk-liq', watch)
        self.assertIn('systemctl restart desk-kbooks', watch)

    def test_the_recorders_are_passed_no_secret_token_port_or_desk_data(self):
        for path, name, folder, module in (('/var/lib/desk/run-liq.sh', 'desk-liq', 'liquidations', 'liquidations'),
                                           ('/var/lib/desk/run-kbooks.sh', 'desk-kbooks', 'kalshi_books', 'kalshi_books')):
            with self.subTest(name):
                for stale in ('urls', 'calls'):
                    (self.dir / stale).unlink(missing_ok=True)
                self.recorder_is_bare(path, name, folder, module)

    def recorder_is_bare(self, path, name, folder, module):
        logged = CURL.replace('for a in "$@"; do url=$a; done', 'for a in "$@"; do url=$a; done\necho "$url" >> "$STUB_DIR/urls"')
        (self.dir / 'curl').write_text(logged)
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab', desk_env='K=1',
                   desk_secrets='ALPACA_API_KEY,BYBIT_DEMO_SECRET')
        done = self.run_script(path)
        self.assertEqual(done.returncode, 0, done.stderr)
        urls = (self.dir / 'urls').read_text()
        self.assertNotIn('secretmanager', urls)
        self.assertNotIn('token', urls)
        self.assertNotIn('desk-secrets', urls)
        self.assertNotIn('desk-env', urls)
        run = [c for c in self.calls().splitlines() if c.startswith('docker run')]
        self.assertEqual(len(run), 1, self.calls())
        args = run[0].split()
        # The env allowlist: one plain variable, no env file, no name passed through from this shell.
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '-e'], ['DESK_DATA_DIR=/data'])
        self.assertNotIn('--env-file', args)
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '-v'],
                         [f'{self.dir}/disk/volume/{folder}:/data/{folder}'])
        for absent in ('-p', '--privileged', '--cap-add', '--net', '--network=host', 'host'):
            self.assertNotIn(absent, args)
        # Only the recorders' own network, never the desk's (where caddy and the desk listen) or the host's.
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '--network'], ['desk-rec'])
        for present in ('--read-only', '--cap-drop', 'no-new-privileges', '--name'):
            self.assertIn(present, args)
        self.assertEqual(args[args.index('--name') + 1], name)
        self.assertEqual(args[-5:], ['us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab', 'python3', '-m',
                                     f'lab.marketdata.{module}', 'run'])

    def test_the_recorders_start_only_behind_the_metadata_drop(self):
        # #3539: the VM's token (Secret Manager, the backup bucket) is one request to the metadata server away; a
        # recorder parses public feeds, so its bridge must drop that request before the container exists.
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab')
        for path, name in RECORDERS:
            with self.subTest(name):
                (self.dir / 'calls').unlink(missing_ok=True)
                done = self.run_script(path, STUB_NO_NET='1')
                self.assertEqual(done.returncode, 0, done.stderr)
                calls = self.calls().splitlines()
                self.assertIn('docker network create -o com.docker.network.bridge.name=desk-rec0 '
                              '-o com.docker.network.bridge.enable_icc=false desk-rec', calls)
                for rule in METADATA_DROPS:
                    self.assertIn(f'iptables -I {rule}', calls)
                run = next(i for i, c in enumerate(calls) if c.startswith('docker run'))
                last_rule = max(i for i, c in enumerate(calls) if c.startswith('iptables -I'))
                self.assertLess(last_rule, run)
                self.assertIn(f'docker run --name {name} --network desk-rec ', calls[run])

    def test_the_metadata_drop_is_added_once_across_restarts(self):
        # A docker restart or a recorder restart runs recorder_net again: rules already there are not stacked.
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab')
        done = self.run_script('/var/lib/desk/run-liq.sh', STUB_RULES='1')
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = self.calls()
        self.assertNotIn('iptables -I', calls)
        self.assertNotIn('docker network create', calls)
        for rule in METADATA_DROPS:
            self.assertIn(f'iptables -C {rule}', calls)

    def test_no_recorder_starts_without_the_metadata_drop(self):
        self.attrs(desk_image='us-central1-docker.pkg.dev/proj-1/desk/desk:0123456789ab')
        for path, name in RECORDERS:
            for env, why in (({'STUB_IPT_RC': '4'}, 'the rule cannot be installed'),
                             ({'STUB_NET_IF': 'br-123abc'}, 'desk-rec exists on another bridge, which no rule names')):
                with self.subTest(name, why=why):
                    (self.dir / 'calls').unlink(missing_ok=True)
                    done = self.run_script(path, **env)
                    self.assertNotEqual(done.returncode, 0)
                    self.assertNotIn('docker run', self.calls())

    def test_the_desk_keeps_the_metadata_server(self):
        # The desk reads its secrets through the token; it stays on the desk network, which no rule names.
        desk = script('/var/lib/desk/run-desk.sh')
        self.assertNotIn('recorder_net', desk)
        self.assertIn('docker run --name desk --network desk ', desk)
        self.assertNotIn('desk-rec', script('/var/lib/desk/run-caddy.sh'))

    def test_the_recorders_refuse_a_foreign_image(self):
        self.attrs(desk_image='docker.io/someone/desk:1')
        for path in ('/var/lib/desk/run-liq.sh', '/var/lib/desk/run-kbooks.sh'):
            done = self.run_script(path)
            self.assertNotEqual(done.returncode, 0, path)
            self.assertIn('refusing', done.stderr)
            self.assertEqual(self.calls(), '')

    def caddyfile(self, **attrs) -> tuple[str, Path]:
        self.attrs(desk_host='example.com', desk_proxies='173.245.48.0/20', **attrs)
        done = self.run_script('/var/lib/desk/run-caddy.sh')
        self.assertEqual(done.returncode, 0, done.stderr)
        conf = self.dir / 'caddy-conf'
        return (conf / 'Caddyfile').read_text(), conf

    def test_caddy_requires_the_client_certificate_only_with_a_ca(self):
        text, conf = self.caddyfile()
        self.assertNotIn('client_auth', text)
        self.assertFalse((conf / 'origin-pull-ca.pem').exists())
        self.assertIn('reverse_proxy desk:8080', text)
        pem = CA.read_text()
        text, conf = self.caddyfile(desk_origin_ca=pem)
        self.assertIn('client_auth {\n\t\t\tmode require_and_verify\n\t\t\ttrust_pool file /etc/caddy/origin-pull-ca.pem', text)
        self.assertEqual((conf / 'origin-pull-ca.pem').read_text().strip(), pem.strip())
        self.assertIn('trusted_proxies static 173.245.48.0/20', text)
        run = [c for c in self.calls().splitlines() if c.startswith('docker run --name caddy')][-1]
        self.assertIn(f'-v {conf}:/etc/caddy:ro', run)
        # Off again: the CA file goes, so a stale one can never be trusted.
        (self.dir / 'attrs' / 'desk-origin-ca').write_text('')
        text, conf = self.caddyfile()
        self.assertNotIn('client_auth', text)
        self.assertFalse((conf / 'origin-pull-ca.pem').exists())


class Recorder(unittest.TestCase):
    def test_the_desk_unit_restarts_a_container_that_exits(self):
        # #3449: an OOM-killed trader ends the container (terminal/split.py supervise); this brings it back.
        unit = script('/etc/systemd/system/desk.service')
        self.assertIn('Restart=always', unit)
        self.assertIn('RestartSec=10', unit)

    def test_the_units_start_at_boot(self):
        text = INIT.read_text(encoding='utf-8')
        for name, run in (('desk-liq', 'run-liq.sh'), ('desk-kbooks', 'run-kbooks.sh')):
            self.assertIn(f'- path: /etc/systemd/system/{name}.service', text)
            self.assertRegex(text, rf'systemctl start [^\n]*{name}\.service')
            unit = script(f'/etc/systemd/system/{name}.service')
            self.assertIn(f'ExecStart=/bin/bash /var/lib/desk/{run}', unit)
            self.assertIn('Restart=always', unit)

    def test_production_trader_only_reads_the_recorders(self):
        # #3407, after the reboot that installed desk-liq: the desk never tries for the recorder's lock in production;
        # #3498: it only reads the Kalshi book recorder's heartbeat.
        tf = (ROOT / 'terraform/prod_vm.tf').read_text(encoding='utf-8')
        self.assertIn('var.prod_live ? { LIQ_RECORD = "status" } : {},', tf)
        self.assertIn('var.prod_live ? { KALSHI_BOOKS = "status" } : {},', tf)

    def test_a_hand_set_recorder_nonce_survives_an_apply(self):
        tf = (ROOT / 'terraform/prod_vm.tf').read_text(encoding='utf-8')
        ignored = re.search(r'ignore_changes\s*=\s*\[(.*)\]\n', tf).group(1)
        for key in ('desk-image', 'desk-nonce', 'desk-liq-nonce', 'desk-kbooks-nonce'):
            self.assertIn(f'metadata["{key}"]', ignored)

    def test_a_restore_moves_the_recorders_onto_the_restored_volume(self):
        desk = script('/var/lib/desk/run-desk.sh')
        restore = desk.split('mv /mnt/disks/desk/incoming /mnt/disks/desk/volume', 1)[1].split('fi\n', 1)[0]
        self.assertIn('systemctl --no-block restart desk-liq.service', restore)
        self.assertIn('systemctl --no-block restart desk-kbooks.service', restore)


class Pins(unittest.TestCase):
    def test_the_vendored_origin_pull_ca_is_cloudflares(self):
        data = CA.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), CA_SHA256)
        self.assertEqual(data.count(b'-----BEGIN CERTIFICATE-----'), 1)
        self.assertNotIn(b'PRIVATE KEY', data)
        self.assertIn(CA_SHA256, (ROOT / 'terraform/prod_vm.tf').read_text(encoding='utf-8'))

    def test_every_image_the_vm_runs_by_name_is_pinned_by_digest(self):
        refs = re.findall(r'docker\.io/\S+', INIT.read_text(encoding='utf-8'))
        self.assertTrue(refs)
        for ref in refs:
            self.assertRegex(ref, r'@sha256:[0-9a-f]{64}$')

    def test_the_runtime_diagram_names_the_caddy_the_vm_runs(self):
        version = re.search(r'docker\.io/library/caddy:([\d.]+)@', INIT.read_text(encoding='utf-8')).group(1)
        overview = (ROOT / 'docs/architecture/overview.md').read_text(encoding='utf-8')
        self.assertIn(f'caddy["caddy {version} pinned by digest', overview)


if __name__ == '__main__':
    unittest.main()
