variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "landing_bucket" {
  description = "Name of the landing bucket, read by the handler at runtime."
  type        = string
}

variable "landing_bucket_arn" {
  description = "ARN of the landing bucket."
  type        = string
}

variable "raw_bucket" {
  description = "Name of the raw bucket, read by the archive handler at runtime."
  type        = string
}

variable "raw_bucket_arn" {
  description = "ARN of the raw bucket."
  type        = string
}

variable "kms_key_arn" {
  description = "ARN of the lake KMS key that encrypts landing and raw."
  type        = string
}

variable "memory_mb" {
  description = "Memory of the validate Lambda in MB. More memory also means more CPU."
  type        = number
}

variable "timeout_seconds" {
  description = "How long one validate run may take before Lambda stops it."
  type        = number
}

variable "ephemeral_storage_mb" {
  description = "Size of /tmp in MB. The export.zip is downloaded there (about 100 MB), never unzipped."
  type        = number
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps the logs of the validate and archive Lambdas."
  type        = number
}

variable "archive_memory_mb" {
  description = "Memory of the archive Lambda in MB. More memory also means more CPU (gzip is CPU work)."
  type        = number
}

variable "archive_timeout_seconds" {
  description = "How long one archive run may take before Lambda stops it."
  type        = number
}

variable "archive_ephemeral_storage_mb" {
  description = "Size of the archive Lambda's /tmp in MB: the export.zip (about 100 MB) plus one gzipped table at a time."
  type        = number
}

variable "stage_bucket" {
  description = "Name of the stage bucket, written by the transform handler."
  type        = string
}

variable "stage_bucket_arn" {
  description = "ARN of the stage bucket."
  type        = string
}

variable "duckdb_image_uri" {
  description = "The DuckDB image the transform Lambda runs: <repository>@<digest> (services/images)."
  type        = string
}

variable "transform_memory_mb" {
  description = "Memory of the transform Lambda in MB. More memory also means more CPU for DuckDB."
  type        = number
}

variable "transform_timeout_seconds" {
  description = "How long one transform run may take before Lambda stops it."
  type        = number
}

variable "transform_ephemeral_storage_mb" {
  description = "Size of the transform Lambda's /tmp in MB: one table as gzip, as UTF-8 CSV and as Parquet at a time, plus DuckDB's spill files."
  type        = number
}

variable "pipeline_topic_arn" {
  description = "SNS topic the state machine mails when a night fails or has changes."
  type        = string
}

variable "rule_state" {
  description = "ENABLED or DISABLED: whether an export.zip landing in incoming/ starts ingest-<env>. Off in prod until go-live."
  type        = string

  validation {
    condition     = contains(["ENABLED", "DISABLED"], var.rule_state)
    error_message = "rule_state must be ENABLED or DISABLED."
  }
}

variable "curated_bucket" {
  description = "Name of the curated bucket (Iceberg tables)."
  type        = string
}

variable "curated_bucket_arn" {
  description = "ARN of the curated bucket."
  type        = string
}

variable "athena_results_bucket_arn" {
  description = "ARN of the Athena results bucket; the merge writes only under pipeline/."
  type        = string
}

variable "pipeline_workgroup" {
  description = "Athena workgroup the merge runs its queries in."
  type        = string
}

variable "pipeline_workgroup_arn" {
  description = "ARN of that workgroup."
  type        = string
}

variable "merge_memory_mb" {
  description = "Memory of the merge Lambda in MB."
  type        = number
}

variable "merge_timeout_seconds" {
  description = "How long one table's merge may take, in seconds (mostly waiting for Athena)."
  type        = number
}

variable "merge_ephemeral_storage_mb" {
  description = "Size of the merge Lambda's /tmp in MB; one stage file is downloaded there."
  type        = number
}

variable "checks_memory_mb" {
  description = "Memory of the checks Lambda in MB."
  type        = number
}

variable "checks_timeout_seconds" {
  description = "How long the checks of one night may take, in seconds."
  type        = number
}

variable "checks_ephemeral_storage_mb" {
  description = "Size of the checks Lambda's /tmp in MB; tonight's registry stage files and one earlier file are downloaded there."
  type        = number
}

variable "checks_max_shrink_percent" {
  description = "A registry table that shrank more than this, against the last night in curated, fails the night (issue #75)."
  type        = number

  validation {
    condition     = var.checks_max_shrink_percent > 0 && var.checks_max_shrink_percent < 100
    error_message = "checks_max_shrink_percent must be between 0 and 100."
  }
}

variable "checks_min_rows_for_shrink" {
  description = "Below this many rows on the last merged night, the shrink check does not run: a few deleted rows of a small table are not a broken export."
  type        = number
}

variable "checks_date_min" {
  description = "Dates before this (YYYY-MM-DD) are counted as warnings (docs/erp/caveats.md 8)."
  type        = string
}

variable "checks_date_max" {
  description = "Dates after this (YYYY-MM-DD) are counted as warnings."
  type        = string
}

variable "erasure_list_key" {
  description = "Key of the erasure list in the curated bucket (#148); transform reads it every night."
  type        = string
}

variable "name_prefix" {
  description = "Put in front of every name that has to be unique in the account. Empty in winelake's own account, \"winelake-\" next to another lake."
  type        = string
  default     = ""
}

variable "db_prefix" {
  description = "Put in front of the Glue database names (winelake_curated). Empty in winelake's own account."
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
