# terraform
> Purpose: the GCP resources the desk runs on: the flat root (state prefix `desk`) today, `global` and `prod` by the end of the reorg.
> Owner: devops-engineer · Last reviewed: 2026-11-24

The project-wide resources (APIs, registry, identities, every project IAM binding, budget, monitoring, network, the
state bucket) live in [`global/`](global/) since T3a. Two roots are gone, each once its destroy was applied on
2026-11-24: Cloud Run staging (`envs/staging` from T2, through a `modules/cloud_run_desk` module; the tag
`infra/staging-last` keeps its last state) and the CI runner pools (`envs/ci` from T3b, #3505; the tag
`infra/gcp-ci-pools-last`).
Production is still in this flat root; `envs/prod` is an empty skeleton with its own state prefix until T4 moves it
in (with the module `desk_vm`), and T5 deletes the flat root (terraform plan).

## What's here
| Entry | What |
|---|---|
| [`versions.tf`](versions.tf) | the Terraform and provider version pins and the backend (state bucket) |
| [`providers.tf`](providers.tf) | the Google provider |
| [`data.tf`](data.tf) | the project and the `desk` registry (global), read live; the image path |
| [`variables.tf`](variables.tf) | every input variable, with its description |
| `production.tfvars` | production's values, names only; read by `infra.yml` and a local apply |
| [`terraform.tfvars.example`](terraform.tfvars.example) | the template for a git-ignored `terraform.tfvars` |
| [`outputs.tf`](outputs.tf) | URLs, image, the production secrets left to fill |
| [`prod_vm.tf`](prod_vm.tf) | the production VM, its data disk and snapshots, firewalls, identity and its own secrets |
| [`prod_vm.cloud-init.yaml`](prod_vm.cloud-init.yaml) | the units the production VM starts at every boot |
| [`backups.tf`](backups.tf) | the nightly backups bucket and the production VM's write access |
| [`deploy.tf`](deploy.tf) | what `desk-deployer` (global) may do to the production VM |
| [`global_moved.tf`](global_moved.tf) | `removed` blocks: forget what `global/` imported in T3a (T5 deletes it) |
| [`.terraform.lock.hcl`](.terraform.lock.hcl), [`.gitignore`](.gitignore) | provider pins for linux amd64/arm64 and windows amd64; local state, plans and tfvars kept out of git |
| [`.tflint.hcl`](.tflint.hcl) | tflint's rules for every root, the google ruleset pinned |

## How to run and test
A release that changes this folder plans and applies each root, this one last, through [`infra.yml`][infra]
(`ops/gcp/infra.sh <mode> <root-dir>`; `ops/gcp/tf_guard.py --root` holds destroys, forgets and prod changes).
Offline checks, as `hygiene.yml` runs them in every directory with a `versions.tf` (tflint pinned there):
```sh
terraform fmt -check -diff -recursive terraform
terraform -chdir=terraform init -backend=false && terraform -chdir=terraform validate
tflint --init --config="$PWD/terraform/.tflint.hcl" && tflint --chdir=terraform --config="$PWD/terraform/.tflint.hcl"
```
After changing a provider pin, lock it for every platform:
`terraform -chdir=terraform providers lock -platform=linux_arm64 -platform=linux_amd64 -platform=windows_amd64`.
A local plan or apply is the owner's: GCP operations "Infrastructure changes". Agents never apply.

## Diagram
The runtime and delivery diagrams in the [architecture overview][diagrams] name the file behind each box.

## See also
- GCP operations: deploy, rollback, replacing the VM.
- Terraform reorganization plan: target roots, the address map and the state moves.

[infra]: ../.github/workflows/infra.yml
[diagrams]: ../docs/architecture/overview.md#diagrams
