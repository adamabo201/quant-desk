# tf_guard plan fixtures
> Purpose: real `terraform show -json` plans for `ops/tests/test_tf_guard.py`, so the guard is tested on the action
> shapes Terraform writes (`forget`, `importing`), not only on hand-made dicts.
> Owner: devops-engineer · Last reviewed: 2026-11-13

Made offline by Terraform 1.16.7 (the `TF_VERSION` in `infra.yml`) in an empty temporary directory: a local backend,
`terraform_data` resources only, no provider download, no cloud, nothing applied. The tests rename the
`terraform_data.*` addresses to the google addresses they need. Re-pretty-printed with `json.dumps(indent=1,
sort_keys=True)`.

| File | Config (`main.tf`) | State | Plan |
|---|---|---|---|
| `mixed.json` | `kept`, `created`, `updated` (`input = "new"`), `replaced` (`triggers_replace = "new"`); `removed { from = terraform_data.forgotten; lifecycle { destroy = false } }` | hand-written v4 `terraform.tfstate`: `kept`, `updated` (input `old`), `replaced` (trigger `old`), `deleted`, `forgotten` | 2 to add, 1 to change, 2 to destroy, 1 forget |
| `imports.json` | `import { to = terraform_data.imported; id = "fixture" }`, `resource "terraform_data" "imported" {}` | none | 1 to import |

Each: `terraform init`, then `terraform plan -refresh=false -out=p.plan`, then `terraform show -json p.plan`.
