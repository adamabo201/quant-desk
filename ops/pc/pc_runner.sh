#!/usr/bin/env bash
# The owner PC as the self-hosted GitHub Actions runner for every pull-request CI job (#2066, #3478,
# docs/operations/local-pc.md "CI runner"). Run as root inside WSL Ubuntu-24.04; idempotent, so a re-run repairs or upgrades.
#
#   install  registers PC_RUNNERS runners (1-8, default 3) named desk-pc-<n>, label `pc` only, all inside one slice
#            capped at PC_RUNNERS_MEMORY (default 10G); both are kept in $CONF, so refresh and a later install keep
#            them (a set variable wins). Reads a registration token from stdin when a runner still needs registering,
#            never from argv (more runners: put `env PC_RUNNERS=5` after `--`):
#              gh api -X POST repos/example-owner/polymarket-research-desk/actions/runners/registration-token --jq .token \
#                | wsl.exe -d Ubuntu-24.04 -u root -- bash /mnt/c/Users/owner/Documents/projects/polymarket-research-desk/ops/pc/pc_runner.sh install
#   refresh  re-registers every runner on a fresh instance folder, so a job that tampered with the runner's own files
#            does not outlive the week; refuses while a job runs. Reads a registration token from stdin. Run weekly
#            from the installed copy by ops/pc/pc_runner.ps1's refresh task: bash /usr/local/sbin/desk-pc-runner.sh refresh
#   status   the units and the sandbox check
#   remove   stops the units and unregisters them; reads a removal token from stdin (.../runners/remove-token)
#
# Least exposure: jobs run as the unprivileged user `runner` (no sudo, no login shell) in systemd units that hide
# /mnt (the Windows drives and every .exe; an empty tmpfs that holds only WSL's resolv.conf), /home, /root and the WSL
# interop sockets, so a job cannot read the owner's
# files or start a Windows program. Each instance has its own TMPDIR and a private /tmp and /var/tmp; the workspace,
# tool cache, caches and that instance's temp are wiped after every job and at every start. Only jobs with no secret and
# no write scope, only the read-only GITHUB_TOKEN, run on `pc` (ops/tests/test_pc_runner.py).
set -euo pipefail

REPO_URL=https://github.com/example-owner/polymarket-research-desk
RUNNER_VERSION=2.338.0
RUNNER_SHA256=af4b794c1bc41d73d40535e3fe092a39f9679cd8d965954c2aca25a05ca41d32
BASE=/var/lib/desk-pc-runner
PRISTINE=/opt/desk-pc-runner/$RUNNER_VERSION
CLEAN=/usr/local/libexec/desk-pc-runner-clean.sh   # the runner runs a job hook only if it ends in .sh
UNIT=/etc/systemd/system/desk-pc-runner@.service
SLICE=/etc/systemd/system/desk-pc-runner.slice
CONF=/etc/desk-pc-runner.conf   # PC_RUNNERS and PC_RUNNERS_MEMORY as install last set them
SELF=/usr/local/sbin/desk-pc-runner.sh   # root-owned copy the weekly refresh runs, never a branch of the owner's checkout
SAFE_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

die() { echo "pc_runner: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root (wsl.exe -d Ubuntu-24.04 -u root -- bash ops/pc/pc_runner.sh ...)"
conf() { [ ! -f "$CONF" ] || sed -n "s/^$1=//p" "$CONF" | tail -n 1; }   # read as text, never sourced
PC_RUNNERS=${PC_RUNNERS:-$(conf PC_RUNNERS)}
PC_RUNNERS=${PC_RUNNERS:-3}
PC_RUNNERS_MEMORY=${PC_RUNNERS_MEMORY:-$(conf PC_RUNNERS_MEMORY)}
PC_RUNNERS_MEMORY=${PC_RUNNERS_MEMORY:-10G}
case "$PC_RUNNERS" in [1-8]) ;; *) die "PC_RUNNERS must be 1-8" ;; esac
case "$PC_RUNNERS_MEMORY" in [1-9]G|[1-9][0-9]G) ;; *) die "PC_RUNNERS_MEMORY must be 1G-99G" ;; esac

