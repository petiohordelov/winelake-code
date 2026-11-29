variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "landing_bucket_arn" {
  description = "ARN of the landing bucket the export is uploaded to."
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key that encrypts the landing bucket."
  type        = string
}

variable "allowed_source_cidrs" {
  description = "Public addresses the upload may come from (the ERP owners' data center). Empty = from anywhere."
  type        = list(string)
  default     = []
}

variable "name_prefix" {
  description = "Put in front of every name that has to be unique in the account. Empty in winelake's own account, \"winelake-\" next to another lake."
  type        = string
  default     = ""
}

variable "iam_path" {
  description = "IAM path of the roles this service creates."
  type        = string
  default     = "/datalake/"
}

variable "boundary_policy_name" {
  description = "Name of the permissions boundary policy under /github-actions/. Null means datalake-<environment>-workload-boundary."
  type        = string
  default     = null
}
