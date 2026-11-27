"""The owner's PC as the self-hosted runner for every pull-request CI job (#2066, #3478): ops/pc/pc_runner.sh installs
it in WSL and ops/pc/pc_runner.ps1 keeps WSL up. The GCP runner pools are retired (owner, 2026-11-24): no workflow names
them, and nothing falls back to them.

The rule for `pc`: every runner there runs PR code as the same user, so a job on it holds no secret and no write scope
(only the read-only GITHUB_TOKEN) and checks out without keeping the token; a job that holds a right, a secret, or must
run while the PC is off (a schedule, the gate, a deploy) runs on GitHub's ARM runner. The runner user must not see the
Windows drives, the owner's home or WSL interop.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / 'pc'
sys.path.insert(0, str(HERE))
from ops.tests.bash_env import bash_env  # noqa: E402

SCRIPT = HERE / 'pc_runner.sh'
PS1 = HERE / 'pc_runner.ps1'
WORKFLOWS = HERE.parents[1] / '.github' / 'workflows'
BASH = shutil.which('bash')
ARM = 'ubuntu-24.04-arm'
SCHEDULE_ON_ARM = "${{ github.event_name == 'schedule' && 'ubuntu-24.04-arm' || 'pc' }}"
# Where each job that can reach the PC runs (#3478); a job not listed here runs on ARM.
ON_PC = {
    'ci.yml': dict.fromkeys(['changes', 'suites', 'service', 'ops', 'docker', 'ci'], 'pc'),
    'hygiene.yml': {'secrets': SCHEDULE_ON_ARM, 'pip-audit': SCHEDULE_ON_ARM, 'terraform': 'pc'},
    'render-smoke.yml': {'pages': 'pc'},
}
# Events whose run holds rights a PR's code must never see, or runs another branch's YAML on a PR's behalf.
NEVER_ON_PC = ('workflow_run', 'pull_request_target', 'issue_comment', 'pull_request_review_comment', 'workflow_call',
               'issues', 'release', 'repository_dispatch')


def workflow_jobs(text):
    body = text[text.index("\njobs:\n"):]
    starts = [(m.group(1), m.start()) for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\n", body, re.M)]
    return {name: body[s:(starts[i + 1][1] if i + 1 < len(starts) else len(body))]
            for i, (name, s) in enumerate(starts)}


def runs_on(job):
    return [m.strip() for m in re.findall(r"^    runs-on: ([^#\n]+)", job, re.M)]


def block(text, indent):
    """The `permissions:` block at `indent` spaces, as its lines, or None when there is none."""
    m = re.search(rf"^{' ' * indent}permissions:(.*)\n((?:{' ' * (indent + 2)}\S.*\n)*)", text, re.M)
    if m is None:
        return None
    return [m.group(1).strip()] + [line.strip() for line in m.group(2).splitlines()]


def workflows():
    return {wf.name: wf.read_text(encoding='utf-8') for wf in sorted(WORKFLOWS.glob('*.y*ml'))}


class NoWorkflowNamesTheGcpPools(unittest.TestCase):
    def test_no_workflow_names_a_gcp_pool_or_its_variables(self):
        for name, text in workflows().items():
            for word in ('CI_RUNS_ON', 'CI_LIGHT_RUNS_ON', 'gcp-light', 'CI_PC_', 'outputs.heavy'):
                self.assertNotIn(word, text, name)
            for job, body in workflow_jobs(text).items():
                for value in runs_on(body):
                    self.assertNotRegex(value, r'(?i)gcp|self-hosted|vars\.', f'{name} {job}')

    def test_every_job_runs_on_the_pc_or_arm_and_the_pc_jobs_are_these(self):
        seen = {}
        for name, text in workflows().items():
            for job, body in workflow_jobs(text).items():
                values = runs_on(body)
                self.assertEqual(len(values), 1, f'{name} {job}')
                if values[0] != ARM:
                    seen.setdefault(name, {})[job] = values[0]
        self.assertEqual(seen, ON_PC)

    def test_the_gate_runs_on_arm(self):
        # It posts review-gates (statuses: write) and dispatches the gate (actions: write), and its schedule and
        # ci-completion runs must happen while the PC is off.
        jobs = workflow_jobs(workflows()['gates.yml'])
        self.assertEqual({job: runs_on(body) for job, body in jobs.items()},
                         {'gates-eval': [ARM], 'gates-sweep': [ARM]})


class APcJobHoldsNothingWorthStealing(unittest.TestCase):
    """The security property: a job on `pc` holds no secret, no write scope and no persisted token, and no event that
    carries rights starts it."""

    def pc_jobs(self):
        all_wf = workflows()
        for name, jobs in ON_PC.items():
            text = all_wf[name]
            for job, body in workflow_jobs(text).items():
                if job in jobs:
                    yield name, text, job, body

    def test_no_secret_and_no_write_scope(self):
        for name, text, job, body in self.pc_jobs():
            with self.subTest(f'{name} {job}'):
                # The context, not hygiene's job named `secrets` (`needs: secrets`, `needs.secrets.outputs`).
                self.assertNotRegex(body, r'(?<!needs\.)\bsecrets\s*[.\[]|secrets:\s*inherit|\(\s*secrets\s*\)')
                self.assertNotRegex(body, r'\benvironment:')
                top = block(text, 0)
                self.assertIsNotNone(top, 'no top-level permissions: the repository default token decides')
                scopes = block(body, 4) or top
                for line in top + scopes:
                    self.assertNotRegex(line, r'write', line)

    def test_every_checkout_drops_the_token(self):
        for name, text, job, body in self.pc_jobs():
            with self.subTest(f'{name} {job}'):
                self.assertEqual(body.count('persist-credentials: false'), body.count('uses: actions/checkout'))

    def test_no_event_with_rights_starts_a_pc_workflow(self):
        for name, text, job, body in self.pc_jobs():
            on = text.split('\non:\n', 1)[1].split('\npermissions:', 1)[0]
            for event in NEVER_ON_PC:
                self.assertNotRegex(on, rf'(?m)^  {event}:', f'{name}: {event}')

    def test_a_scheduled_run_never_waits_for_the_pc(self):
        # The weekly hygiene run must happen while the PC is off; the PR-only terraform job never runs on it.
        jobs = workflow_jobs(workflows()['hygiene.yml'])
        for job, value in ON_PC['hygiene.yml'].items():
            if value == 'pc':
                cond = re.search(r'(?m)^    if: (.+)$', jobs[job]).group(1)
                self.assertIn("github.event_name == 'pull_request'", cond, job)


class InstallerKeepsTheJobsAwayFromTheOwner(unittest.TestCase):
    TEXT = SCRIPT.read_text(encoding='utf-8')

    def test_label_pc_only_never_the_gcp_pools(self):
        self.assertIn("--labels pc --no-default-labels", self.TEXT)
        self.assertNotRegex(self.TEXT, r"--labels[^\n]*gcp")

    def test_the_token_never_reaches_argv_or_the_log(self):
        self.assertNotIn('--token', self.TEXT)
        self.assertIn('ACTIONS_RUNNER_INPUT_TOKEN="$token"', self.TEXT)
        self.assertNotRegex(self.TEXT, r'echo[^\n]*\$token')

    def test_the_unit_runs_as_runner_inside_the_sandbox(self):
        unit = self.TEXT.split('cat > "$UNIT" <<EOF\n', 1)[1].split('\nEOF\n', 1)[0]
        for line in ('User=runner', 'NoNewPrivileges=yes', 'ProtectSystem=strict', 'ProtectHome=yes', 'PrivateTmp=yes',
                     'TemporaryFileSystem=/mnt:ro', 'BindReadOnlyPaths=/mnt/wsl/resolv.conf',
                     'InaccessiblePaths=-/run/WSL', 'UnsetEnvironment=WSL_INTEROP WSLENV WSL_DISTRO_NAME',
                     'ExecStartPre=$CLEAN $BASE/%i', 'KillMode=mixed', 'MemoryMax=8G', 'Slice=desk-pc-runner.slice'):
            self.assertIn(line + '\n', unit)
        self.assertIn('ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s', self.TEXT)   # wiped after every job
        # The runner refuses a hook whose name does not end in .sh, .ps1 or .js, and fails the job (first PC run).
        self.assertRegex(self.TEXT, r"\nCLEAN=/usr/local/libexec/[a-z-]+\.sh\b")
        self.assertIn('--shell /usr/sbin/nologin runner', self.TEXT)
        self.assertIn('sha256sum -c -', self.TEXT)

    def test_one_memory_cap_holds_every_runner(self):
        # #3478: with no route to switch off, the memory guard went; the slice caps all runners together instead.
        sl = self.TEXT.split('cat > "$SLICE" <<EOF\n', 1)[1].split('\nEOF\n', 1)[0]
        self.assertIn('[Slice]\nMemoryMax=$PC_RUNNERS_MEMORY', sl)
        self.assertIn('rm -rf "$BASE" "$UNIT" "$SLICE" "$CONF" "$CLEAN" "$SELF"', self.TEXT)

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_count_and_the_cap_survive_a_refresh_and_the_file_is_never_run(self):
        # #3478: refresh re-runs install with no variables set; before $CONF it fell back to 3 runners, dropping any more.
        lines = self.TEXT.splitlines()
        first = next(i for i, line in enumerate(lines) if line.startswith('conf() {'))
        last = next(i for i, line in enumerate(lines) if line.startswith('case "$PC_RUNNERS_MEMORY" in'))
        settings = '\n'.join(lines[first:last + 1])
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / 'desk-pc-runner.conf'
            pwned = Path(tmp) / 'pwned'

            def run(env=None):
                script = (f"set -euo pipefail\nCONF='{conf.as_posix()}'\ndie() {{ echo \"pc_runner: $*\" >&2; exit 1; }}\n"
                          f"{settings}\necho \"$PC_RUNNERS $PC_RUNNERS_MEMORY\"\n")
                return subprocess.run([BASH, '-c', script], capture_output=True, text=True,
                                      env=bash_env({**os.environ, **(env or {})}), cwd=tmp)

            self.assertEqual(run().stdout.strip(), '3 10G')                       # no file: the defaults
            conf.write_text('PC_RUNNERS=5\nPC_RUNNERS_MEMORY=12G\n')
            self.assertEqual(run().stdout.strip(), '5 12G')                       # what install last wrote
            self.assertEqual(run({'PC_RUNNERS': '4'}).stdout.strip(), '4 12G')    # a set variable wins
            for bad in ('PC_RUNNERS=9\n', 'PC_RUNNERS=$(touch pwned)\n', 'PC_RUNNERS_MEMORY=1T\n'):
                conf.write_text(bad)
                r = run()
                self.assertEqual(r.returncode, 1, bad)
                self.assertIn('must be', r.stderr, bad)
            self.assertFalse(pwned.exists())

    @unittest.skipIf(BASH is None or sys.platform == 'win32', 'the installer runs in WSL or Linux')
    def test_refuses_without_root(self):
        if os.geteuid() == 0:
            self.skipTest('runs as root')
        run = subprocess.run([BASH, str(SCRIPT), 'install'], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode, 1)
        self.assertIn('run as root', run.stderr)

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_a_token_piped_from_windows_powershell_loses_its_bom_and_crlf(self):
        # Regression: PowerShell 5.1 piped a BOM, the token and CRLF; GitHub refused it ("headers must contain only ASCII").
        fn = re.search(r"^read_token\(\) \{.*?^\}\n", self.TEXT, re.M | re.S).group(0)
        run = subprocess.run([BASH, '-c', fn + 'read_token'], input=b'\xef\xbb\xbfAB12_cd-3.x\r\n', capture_output=True)
        self.assertEqual(run.stdout, b'AB12_cd-3.x')

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_wipe_refuses_any_directory_but_an_instance(self):
        clean = self.TEXT.split("cat > \"$CLEAN\" <<'EOF'\n", 1)[1].split('\nEOF\n', 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / '_work' / 'keep'
            keep.mkdir(parents=True)
            run = subprocess.run([BASH, '-c', clean, 'clean', Path(tmp).as_posix()], capture_output=True, text=True)
            self.assertEqual(run.returncode, 1)
            self.assertTrue(keep.exists())

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_wipe_refuses_dot_dot_and_anything_but_digits_after_the_base(self):
        # #2084: '/var/lib/desk-pc-runner/1/../..' passed the old '"$base"/[0-9]*' match.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'base'
            keep = base / '_work' / 'keep'
            keep.mkdir(parents=True)
            (base / '1' / '_work').mkdir(parents=True)
            for bad in ('1/..', '1/../..', '1/../1', '1/', '1a', '1/x', '', '-1'):
                run = self._hook(tmp, {}, tmp, args=[f'{base.as_posix()}/{bad}'], base=base)
                self.assertEqual(run.returncode, 1, bad)
                self.assertIn('bad instance dir', run.stderr, bad)
            self.assertTrue(keep.exists())
            run = self._hook(tmp, {}, tmp, args=[f'{base.as_posix()}/1'], base=base)
            self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_two_instances_sweep_only_their_own_temp(self):
        # #2084: every instance runs as `runner`; one job's sweep must never delete a concurrent job's files.
        with tempfile.TemporaryDirectory() as tmp:
            def instance(n, *tmps):
                inst = Path(tmp) / str(n)
                for sub in ('_work/_temp', '_home', '_tmp'):
                    (inst / sub).mkdir(parents=True, exist_ok=True)
                for t in tmps:
                    t.mkdir(exist_ok=True)
                start = self._hook(tmp, {}, tmp, tmps=tmps, args=[inst.as_posix()])   # ExecStartPre marks its temp
                self.assertEqual(start.returncode, 0, start.stderr)
                for t in (*tmps, inst / '_tmp'):
                    (t / f'job{n}.dat').write_text('in use')
                return inst

            private = [(Path(tmp) / f'p{n}', Path(tmp) / f'pv{n}') for n in (1, 2)]   # PrivateTmp: one per unit
            one, two = instance(1, *private[0]), instance(2, *private[1])
            run = self._hook(tmp, {'DESK_PC_RUNNER_DIR': one.as_posix()}, tmp, tmps=private[0])
            self.assertEqual(run.returncode, 0, run.stderr)
            for t in private[0]:
                self.assertFalse((t / 'job1.dat').exists())
                self.assertTrue((t / '.desk-pc-runner-1').exists())
            self.assertFalse((one / '_tmp' / 'job1.dat').exists())
            for t in (*private[1], two / '_tmp'):
                self.assertTrue((t / 'job2.dat').exists())

            shared = (Path(tmp) / 'shared', Path(tmp) / 'shared-var')   # no PrivateTmp: the sweep must stand back
            three, four = instance(3, *shared), instance(4, *shared)
            run = self._hook(tmp, {'DESK_PC_RUNNER_DIR': three.as_posix()}, tmp, tmps=shared)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn('not private to instance 3', run.stderr)
            for t in shared:
                self.assertTrue((t / 'job3.dat').exists())
                self.assertTrue((t / 'job4.dat').exists())
            self.assertFalse((three / '_tmp' / 'job3.dat').exists())
            self.assertTrue((four / '_tmp' / 'job4.dat').exists())

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_runners_together_start_no_more_workers_than_wsl_has_threads(self):
        # tests/parallel.py's default reads all of WSL's threads and free memory, not the slice: each runner gets its share.
        unit = self.TEXT.split('cat > "$UNIT" <<EOF\n', 1)[1].split('\nEOF\n', 1)[0]
        self.assertIn('Environment=CI_WORKERS=$workers\n', unit)
        body = self.TEXT.split('  local workers by_memory\n', 1)[1].split('  cat > "$UNIT"', 1)[0]
        for threads, runners, memory, want in ((16, 3, '10G', 5), (32, 3, '10G', 10), (16, 8, '4G', 1),
                                               (16, 2, '2G', 3), (2, 3, '10G', 1)):
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / 'nproc').write_text(f'#!/bin/sh\necho {threads}\n')
                (Path(d) / 'nproc').chmod(0o755)
                script = f'f() {{\n  local workers by_memory\n{body}  echo "$workers"\n}}\nf\n'
                out = subprocess.run([BASH, '-euc', script], capture_output=True, text=True, check=True,
                                     env={'PATH': f'{d}:/usr/bin:/bin', 'PC_RUNNERS': str(runners),
                                          'PC_RUNNERS_MEMORY': memory}).stdout.strip()
                self.assertEqual(int(out), want, (threads, runners, memory))
                self.assertLessEqual(int(out) * runners, max(threads, runners))

    def test_each_instance_gets_its_own_tmpdir(self):
        unit = self.TEXT.split('cat > "$UNIT" <<EOF\n', 1)[1].split('\nEOF\n', 1)[0]
        self.assertIn('Environment=TMPDIR=$BASE/%i/_tmp\n', unit)
        self.assertIn('install -d -m 0700 -o runner -g runner "$dir/_tmp"', self.TEXT)

    def _hook(self, tmp, env_extra, cwd, tmps=None, args=(), base=None):
        """Runs the cleaner the way the runner runs a job-completed hook: `bash -e`, inside the checkout (or as the
        unit's start with `args`). Its instance base and its /tmp and /var/tmp point into `tmp`, never at the host's
        real directories, and it sweeps files of the user running the test instead of `runner`."""
        clean = self.TEXT.split("cat > \"$CLEAN\" <<'EOF'\n", 1)[1].split('\nEOF\n', 1)[0]
        if tmps is None:
            tmps = [Path(tmp) / 'scratch']
            tmps[0].mkdir(exist_ok=True)
        clean = (clean.replace('base=/var/lib/desk-pc-runner', f'base={Path(base or tmp).as_posix()}')
                 .replace("tmps='/tmp /var/tmp'", "tmps='" + ' '.join(Path(t).as_posix() for t in tmps) + "'")
                 .replace('user=runner', 'user=$(id -un)'))
        hook = Path(tmp) / 'clean.sh'
        hook.write_text(clean)
        env = dict(bash_env(), **env_extra)
        return subprocess.run([BASH, '-e', str(hook), *args], env=env, cwd=cwd, capture_output=True, text=True)

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_job_hook_never_fails_a_passed_job(self):
        # PR #2067 run 42697925309: the lab suite passed on desk-pc-2, then a find in the hook failed under the
        # runner's `bash -e` (errors went to /dev/null) and the job ended red with exit code 1.
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / '2'
            repo = inst / '_work' / 'desk' / 'desk'
            repo.mkdir(parents=True)
            (inst / '_work' / '_temp').mkdir()
            fake = Path(tmp) / 'bin'
            fake.mkdir()
            (fake / 'find').write_text('#!/bin/sh\necho "find: cannot delete" >&2\nexit 1\n')
            (fake / 'find').chmod(0o755)
            env = {'DESK_PC_RUNNER_DIR': inst.as_posix(), 'PATH': f'{fake.as_posix()}:{bash_env()["PATH"]}'}
            run = self._hook(tmp, env, repo)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("desk-pc-runner-clean: 'find", run.stderr)
            run = self._hook(tmp, {'DESK_PC_RUNNER_DIR': '/nowhere', 'RUNNER_WORKSPACE': ''}, tmp)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn('bad instance dir', run.stderr)

    @unittest.skipIf(BASH is None, 'needs bash')
    def test_the_job_hook_wipes_the_checkout_but_keeps_the_runner_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / '3'
            repo = inst / '_work' / 'desk' / 'desk'
            repo.mkdir(parents=True)
            (inst / '_work' / '_temp').mkdir()
            (inst / '_home').mkdir()
            (inst / '_home' / '.cache').mkdir()
            run = self._hook(tmp, {'DESK_PC_RUNNER_DIR': inst.as_posix()}, repo)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse((inst / '_work' / 'desk').exists())
            self.assertTrue((inst / '_work' / '_temp').exists())
            self.assertFalse((inst / '_home' / '.cache').exists())

    @unittest.skipIf(BASH is None or not hasattr(os, 'geteuid') or os.geteuid() == 0,
                     'needs bash and a non-root POSIX user (root ignores the mode)')
    def test_the_job_hook_removes_trees_a_job_left_unreadable(self):
        # #2118: tests/explore/test_explore_roster.py chmodded its temp trees to 0o200; as `runner` the hook's rm -rf could not
        # list them, logged a Permission denied per entry and left 440 trees in desk-pc-1's _tmp.
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / '1'
            repo = inst / '_work' / 'desk' / 'desk'
            repo.mkdir(parents=True)
            (inst / '_home').mkdir()
            scratch = Path(tmp) / 'scratch'
            locked = [inst / '_tmp' / 'tmpa' / 'experiments', scratch / 'tmpb' / 'results', repo / 'deep']
            for d in locked:
                (d / 'inner').mkdir(parents=True)
                (d / 'inner' / 'f').write_text('x')
                d.chmod(0o200)
                d.parent.chmod(0o200)
            self.addCleanup(subprocess.run, ['chmod', '-R', 'u+rwx', tmp])
            (scratch / '.desk-pc-runner-1').touch()
            run = self._hook(tmp, {'DESK_PC_RUNNER_DIR': inst.as_posix()}, tmp, tmps=[scratch])
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertNotIn('Permission denied', run.stderr)
            self.assertEqual(list((inst / '_tmp').iterdir()), [])
            self.assertFalse((inst / '_work' / 'desk').exists())
            self.assertEqual([e.name for e in scratch.iterdir()], ['.desk-pc-runner-1'])


class KeepAliveAndWeeklyRefresh(unittest.TestCase):
    TEXT = PS1.read_text(encoding='utf-8')

    def test_the_keep_alive_routes_nothing(self):
        # #3478: no heartbeat variable and no memory guard: every PR job runs on `pc`, with nothing to route.
        self.assertNotIn('gh variable', self.TEXT)
        self.assertNotIn('CI_PC_', self.TEXT)
        self.assertNotIn('ci_route_guard', self.TEXT)
        self.assertIn("$_.status -eq 'online' -and ($_.labels.name -contains 'pc')", self.TEXT)
        self.assertIn('[int]$Every = 60', self.TEXT)

    def test_a_weekly_task_refreshes_the_runners_only_while_none_is_busy(self):
        self.assertIn("New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '04:00'", self.TEXT)
        self.assertIn('"$run -Refresh"', self.TEXT)
        self.assertIn("$_.busy -and ($_.labels.name -contains 'pc')", self.TEXT)
        self.assertIn('if ($LASTEXITCODE -eq 0 -and $busy -eq 0)', self.TEXT)
        # The token is piped straight into the installed root-owned copy, never a branch of the owner's checkout or argv.
        self.assertIn('--jq .token |\n                & wsl.exe -d $Distro -u root -- bash '
                      '/usr/local/sbin/desk-pc-runner.sh refresh', self.TEXT)
        self.assertNotRegex(self.TEXT, r'\$\w*[Tt]oken\w*\s*=')
        self.assertIn('Unregister-ScheduledTask -TaskName $refreshTask', self.TEXT)

    def test_refresh_never_cuts_a_job_short_and_starts_from_fresh_folders(self):
        sh = SCRIPT.read_text(encoding='utf-8')
        fn = re.search(r"^cmd_refresh\(\) \{.*?^\}\n", sh, re.M | re.S).group(0)
        busy, stop, wipe, install = (fn.index(s) for s in (
            'pgrep -f "^$dir/bin/Runner.Worker"', 'systemctl stop', 'rm -rf "${BASE:?}"/[0-9]*', 'cmd_install "$token"'))
        self.assertLess(busy, stop)
        self.assertLess(stop, wipe)
        self.assertLess(wipe, install)
        self.assertIn('exit 3', fn[busy:stop])
        self.assertIn('token=$(read_token)', fn)
        self.assertIn('local token=${1:-} n dir', sh)                  # install takes refresh's token, no second read
        self.assertIn('SELF=/usr/local/sbin/desk-pc-runner.sh', sh)
        self.assertIn('install -m 0755 -o root -g root "${BASH_SOURCE[0]}" "$SELF"', sh)
        self.assertIn('refresh) cmd_refresh ;;', sh)

    def test_keeps_wsl_up_from_a_logon_task(self):
        self.assertIn("'sleep', 'infinity'", self.TEXT)
        self.assertIn('New-ScheduledTaskTrigger -AtLogOn', self.TEXT)
        self.assertIn('-WindowStyle Hidden', self.TEXT)

    def test_a_killed_heartbeat_is_started_again_within_five_minutes(self):
        # #2549: restart-on-failure ignores a loop killed while running (0xC000013A); a repeating trigger with
        # IgnoreNew starts it again and never runs two heartbeats at once.
        self.assertIn('New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)',
                      self.TEXT)
        self.assertNotIn('-RepetitionDuration', self.TEXT)                 # omitted = repeats indefinitely
        self.assertIn('-MultipleInstances IgnoreNew', self.TEXT)
        self.assertIn('-Trigger $triggers -Settings $settings', self.TEXT)
        doc = ' '.join((HERE.parents[1] / 'docs' / 'operations' / 'local-pc.md').read_text(encoding='utf-8').split())
        self.assertIn('back within 5 minutes', doc)


if __name__ == '__main__':
    unittest.main()
