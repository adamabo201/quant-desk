#!/usr/bin/env bash
# Full restore drill (docs/operations/backup-restore.md "Full restore drill", #2249): times a whole recovery from the real backups and prints
# RPO and RTO per source. Owner-run from a checkout on his PC (WSL), with his own gcloud login:
#
#   BACKUP_GCS_BUCKET=<project>-desk-backups BACKUP_GCS_TOKEN=$(gcloud auth print-access-token) \
#     bash ops/gcp_restore_drill.sh [--no-snapshot] [--keep]
#
# Phases, each one TSV line (phase, start_utc, seconds, note) in $TMPDIR/desk-restore-drill-<UTC>.tsv:
#   list            the daily and hourly archives in the backup target
#   restore_daily   the newest daily archive -> a scratch directory (download, verify, unpack, fence)
#   restore_hourly  the newest hourly decision-record archive -> the scratch directory
#   overlay         that hourly laid over the restored daily with --force, as the recovery does (backup-restore.md
#                   "Zone or disk loss" step 4), when it is newer than the daily
#   coherence       the merged volume: every database intact, the fence restored and naming the last archive laid,
#                   every pending order's split record present (lab.core.backup.split_coherence)
#   serve           a local terminal on the merged volume, paused and staged, until /healthz answers
#   fence           `python3 -m lab fence status` on the restored journal: it must be fenced
#   snapshot        a scratch disk from the newest data-disk snapshot, timed to READY, then deleted
#
# Read-only on production, by construction (each guard is tested in ops/tests/test_gcp_restore_drill.py):
#   * it refuses to run on the production VM (hostname desk-prod, /mnt/disks/desk, or the volume mounted at its path);
#   * lab.core.backup is called only as `list` and `restore --to <scratch>`: never `run`, so the bucket is never written;
#   * gcloud is called only as `compute snapshots list` and `compute disks create|describe|delete desk-drill-scratch`:
#     no other disk, no VM, no bucket; the scratch disk is deleted by an EXIT trap, on success and on failure;
#   * the local service and the fence check run with a scrubbed environment (env -i: no key, no token) with
#     DESK_ENV=dev (127.0.0.1 only, no scheduler), DESK_PAUSE=1, STAGING=1 and LAB_BACKUP=0, on the scratch copy only.
# Nothing prints a token, the bucket name or a snapshot name. Test hooks: DRILL_TARGET=dir:<path> (a local target),
# DRILL_GCLOUD (the gcloud binary), DRILL_PYTHON (the interpreter), DRILL_PORT, DRILL_SERVICE (the service script,
# default terminal/service.py; it still runs under the scrubbed environment), DRILL_PROD_MARKERS (more paths that
# mean "this is production"; they add to the built-in ones, never replace them).
set -euo pipefail

readonly DISK=desk-drill-scratch          # the only disk this script may create, describe or delete
readonly SOURCE_DISK=desk-prod-data       # terraform/prod_vm.tf google_compute_disk.prod_data
readonly ZONE=europe-west4-a              # terraform/prod_vm.tf local.prod_zone
readonly PROD_HOST=desk-prod
readonly PROD_PATHS=/mnt/disks/desk                 # the VM's data disk mount (terraform/prod_vm.cloud-init.yaml)
readonly PROD_MOUNT=/app/outputs/trading-desk/data   # the container's volume; a plain directory on a PC is no marker
readonly SERVE_TIMEOUT=300
readonly READY_TIMEOUT=900

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PY=${DRILL_PYTHON:-python3}
# env -i keeps the interpreter's shared-library path: a toolcache Python (the CI runner's) needs LD_LIBRARY_PATH to
# load libpython (#2552). It is a library path, not a credential.
LIBPATH=()
[[ -z "${LD_LIBRARY_PATH:-}" ]] || LIBPATH=(LD_LIBRARY_PATH="$LD_LIBRARY_PATH")
GCLOUD=${DRILL_GCLOUD:-gcloud}
PORT=${DRILL_PORT:-8099}
SERVICE=${DRILL_SERVICE:-terminal/service.py}
SCRATCH=''
TSV=''
SERVICE_PID=''
DISK_TRIED=0
KEEP=0
SNAPSHOT=1
START=''
DAILY_CREATED=''
DAILY_KEY=''
HOURLY_CREATED=''
HOURLY_KEY=''
OVERLAY_KEY=''

