# tflint for every terraform root (a directory with a versions.tf), run by hygiene.yml's `terraform` job:
#   tflint --init --config="$PWD/terraform/.tflint.hcl"
#   tflint --chdir=<root> --config="$PWD/terraform/.tflint.hcl"
# The google ruleset is pinned here; tflint verifies the release's signature when it downloads it (--init).

config {
  call_module_type = "local" # lint the modules a root calls from terraform/modules/ with the root's values
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "google" {
  enabled = true
  version = "0.41.0"
  source  = "github.com/terraform-linters/tflint-ruleset-google"
}
