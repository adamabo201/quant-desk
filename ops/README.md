# ops
> Purpose: the scripts and jobs that ship, gate, deploy and watch the desk, and the ops suite that tests them.
> Owner: devops-engineer · Last reviewed: 2026-11-13

Reorg phases O1 to O4 sorted the flat folder into `tests/`, `pc/`, `gcp/` and `github/` beside the release control
plane ([ops plan][plan]; O4 retired the GCP-trial `gcp_deploy.sh`); the "Moves to" column says where the rest goes.

## What's here
| Entry | What | Moves to |
|---|---|---|
| `review_gates.py`, `release.sh`, `changelog.py`, `release_notes.py`, `python_version.sh`, `verdict.sh`, `live_smoke.sh` | the release and review-gate control plane | stays |
| [`jobs/`](jobs/) | scheduled jobs shipped in the image: brief, ideas, forecaster, analyst, control tower, the hourly production alerts (`alerts.py`); the read-only reviews `job_review.py` and `ideas_review.py` | stays |
| [`diagrams/`](diagrams/) | `architecture.py`, the icon diagram's source | stays |
| [`tests/`](tests/) | the ops suite, its helpers (`gitquiet.py`, `bash_env.py`) and `fixtures/` | stays |
| [`pc/`](pc/) | the owner's PC: the research and idea loops (`pc_loop.*`, `research_local.sh`, `trials_guard.py`), the CI runner (`pc_runner.*`), setup (`wsl_setup.sh`, `local_env.ps1`, `local_watch.ps1`), `alpaca.py` and `drill_kill_switch.py` | stays |
| [`gcp/`](gcp/) | `cd.sh` (the production deploy), `infra.sh` and `tf_guard.py` (terraform apply and its guard), `terraform_identity.py` (`desk-terraform`'s project roles, owner-run), `secret_versions.py` (disables superseded secret versions, owner-run) | stays |
| [`github/`](github/) | GitHub settings as code (`labels.sh`, `rulesets.sh`, `settings.sh`), the `gh` REST adapter (`ghrest/`) and repo automation (`gate_sweep.py`, `issue_closure.py`, `prune_branches.py`, `prune_stale_branches.sh`, `review_target.py`, `wiki.py`, `batch.sh`, `image_check.py`), the registry check (`agent_registry.py`) and the Actions minutes report (`actions_minutes.py`) | stays |
| `dora.py`, `gcp_restore_drill.sh`, `repo_standards.py` | delivery metrics, the restore drill, the repository-standard check | no home planned yet |
| `repo_move.py`, [`repo_moves/`](repo_moves/) | the reorg move tool and its per-phase maps | deleted in C15 |

## How to run and test
The ops suite: [`CLAUDE.md`](../CLAUDE.md) "Run, test, deploy". One module:
`python3 -m unittest ops.tests.test_repo_standards`. Each script's usage is in its header comment.

## Diagram
The delivery and PC-loop diagrams in the [architecture overview][diagrams] show which workflow or task runs each
script.

## See also
- Operations: the runbooks these scripts serve.
- How we ship: the path from a PR through `release.sh` to production.
- Repository reorganization: the phase order O1 to O4 runs in.

[plan]: https://github.com/example-owner/polymarket-research-desk/issues/2231
[diagrams]: ../docs/architecture/overview.md#diagrams
