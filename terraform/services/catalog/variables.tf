variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "results_bucket" {
  description = "Name of the S3 bucket where Athena writes query results."
  type        = string
}

variable "kms_key_arn" {
  description = "ARN of the lake KMS key used to encrypt Athena query results."
  type        = string
}

variable "analysts_query_limit_bytes" {
  description = "Max bytes a single query may scan in the analysts, reports and primary workgroups. Athena cancels a query that goes over it."
  type        = number
}

variable "pipeline_query_limit_bytes" {
  description = "Max bytes a single query may scan in the pipeline workgroup. Athena cancels a query that goes over it."
  type        = number
}

variable "daily_scan_alarm_bytes" {
  description = "Per workgroup: bytes scanned in one day above which an alarm mails the pipeline topic. 0 = any use at all fires."
  type        = map(number)
}

variable "pipeline_topic_arn" {
  description = "SNS topic the daily scan alarms publish to."
  type        = string
}

variable "name_prefix" {
  description = "Put in front of every name that has to be unique in the account (workgroups, alarms). Empty in winelake's own account, \"winelake-\" next to another lake."
  type        = string
  default     = ""
}

variable "db_prefix" {
  description = "Put in front of the Glue database names (winelake_curated). Empty in winelake's own account."
  type        = string
  default     = ""
}

variable "manage_primary_workgroup" {
  description = "Take over the account's \"primary\" Athena workgroup. False when another stack in the account already does."
  type        = bool
  default     = true
}
