# terraform/global
> Purpose: the project-wide GCP root: APIs, image registry, identities, every project IAM binding, budget, monitoring, network, the state bucket.
> Owner: devops-engineer · Last reviewed: 2026-11-17

State prefix `global`. Reorg phase T3a imported these resources from the flat root (`imports.tf`; the flat root
forgets them in `../global_moved.tf`) and adopted the state bucket, which no state held before. Project IAM for
every identity, including the ones CI and production own, is here alone (plan amendment 2): those bindings
name the account's literal email. Any change here waits for the owner's approval in `infra.yml`
(`ops/gcp/tf_guard.py --root global`); a plan with no changes applies nothing and asks nothing.

## What's here
| Entry | What |
|---|---|
| [`versions.tf`](versions.tf) | Terraform and provider pins; backend prefix `global` in the state bucket |
| [`providers.tf`](providers.tf) | the Google provider, billing quota on the project for the budget API, no attribution label (imported) |
| [`variables.tf`](variables.tf) | inputs, with their descriptions |
| `global.tfvars` | this root's values, moved from `production.tfvars` |
| [`data.tf`](data.tf) | the project (its number names several accounts) |
| [`apis.tf`](apis.tf) | the enabled project APIs |
| [`artifact_registry.tf`](artifact_registry.tf) | the `desk` image registry |
| [`cloud_build.tf`](cloud_build.tf) | the build source bucket and what Cloud Build needs to build and push one image |
| [`deploy.tf`](deploy.tf) | keyless deploy from `main`: the GitHub identity pool and `desk-deployer` |
| [`infra_ci.tf`](infra_ci.tf) | `desk-terraform`, the identity `infra.yml` applies as (its project roles: `ops/gcp/terraform_identity.py`) |
| [`iam.tf`](iam.tf) | the shared env secrets; project bindings for production |
| [`monitoring.tf`](monitoring.tf) | the uptime check, alerts, the alerts topic, log-based metrics, the health dashboard |
| [`budget.tf`](budget.tf) | the billing budget that e-mails as spend crosses its thresholds |
| [`network.tf`](network.tf) | the `default` VPC |
| [`state.tf`](state.tf) | the state bucket, `prevent_destroy` |
| [`imports.tf`](imports.tf) | the T3a `import` blocks (72 instances; T5 deletes them) |
| [`outputs.tf`](outputs.tf) | `registry`, `infra_identity`, `deploy_identity` (in `deploy.tf`), the shared `secrets_to_fill` |
| [`.terraform.lock.hcl`](.terraform.lock.hcl) | the provider hashes, the same as the flat root's |

## How to run and test
Offline, as `hygiene.yml` does: `terraform -chdir=terraform/global init -backend=false && terraform -chdir=terraform/global validate`.
The owner's read-only plan: GCP operations "Infrastructure changes".

## See also
- [terraform][tf]: every root and the offline checks.
- Terraform reorganization plan: roots, address map, phases.

[tf]: ../README.md
