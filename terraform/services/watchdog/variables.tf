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

variable "delivery_topic_arn" {
  description = "SNS topic to publish to when the nightly export is missing."
  type        = string
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps the watchdog Lambda's logs."
  type        = number
}

variable "schedule_state" {
  description = "ENABLED or DISABLED. Off until there is something real to check against -- dev we test by hand, prod until the ERP owners start uploading."
  type        = string
}

variable "pipeline_topic_arn" {
  description = "SNS topic for our own problems: the error alarm when the watchdog Lambda fails, and the mail when an export arrived but was not scanned (#120)."
  type        = string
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
