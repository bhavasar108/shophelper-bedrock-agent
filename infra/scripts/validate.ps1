# Runs fmt + validate on the dev env without touching AWS (no backend, no credentials needed).
# Uses a local terraform if present, otherwise the official hashicorp/terraform Docker image.
$ErrorActionPreference = "Stop"
$root = Resolve-Path "$PSScriptRoot/../terraform"
if (Get-Command terraform -ErrorAction SilentlyContinue) {
  terraform -chdir="$root" fmt -check -recursive
  terraform -chdir="$root/envs/dev" init -backend=false -input=false
  terraform -chdir="$root/envs/dev" validate
} else {
  $repo = (Resolve-Path "$PSScriptRoot/../..").Path
  docker run --rm -v "${repo}:/repo" -w /repo/infra/terraform hashicorp/terraform:latest fmt -check -recursive
  docker run --rm -v "${repo}:/repo" -w /repo/infra/terraform/envs/dev --entrypoint sh hashicorp/terraform:latest -c "terraform init -backend=false -input=false && terraform validate"
}
