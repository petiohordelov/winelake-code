# bootstrap/dev

Everything that has to exist in the Data Platform Dev account
(`<your-dev-account-id>`) *before* CI can deploy anything. `bootstrap/prod` is the
same stack for the prod account (`<your-prod-account-id>`); what differs is in
`terraform.tfvars` — most importantly `deploy_branch`: **`develop` may deploy
dev, `main` may deploy prod**, and AWS enforces it in the role's trust policy.

| File | What |
|---|---|
| `state_bucket.tf` | `winelake-tfstate-dev` — Terraform state for this account |
| `github_oidc.tf` | GitHub OIDC provider, the `plan` and `deploy` roles, their guardrails |
| `boundary.tf` | Permissions boundary that every `/datalake/` workload role must carry |
| `service_linked_roles.tf` | Service-linked roles CI may not create (AgentCore runtime identity) |

**Applied by hand, by an account administrator, never by CI.** A pipeline
that can edit its own permissions has no permissions model. Changes here go
through a PR like everything else; after the merge an administrator applies them
locally.

## First-time setup (done for dev and prod — kept for the next account)

The state bucket is created by this stack, so the first apply cannot use it
yet:

```sh
cp terraform-local.auto.tfvars.example terraform-local.auto.tfvars
aws sso login --profile winelake-admin

mv backend.tf backend.tf.off          # 1. start on local state
terraform init
terraform apply

mv backend.tf.off backend.tf          # 2. move the state into the new bucket
terraform init -migrate-state -backend-config="profile=winelake-dev"
rm terraform.tfstate terraform.tfstate.backup
```

## Later changes

```sh
terraform init -backend-config="profile=winelake-dev"
terraform plan
terraform apply
```

## Things to know

* The deploy role can only manage IAM roles — and IAM users — under the
  path `/datalake/`, and only if they carry the boundary from `boundary.tf`.
  If a workload needs a permission the boundary does not have, the boundary
  is changed here first. The only user so far is `erp-uploader`
  (`services/erp_upload`, [docs/erp-upload.md](../../../docs/erp-upload.md)).
  CI can never create access keys or console passwords; an administrator
  creates the uploader's key by hand.
* New AWS service in the lake → add it to `LakeServices` in `github_oidc.tf`
  (both bootstrap stacks), and in `the organization's foundations repository` to
  `spend_guard_allowed_services` and the engineers' permission set. Missing
  the SCP shows up as an explicit deny even though the role allows it.
* The `DataLakeProtection` SCP (repo `the organization's foundations repository`) lets
  `role/github-actions/datalake-*-deploy` configure `winelake-*` buckets
  but not delete them, and nobody but an administrator can delete a KMS key.
  Renaming the role or its path breaks that exemption.
* Keep `bootstrap/dev` and `bootstrap/prod` identical apart from
  `terraform.tfvars` and `backend.tf`. A permission added to one deploy role
  and not the other shows up as a failed promotion weeks later.
* The plan roles trust any pull request in this repository, whatever its
  base branch — the token GitHub issues for a PR does not say where the PR is
  going. They are read-only and cannot read lake data, which is what makes
  that acceptable.
