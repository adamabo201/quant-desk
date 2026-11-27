# terraform/envs/prod
> Purpose: the production root: the desk VM, its data disk and snapshots, its secrets and the backups bucket.
> Owner: devops-engineer · Last reviewed: 2026-11-13

Empty skeleton (reorg phase T1), state prefix `envs/prod`. Phase T4 imports the production rows of the
address map. Any change here waits for the owner's approval in `infra.yml`
(`ops/gcp/tf_guard.py --root prod`); only a "No changes" plan runs alone.

## What's here
| Entry | What |
|---|---|
| [`versions.tf`](versions.tf) | Terraform and provider pins; backend prefix `envs/prod` |
| [`providers.tf`](providers.tf) | the Google provider |
| [`variables.tf`](variables.tf) | `project_id`, `region` |
| [`outputs.tf`](outputs.tf) | none yet (`prod_url`, `prod_ip` arrive in T4) |
| `prod.tfvars` | this root's values, a subset of `production.tfvars` |
| [`.terraform.lock.hcl`](.terraform.lock.hcl) | the provider hashes, the same as the flat root's |

## How to run and test
`terraform -chdir=terraform/envs/prod init -backend=false && terraform -chdir=terraform/envs/prod validate`.

## See also
- [terraform][tf]: every root and the offline checks.
- GCP operations: the production VM, deploy and rollback.

[tf]: ../../README.md
