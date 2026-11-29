variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "bucket_prefix" {
  description = "Name prefix shared by all lake buckets."
  type        = string
}

variable "landing_expiration_days" {
  description = "How long uploaded archives stay in landing."
  type        = number
}

variable "raw_transition_to_deep_archive_days" {
  description = "Days after upload before raw objects move to Glacier Deep Archive."
  type        = number
}

variable "raw_expiration_days" {
  description = "Total days before raw objects expire (deleted)."
  type        = number
}

variable "raw_noncurrent_version_expiration_days" {
  description = "Days after a raw object version becomes noncurrent (overwritten) before it is deleted."
  type        = number
}

variable "stage_expiration_days" {
  description = "How long typed snapshots stay in stage before deletion."
  type        = number
}

variable "curated_noncurrent_version_expiration_days" {
  description = "How long an old version of a curated object (a file Iceberg replaced or deleted) is kept before it is deleted."
  type        = number
}

variable "athena_results_expiration_days" {
  description = "How long Athena query results stay before deletion."
  type        = number
}

variable "access_log_expiration_days" {
  description = "How long S3 server access log records are kept before deletion."
  type        = number
}

variable "erasure_list_key" {
  description = "Key of the erasure list in the curated bucket (#148). Must stay under control/, which the bucket policy protects."
  type        = string
  default     = "control/erased-contractors.json"

  validation {
    condition     = startswith(var.erasure_list_key, "control/")
    error_message = "The erasure list must be under control/: only that prefix is protected."
  }
}

variable "erasure_list_writers" {
  description = "ARN patterns (aws:PrincipalArn) that may put and delete the erasure list. Prod: the administrators only."
  type        = list(string)

  validation {
    condition     = length(var.erasure_list_writers) > 0
    error_message = "At least one writer, or nobody could ever erase a person."
  }
}

variable "erasure_list_readers" {
  description = "ARN patterns that may also read the erasure list (the writers always can): the transform Lambda's role."
  type        = list(string)
}

variable "reports_expiration_days" {
  description = "How long Winelake Reports keeps a conversation (after its last message) or a saved report (after it was made)."
  type        = number
}

variable "landing_tag_admins" {
  description = "ARN patterns (aws:PrincipalArn) that may put or delete object tags in landing besides the malware scan's role (#120): the administrators only."
  type        = list(string)

  validation {
    condition     = length(var.landing_tag_admins) > 0
    error_message = "At least one administrator, or a wrong tag could never be fixed by hand."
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
