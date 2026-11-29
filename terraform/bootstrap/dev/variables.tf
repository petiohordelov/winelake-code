variable "aws_region" {
  description = "Home region of the Winelake environment."
  type        = string
  default     = "eu-central-1"
}

variable "aws_profile" {
  description = "AWS CLI profile for local runs. Set it in terraform-local.auto.tfvars."
  type        = string
  default     = ""
}

variable "environment" {
  description = "Environment name, used in role names."
  type        = string
}

variable "state_bucket_name" {
  description = "Terraform state bucket for every stack deployed into this account."
  type        = string
}

variable "github_oidc_subject_prefix" {
  description = "Prefix of the sub claim in the repository's OIDC tokens. GitHub uses immutable subjects with the owner and repo IDs in them; read it with: gh api repos/<org>/<repo>/actions/oidc/customization/sub"
  type        = string
}

variable "deploy_branch" {
  description = "The only branch whose workflows may assume the deploy role: develop for dev, main for prod."
  type        = string
}

variable "lake_bucket_prefix" {
  description = "Name prefix of the data lake buckets. Must match data_lake_bucket_prefix in the organization's foundations repository (DataLakeProtection SCP)."
  type        = string
  default     = "winelake"
}

variable "tags" {
  description = "Default tags for every resource in this stack."
  type        = map(string)
}

variable "management_account_id" {
  description = "The account that holds the Identity Center group lookup role the reports agent assumes. Without an AWS Organization, your own account id. No default: set it in terraform-local.auto.tfvars."
  type        = string
}

variable "reports_group_lookup_role" {
  description = "Path and name of the group lookup role in the management account (the organization's foundations repository, foundations/reports.tf)."
  type        = string
  default     = "datalake/winelake-reports-group-lookup"
}