die() { echo "restore-drill: $*" >&2; exit 2; }
now_s() { date -u +%s.%N; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
since() { awk -v a="$1" -v b="$(now_s)" 'BEGIN { printf "%.2f", b - a }'; }
row() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$TSV"; }
json_get() { "$PY" -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1]))' "$1"; }

# Guard 1: never on the production VM.
refuse_production() {
  local host markers path
  host=$(hostname 2>/dev/null || true)
  [[ "$host" != "$PROD_HOST" ]] || die "refusing to run on the production VM ($PROD_HOST)"
  if [[ -r /proc/mounts ]] && awk -v m="$PROD_MOUNT" '$2 == m { found = 1 } END { exit !found }' /proc/mounts; then
    die "refusing to run where production's volume is mounted ($PROD_MOUNT)"
  fi
  markers="$PROD_PATHS${DRILL_PROD_MARKERS:+:$DRILL_PROD_MARKERS}"
  IFS=':' read -r -a paths <<< "$markers"
  for path in "${paths[@]}"; do
    [[ -z "$path" || ! -e "$path" ]] || die "refusing to run where production's volume is ($path exists)"
  done
}

# Guard 2: lab.core.backup read-only: `list`, or `restore` into the scratch directory. The bucket variables reach it and
# nothing else does.
backup_ro() {
  case "${1:-}" in
    list) ;;
    restore)
      local to=''
      local -a args=("$@")
      for ((i = 0; i < ${#args[@]}; i++)); do [[ "${args[$i]}" != --to ]] || to=${args[$((i + 1))]:-}; done
      [[ -n "$SCRATCH" && "$to" == "$SCRATCH"/* && "$to" != *..* ]] || die "lab.core.backup restore only into the scratch directory"
      ;;
    *) die "lab.core.backup ${1:-} refused: the drill only lists and restores (never writes the bucket)" ;;
  esac
  local -a target=()
  [[ -z "${DRILL_TARGET:-}" ]] || target=(--target "$DRILL_TARGET")
  (cd "$ROOT" && env -i "${LIBPATH[@]}" PATH="$PATH" HOME="${HOME:-/tmp}" BACKUP_GCS_BUCKET="${BACKUP_GCS_BUCKET:-}" \
    BACKUP_GCS_TOKEN="${BACKUP_GCS_TOKEN:-}" "$PY" -m lab.core.backup "${target[@]}" "$@")
}

# Guard 3: gcloud allowlist. Only the snapshot listing and the one scratch disk; anything else is refused unrun.
gcloud_ro() {
  case "${1:-} ${2:-} ${3:-}" in
    "compute snapshots list") ;;
    "compute disks create" | "compute disks describe" | "compute disks delete")
      [[ "${4:-}" == "$DISK" ]] || die "gcloud $1 $2 $3 refused: only the scratch disk $DISK" ;;
    *) die "gcloud ${1:-} ${2:-} ${3:-} refused: the drill only lists snapshots and makes one scratch disk" ;;
  esac
  "$GCLOUD" "$@"
}

# Guard 4: a scrubbed environment for anything that loads the desk on restored data: no key or token passes env -i.
SCRUB=()
scrubbed() { (cd "$ROOT" && exec "${SCRUB[@]}" "$@"); }

cleanup() {
  local code=$?
  if [[ -n "$SERVICE_PID" ]]; then kill "$SERVICE_PID" 2>/dev/null || true; wait "$SERVICE_PID" 2>/dev/null || true; fi
  if [[ "$DISK_TRIED" == 1 ]]; then
    if gcloud_ro compute disks delete "$DISK" --zone="$ZONE" --quiet >/dev/null 2>&1; then
      DISK_TRIED=0
    elif gcloud_ro compute disks describe "$DISK" --zone="$ZONE" --format='value(status)' >/dev/null 2>&1; then
      echo "restore-drill: the scratch disk is still there; delete it: gcloud compute disks delete $DISK --zone=$ZONE" >&2
      code=1
    fi
  fi
  if [[ -n "$SCRATCH" && "$KEEP" != 1 && "$SCRATCH" == */desk-restore-drill.* ]]; then rm -rf "$SCRATCH"; fi
  exit "$code"
}

drill_init() {
  refuse_production
  [[ -n "${DRILL_TARGET:-}" || -n "${BACKUP_GCS_BUCKET:-}" ]] || die "set BACKUP_GCS_BUCKET (and BACKUP_GCS_TOKEN)"
  local tmp=${TMPDIR:-/tmp}
  SCRATCH=$(mktemp -d "$tmp/desk-restore-drill.XXXXXX")
  mkdir -p "$SCRATCH/home" "$SCRATCH/cache"
  SCRUB=(env -i "${LIBPATH[@]}" PATH="$PATH" HOME="$SCRATCH/home" DESK_ENV=dev DESK_PAUSE=1 STAGING=1 LAB_BACKUP=0
    DESK_DATA_DIR="$SCRATCH/volume" LAB_LIVE_DIR="$SCRATCH/volume/lab-live" LAB_CACHE="$SCRATCH/cache" PORT="$PORT")
  TSV="$tmp/desk-restore-drill-$(date -u +%Y%m%dT%H%M%SZ).tsv"
  printf 'phase\tstart_utc\tseconds\tnote\n' > "$TSV"
  START=$(now_s)
  trap cleanup EXIT
  trap 'exit 130' INT TERM
}

age_s() {  # seconds from an ISO time to the drill's start: the data a loss at that moment would cost
  "$PY" -c 'import sys, datetime as dt; t = dt.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
print(round(float(sys.argv[2]) - t.timestamp()))' "$1" "$START"
}

phase_list() {
  local at t0 daily hourly
  at=$(utc); t0=$(now_s)
  daily=$(backup_ro list)
  hourly=$(backup_ro list --hourly)
  DAILY_ARCHIVE_BYTES=$(printf '%s' "$daily" | "$PY" -c 'import json, sys; d = json.load(sys.stdin); print(d[-1]["bytes"] if d else 0)')
  row list "$at" "$(since "$t0")" "dailies=$(printf '%s' "$daily" | "$PY" -c 'import json, sys; print(len(json.load(sys.stdin)))');hourlies=$(printf '%s' "$hourly" | "$PY" -c 'import json, sys; print(len(json.load(sys.stdin)))')"
}

phase_restore() {  # $1 phase name, $2 directory under SCRATCH, $3.. extra lab.core.backup restore arguments
  local name=$1 dir=$2 at t0 out secs created bytes
  shift 2
  at=$(utc); t0=$(now_s)
  out=$(backup_ro restore "$@" --to "$SCRATCH/$dir")
  secs=$(since "$t0")
  created=$(printf '%s' "$out" | json_get created_at)
  bytes=$(printf '%s' "$out" | json_get bytes)
  row "$name" "$at" "$secs" "created_at=$created;rpo_s=$(age_s "$created");bytes=$bytes;files=$(printf '%s' "$out" | json_get files)"
  if [[ "$name" == restore_daily ]]; then DAILY_CREATED=$created; DAILY_KEY=$(printf '%s' "$out" | json_get key)
  else HOURLY_CREATED=$created; HOURLY_KEY=$(printf '%s' "$out" | json_get key); fi
}

phase_overlay() {  # the documented recovery ("Zone or disk loss" step 4): the newest hourly over the daily, --force
  local at t0 key
  at=$(utc)
  if [[ ! "$HOURLY_CREATED" > "$DAILY_CREATED" ]]; then OVERLAY_KEY=''; row overlay "$at" 0 "skipped=hourly_not_newer"; return; fi
  t0=$(now_s)
  key=$(backup_ro restore --key "$HOURLY_KEY" --force --to "$SCRATCH/volume" | json_get key)
  [[ "$key" == "$HOURLY_KEY" ]] || die "the overlay restored $key, not the hourly $HOURLY_KEY"
  OVERLAY_KEY=$key
  row overlay "$at" "$(since "$t0")" "overlaid=true"
}

phase_coherence() {  # the merged volume: databases intact, the fence names the last archive laid, the split pair whole
  local at t0 note
  at=$(utc); t0=$(now_s)
  note=$(scrubbed "$PY" - "$SCRATCH/volume" "${OVERLAY_KEY:-$DAILY_KEY}" <<'PY'
import json, sys
from pathlib import Path
from lab.core import backup
to, key = Path(sys.argv[1]), sys.argv[2]
s = backup.summarize(to)
fence = json.loads((to / backup.FENCE).read_text())
bad = sorted(n for n, d in s['databases'].items() if d['integrity'] != 'ok')
splits = s.get('splits') or {}
problems = ([f'integrity failed: {",".join(bad)}'] if bad else []) \
    + ([] if fence.get('status') == 'restored' and (fence.get('backup') or {}).get('key') == key
       else [f'fence {fence.get("status")} for another archive']) \
    + ([f'{splits["missing"]} pending orders without their split record'] if splits.get('missing') else []) \
    + ([] if s.get('state_keys') is not None else ['no state.json'])
if problems:
    sys.exit('; '.join(problems))
print(f'databases_ok={len(s["databases"])};fence=restored;pending={splits.get("pending", 0)};missing=0')
PY
) || die "the restored volume is not coherent"
  row coherence "$at" "$(since "$t0")" "$note"
}

phase_serve() {
  local at t0 deadline
  at=$(utc); t0=$(now_s)
  (cd "$ROOT" && exec "${SCRUB[@]}" "$PY" "$SERVICE") > "$SCRATCH/service.log" 2>&1 &
  SERVICE_PID=$!
  deadline=$((SECONDS + SERVE_TIMEOUT))
  until scrubbed "$PY" -c 'import json, sys, urllib.request
h = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/healthz", timeout=2))
sys.exit(0 if h.get("paused") is True and h.get("orders") == "skipped: staging"
         and (h.get("restore_fence") or {}).get("fenced") is True else 1)' "$PORT" 2>/dev/null; do
    kill -0 "$SERVICE_PID" 2>/dev/null || { tail -n 20 "$SCRATCH/service.log" >&2; die "the local service exited"; }
    ((SECONDS < deadline)) || { tail -n 20 "$SCRATCH/service.log" >&2
      die "the local service did not answer paused and staged within ${SERVE_TIMEOUT}s"; }
    sleep 1
  done
  row serve "$at" "$(since "$t0")" "paused=true;staging=true;healthz_fenced=true"
  kill "$SERVICE_PID"; wait "$SERVICE_PID" 2>/dev/null || true
  SERVICE_PID=''
}

phase_fence() {
  local at t0 fenced
  at=$(utc); t0=$(now_s)
  fenced=$(scrubbed "$PY" -m lab fence status --dir "$SCRATCH/volume/lab-live" | json_get fenced)
  [[ "$fenced" == True ]] || die "the restored journal is not fenced (fenced=$fenced)"
  row fence "$at" "$(since "$t0")" "fenced=true"
}

phase_snapshot() {
  local at t0 line name created status deadline secs
  at=$(utc)
  if [[ "$SNAPSHOT" != 1 ]]; then row snapshot "$at" 0 "skipped=--no-snapshot"; return; fi
  line=$(gcloud_ro compute snapshots list --filter="sourceDisk~$SOURCE_DISK" --sort-by=~creationTimestamp --limit=1 \
    --format='value(name,creationTimestamp)')
  read -r name created <<< "$line"
  [[ -n "$name" && -n "$created" ]] || die "no snapshot of $SOURCE_DISK found"
  t0=$(now_s)
  DISK_TRIED=1
  gcloud_ro compute disks create "$DISK" --source-snapshot="$name" --zone="$ZONE" --type=pd-balanced --quiet >/dev/null
  deadline=$((SECONDS + READY_TIMEOUT))
  while :; do
    status=$(gcloud_ro compute disks describe "$DISK" --zone="$ZONE" --format='value(status)')
    [[ "$status" != READY ]] || break
    ((SECONDS < deadline)) || die "the scratch disk was not READY within ${READY_TIMEOUT}s"
    sleep 2
  done
  secs=$(since "$t0")
  gcloud_ro compute disks delete "$DISK" --zone="$ZONE" --quiet >/dev/null
  DISK_TRIED=0
  row snapshot "$at" "$secs" "created_at=$created;rpo_s=$(age_s "$created");disk_deleted=true"
}

summary() {
  "$PY" - "$TSV" "$DAILY_ARCHIVE_BYTES" <<'PY'
import csv, sys
rows = {r['phase']: r for r in csv.DictReader(open(sys.argv[1], encoding='utf-8'), delimiter='\t')}
note = lambda p: dict(kv.split('=', 1) for kv in rows[p]['note'].split(';') if '=' in kv)
secs = lambda p: float(rows[p]['seconds'])
hours = lambda s: f'{int(s) / 3600:.1f} h'
daily, hourly = note('restore_daily'), note('restore_hourly')
rate = int(sys.argv[2]) / secs('restore_daily') if secs('restore_daily') else 0.0
upload = int(daily['bytes']) / rate if rate else 0.0
snap = note('snapshot')
lines = [('RPO daily archive', hours(daily['rpo_s'])), ('RPO hourly archive', hours(hourly['rpo_s'])),
         ('RPO data-disk snapshot', hours(snap['rpo_s']) if 'rpo_s' in snap else 'skipped'),
         ('RTO daily: download, verify, unpack', f"{secs('restore_daily'):.1f} s ({rate / 1e6:.2f} MB/s archive)"),
         ('RTO hourly: download, verify, unpack', f"{secs('restore_hourly'):.1f} s"),
         ('RTO serve (paused, staged, fenced)', f"{secs('serve'):.1f} s"),
         ('RTO snapshot to READY disk', f"{secs('snapshot'):.1f} s" if 'rpo_s' in snap else 'skipped'),
         ('RTO upload to the volume (estimated)', f'{upload:.1f} s ({int(daily["bytes"]) / 1e6:.1f} MB restored)'),
         ('RTO total, archive path (estimated)',
          f"{secs('restore_daily') + secs('restore_hourly') + secs('serve') + upload:.1f} s"),
         ('hourly newer than daily', 'yes' if hourly['created_at'] > daily['created_at'] else 'no'),
         ('hourly laid over the daily', 'yes' if note('overlay').get('overlaid') == 'true' else 'no'),
         ('merged volume coherent', rows['coherence']['note'])]
print('| measure | value |\n|---|---|')
for k, v in lines:
    print(f'| {k} | {v} |')
PY
  echo "phases: $TSV"
}

main() {
  while (($#)); do
    case "$1" in
      --keep) KEEP=1 ;;
      --no-snapshot) SNAPSHOT=0 ;;
      -h | --help) sed -n '2,7p' "${BASH_SOURCE[0]}"; exit 0 ;;
      *) die "unknown argument $1 (--keep, --no-snapshot)" ;;
    esac
    shift
  done
  drill_init
  phase_list
  phase_restore restore_daily volume
  phase_restore restore_hourly hourly --hourly
  phase_overlay
  phase_coherence
  phase_serve
  phase_fence
  phase_snapshot
  summary
  [[ "$KEEP" != 1 ]] || echo "kept: $SCRATCH"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