read_token() {  # stdin, never echoed; empty when nothing was piped. Token characters only: a pipe from Windows
  local t=""    # PowerShell adds a BOM and CRLF, which GitHub refuses ("headers must contain only ASCII").
  if [ ! -t 0 ]; then IFS= read -r t || true; fi
  LC_ALL=C; printf '%s' "${t//[^A-Za-z0-9_.-]/}"
}

write_clean() {
  install -d -m 0755 "$(dirname "$CLEAN")"
  cat > "$CLEAN" <<'EOF'
#!/usr/bin/env bash
# Wipes one PC runner instance's job state: run by systemd before the runner starts (instance dir as $1) and by the
# runner after every job (ACTIONS_RUNNER_HOOK_JOB_COMPLETED). The runner calls a hook as `bash -e`, from inside the
# checkout, before it reaps the job's processes, so a find or rm can fail while they still write: each failed step is
# logged and the hook exits 0, because a cleanup must never fail a passed job; the wipe at the next start retries.
# The runner wipes _work/_temp itself when the next job starts.
set +e -u
cd / || exit 0
base=/var/lib/desk-pc-runner
tmps='/tmp /var/tmp'
user=runner
ws=${RUNNER_WORKSPACE:-}
dir=${1:-${DESK_PC_RUNNER_DIR:-${ws%/_work/*}}}
n=${dir#"$base"/}
[ "$dir" = "$base/$n" ] || n=
case "$n" in   # /var/lib/desk-pc-runner/<digits> and nothing else: no '..', no trailing path
  ''|*[!0-9]*) echo "desk-pc-runner-clean: bad instance dir '$dir'" >&2; [ "${1:-}" ] && exit 1; exit 0 ;;
esac
# Every instance runs as `runner`, so /tmp and /var/tmp are swept only while they are this unit's own (PrivateTmp):
# the start marks them, and a sweep that finds another instance's mark, or not its own, leaves them alone.
mark=.desk-pc-runner-$n
step() { "$@" || echo "desk-pc-runner-clean: '$1 ${2:-}' exited $?; the next start retries" >&2; }
own_tmp() {
  local t m
  for t in $tmps; do
    [ -e "$t/$mark" ] || return 1
    for m in "$t"/.desk-pc-runner-*; do [ "$m" = "$t/$mark" ] || return 1; done
  done
}
if [ "${1:-}" ]; then for t in $tmps; do step touch "$t/$mark"; done; fi
# A job can leave its own directories without read or search permission (#2118: a test chmodded its tree to 0200),
# which rm -rf, as the same user, cannot list. Give them back u+rwx first; `\;` runs before find descends.
unlock() { find "$@" -mindepth 1 -type d -user "$user" ! -perm -u=rwx -exec chmod u+rwx {} \; ; }
step unlock "$dir/_work" "$dir/_home" "$dir/_tmp"
step find "$dir/_work" -mindepth 1 -maxdepth 1 ! -name _temp -exec rm -rf {} +
[ "${1:-}" ] && step rm -rf "$dir/_work/_temp"
step find "$dir/_home" "$dir/_tmp" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
if own_tmp; then
  for t in $tmps; do step unlock "$t"; step find "$t" -mindepth 1 -maxdepth 1 -user "$user" ! -name "$mark" -exec rm -rf {} +; done
else
  echo "desk-pc-runner-clean: $tmps are not private to instance $n; left alone" >&2
fi
step find "$dir/_diag" -type f -mtime +7 -delete
exit 0
EOF
  chmod 0755 "$CLEAN"
}

write_unit() {
  # One cap for all runners together: over it the kernel ends a CI job instead of starving WSL (2026-11-10 crash).
  cat > "$SLICE" <<EOF
# All GitHub Actions runners desk-pc-<n>, written by ops/pc/pc_runner.sh: edit there, not here.
[Slice]
MemoryMax=$PC_RUNNERS_MEMORY
EOF
  printf 'PC_RUNNERS=%s\nPC_RUNNERS_MEMORY=%s\n' "$PC_RUNNERS" "$PC_RUNNERS_MEMORY" > "$CONF"
  # Each runner's test workers (tests/parallel.py reads CI_WORKERS): its share of WSL's threads and of the slice at
  # 300 MB a worker (parallel.WORKER_MB). Unset, parallel.default_workers() sizes every runner for the whole of WSL's
  # threads and free memory, so N runners at once start N times that inside the one slice.
  local workers by_memory
  workers=$(( $(nproc) / PC_RUNNERS ))
  by_memory=$(( ${PC_RUNNERS_MEMORY%G} * 1024 / PC_RUNNERS / 300 ))
  if [ "$by_memory" -lt "$workers" ]; then workers=$by_memory; fi
  if [ "$workers" -lt 1 ]; then workers=1; fi
  cat > "$UNIT" <<EOF
# GitHub Actions runner desk-pc-%i (label pc), written by ops/pc/pc_runner.sh: edit there, not here.
[Unit]
Description=GitHub Actions runner desk-pc-%i (label pc)
After=network-online.target
Wants=network-online.target

[Service]
Slice=desk-pc-runner.slice
User=runner
Group=runner
WorkingDirectory=$BASE/%i
Environment=HOME=$BASE/%i/_home
Environment=DESK_PC_RUNNER_DIR=$BASE/%i
Environment=TMPDIR=$BASE/%i/_tmp
Environment=CI_WORKERS=$workers
UnsetEnvironment=WSL_INTEROP WSLENV WSL_DISTRO_NAME
ExecStartPre=$CLEAN $BASE/%i
ExecStart=$BASE/%i/bin/runsvc.sh
KillMode=mixed
KillSignal=SIGTERM
TimeoutStopSec=5min
Restart=always
RestartSec=15
Nice=10
MemoryMax=8G
TasksMax=4096
NoNewPrivileges=yes
RestrictSUIDSGID=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$BASE/%i
TemporaryFileSystem=/mnt:ro
BindReadOnlyPaths=/mnt/wsl/resolv.conf
InaccessiblePaths=-/run/WSL
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes

[Install]
WantedBy=multi-user.target
EOF
}

install_pristine() {
  [ -x "$PRISTINE/config.sh" ] && return 0
  local tgz; tgz=$(mktemp)
  curl -fsSL -o "$tgz" "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
  echo "${RUNNER_SHA256}  $tgz" | sha256sum -c - >/dev/null || die "runner tarball checksum mismatch"
  install -d -m 0755 "$PRISTINE"
  tar -xzf "$tgz" --no-same-owner -C "$PRISTINE"
  rm -f "$tgz"
  "$PRISTINE/bin/installdependencies.sh" >/dev/null
}

cmd_install() {
  id runner >/dev/null 2>&1 || useradd --system --home-dir "$BASE" --no-create-home --shell /usr/sbin/nologin runner
  ! id -nG runner | grep -qwE 'sudo|adm|docker' || die "user runner must not be in sudo, adm or docker"
  install -d -m 0750 -o runner -g runner "$BASE"
  install_pristine
  write_clean
  write_unit
  [ "$(realpath "${BASH_SOURCE[0]}")" = "$SELF" ] || install -m 0755 -o root -g root "${BASH_SOURCE[0]}" "$SELF"
  systemctl daemon-reload
  local token=${1:-} n dir
  for n in $(seq 1 "$PC_RUNNERS"); do
    dir=$BASE/$n
    if [ ! -f "$dir/.runner" ]; then
      [ -n "$token" ] || token=$(read_token)
      [ -n "$token" ] || die "desk-pc-$n needs registering: pipe a registration token on stdin (see the header)"
      install -d -m 0750 -o runner -g runner "$dir"
      cp -a "$PRISTINE/." "$dir/"
      chown -R runner:runner "$dir"
      runuser -u runner -- env -i PATH="$SAFE_PATH" ACTIONS_RUNNER_INPUT_TOKEN="$token" HOME="$dir/_home" bash -c \
        "cd '$dir' && ./config.sh --unattended --replace --url '$REPO_URL' --name 'desk-pc-$n' --labels pc --no-default-labels --work _work" >/dev/null
    fi
    install -d -m 0750 -o runner -g runner "$dir/_home" "$dir/_work"
    install -d -m 0700 -o runner -g runner "$dir/_tmp"
    # WSL appends the Windows PATH (/mnt/c/...); a job gets the plain Linux one.
    printf '%s' "$SAFE_PATH" > "$dir/.path"
    printf 'ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s\nLANG=C.UTF-8\n' "$CLEAN" > "$dir/.env"
    chown runner:runner "$dir/.env" "$dir/.path"
    systemctl enable "desk-pc-runner@$n.service" >/dev/null 2>&1
    systemctl restart "desk-pc-runner@$n.service"   # applies a changed unit; re-run install while no job runs
  done
  token=""
  cmd_status
}

cmd_refresh() {
  local token n dir
  token=$(read_token)
  [ -n "$token" ] || die "pipe a registration token on stdin (.../actions/runners/registration-token)"
  for dir in "$BASE"/[0-9]*; do   # a job's worker runs from its instance folder; never cut one short
    [ -d "$dir" ] || continue
    if pgrep -f "^$dir/bin/Runner.Worker" >/dev/null; then echo "pc_runner: ${dir##*/} has a job; refresh later" >&2; exit 3; fi
  done
  for n in $(seq 1 8); do systemctl stop "desk-pc-runner@$n.service" >/dev/null 2>&1 || true; done
  rm -rf "${BASE:?}"/[0-9]*
  cmd_install "$token"   # --replace takes over each runner's name on a fresh folder
  token=""
}

cmd_status() {
  systemctl --no-pager --plain list-units 'desk-pc-runner@*' || true
  # The sandbox, checked inside the first unit's own mount namespace as the job user: what a job would see.
  local pid
  pid=$(systemctl show -p MainPID --value desk-pc-runner@1.service 2>/dev/null || echo 0)
  [ "${pid:-0}" != 0 ] || { echo "sandbox: desk-pc-runner@1 is not running"; return 1; }
  ! tr '\0' '\n' < "/proc/$pid/environ" | grep -q '^WSL_INTEROP=' || { echo "LEAK WSL_INTEROP"; return 1; }
  nsenter -t "$pid" -m -S "$(id -u runner)" -G "$(id -g runner)" -- bash -c \
    'rc=0; for p in /mnt/c /home/owner /root /run/WSL; do if ls "$p" >/dev/null 2>&1; then echo "LEAK $p"; rc=1; else echo "hidden $p"; fi; done
     getent hosts github.com >/dev/null && echo "dns ok" || { echo "dns FAILED"; rc=1; }; exit $rc'
}

cmd_remove() {
  local token n dir
  token=$(read_token)
  [ -n "$token" ] || die "pipe a removal token on stdin (.../actions/runners/remove-token)"
  for n in $(seq 1 8); do
    dir=$BASE/$n
    systemctl disable --now "desk-pc-runner@$n.service" >/dev/null 2>&1 || true
    if [ -f "$dir/.runner" ]; then
      runuser -u runner -- env ACTIONS_RUNNER_INPUT_TOKEN="$token" HOME="$dir/_home" bash -c "cd '$dir' && ./config.sh remove" >/dev/null || true
    fi
  done
  rm -rf "$BASE" "$UNIT" "$SLICE" "$CONF" "$CLEAN" "$SELF"
  systemctl daemon-reload
  userdel runner 2>/dev/null || true
  echo "pc_runner: removed"
}

case "${1:-}" in
  install) cmd_install ;;
  refresh) cmd_refresh ;;
  status) cmd_status ;;
  remove) cmd_remove ;;
  *) die "usage: pc_runner.sh install|refresh|status|remove" ;;
esac
