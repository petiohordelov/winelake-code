variable "bucket_name" {
  description = "Full bucket name. Must start with the lake prefix (winelake-) to be covered by the DataLakeProtection SCP."
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key used for default encryption of the bucket."
  type        = string
}

variable "expiration_days" {
  description = "Delete objects this many days after creation. null keeps them forever."
  type        = number
  default     = null
}

variable "versioning_enabled" {
  description = "Keep old versions of objects. Turn off only for buckets of throwaway files."
  type        = bool
  default     = true
}

variable "noncurrent_version_expiration_days" {
  description = "Delete old object versions after this many days."
  type        = number
  default     = 30
}

variable "transition_to_deep_archive_days" {
  description = "Move objects to Glacier Deep Archive this many days after creation. null never transitions them."
  type        = number
  default     = null
}

variable "expire_delete_markers" {
  description = "Remove delete markers that no longer hide any older version. Housekeeping for buckets whose objects are deleted often (Iceberg)."
  type        = bool
  default     = false
}

variable "extra_policy_json" {
  description = "A policy document (JSON) whose statements are added to the bucket policy. null adds nothing."
  type        = string
  default     = null
}
