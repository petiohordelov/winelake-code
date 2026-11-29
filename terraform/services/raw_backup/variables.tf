variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "bucket_prefix" {
  description = "Name prefix shared by all lake buckets."
  type        = string
}

variable "raw_bucket" {
  description = "Name of the raw bucket (in the home region) that is copied."
  type        = string
}

variable "raw_bucket_arn" {
  description = "ARN of the raw bucket."
  type        = string
}

variable "raw_kms_key_arn" {
  description = "The lake KMS key that encrypts raw and curated; both replications read with it."
  type        = string
}

variable "expiration_days" {
  description = "Days before a copy in raw-dr is deleted. Longer than raw's own retention on purpose."
  type        = number
}

variable "noncurrent_version_expiration_days" {
  description = "Days an old version in raw-dr is kept after a newer copy of the same file arrives."
  type        = number
}

variable "curated_bucket" {
  description = "Name of the curated bucket: its control/ (the erasure list, #148) is copied too."
  type        = string
}

variable "curated_bucket_arn" {
  description = "ARN of the curated bucket."
  type        = string
}

variable "erasure_list_admins" {
  description = "ARN patterns (aws:PrincipalArn) that may read, restore and write the erasure list's copy in raw-dr: the administrators only."
  type        = list(string)

  validation {
    condition     = length(var.erasure_list_admins) > 0
    error_message = "At least one administrator, or nobody could restore the list."
  }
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
