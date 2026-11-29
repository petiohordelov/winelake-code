variable "aws_region" {
  description = "Home region of the Winelake environment."
  type        = string
  default     = "eu-central-1"
}

variable "aws_profile" {
  description = "AWS CLI profile for local runs. Set it in terraform-local.auto.tfvars; CI leaves it empty and uses its OIDC role."
  type        = string
  default     = ""
}

variable "environment" {
  description = "Environment name."
  type        = string
}

variable "bucket_prefix" {
  description = "Name prefix shared by all lake buckets. Must match data_lake_bucket_prefix in the organization's foundations repository (DataLakeProtection SCP)."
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

variable "curated_noncurrent_version_expiration_days" {
  description = "How long an old version of a curated object is kept before it is deleted."
  type        = number
}

variable "stage_expiration_days" {
  description = "How long typed snapshots stay in stage before deletion."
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




variable "tags" {
  description = "Default tags for every resource in this environment."
  type        = map(string)
}

variable "erp_upload_allowed_cidrs" {
  description = "Public addresses the ERP owners' upload may come from. Empty = from anywhere."
  type        = list(string)
  default     = []
}

variable "delivery_topic_subscribers" {
  description = "Email addresses notified when the nightly export doesn't arrive (ERP owners + the data team)."
  type        = list(string)
}

variable "pipeline_topic_subscribers" {
  description = "Email addresses notified when an ingest run fails (the data team only -- ERP owners can't act on a transform bug)."
  type        = list(string)
}

variable "pipeline_failure_subscribers" {
  description = "Email addresses that get only the failed-night mail from the pipeline topic, not the nightly loaded mail or alarms (the ERP owners)."
  type        = list(string)
}

variable "watchdog_log_retention_days" {
  description = "How long CloudWatch keeps the watchdog Lambda's logs."
  type        = number
}

variable "watchdog_schedule_state" {
  description = "ENABLED or DISABLED for the watchdog's daily schedule."
  type        = string
}

variable "analysts_query_limit_bytes" {
  description = "Max bytes a single query may scan in the analysts and primary workgroups. Athena cancels a query that goes over it."
  type        = number
}

variable "pipeline_query_limit_bytes" {
  description = "Max bytes a single query may scan in the pipeline workgroup. Athena cancels a query that goes over it."
  type        = number
}

variable "athena_daily_scan_alarm_bytes" {
  description = "Per Athena workgroup: bytes scanned in one day above which an alarm mails the pipeline topic. 0 = any use at all fires."
  type        = map(number)
}

variable "validate_memory_mb" {
  description = "Memory of the validate Lambda in MB (issue #45)."
  type        = number
}

variable "validate_timeout_seconds" {
  description = "How long one validate run may take, in seconds."
  type        = number
}

variable "validate_ephemeral_storage_mb" {
  description = "Size of the validate Lambda's /tmp in MB. The export.zip (about 100 MB) is downloaded there."
  type        = number
}

variable "validate_log_retention_days" {
  description = "How long CloudWatch keeps the logs of the validate and archive Lambdas."
  type        = number
}

variable "archive_memory_mb" {
  description = "Memory of the archive Lambda in MB."
  type        = number
}

variable "archive_timeout_seconds" {
  description = "How long one archive run may take, in seconds."
  type        = number
}

variable "archive_ephemeral_storage_mb" {
  description = "Size of the archive Lambda's /tmp in MB: the export.zip plus one gzipped table at a time."
  type        = number
}

variable "duckdb_images_to_keep" {
  description = "How many tagged DuckDB images ECR keeps before the lifecycle policy deletes older ones."
  type        = number
}

variable "transform_memory_mb" {
  description = "Memory of the transform Lambda in MB."
  type        = number
}

variable "transform_timeout_seconds" {
  description = "How long one transform run may take, in seconds."
  type        = number
}

variable "transform_ephemeral_storage_mb" {
  description = "Size of the transform Lambda's /tmp in MB."
  type        = number
}

variable "ingest_rule_state" {
  description = "ENABLED or DISABLED: whether an export.zip landing in incoming/ starts the ingest state machine."
  type        = string
}

variable "merge_memory_mb" {
  description = "Memory of the merge Lambda in MB (issue #74)."
  type        = number
}

variable "merge_timeout_seconds" {
  description = "How long one table's merge may take, in seconds."
  type        = number
}

variable "merge_ephemeral_storage_mb" {
  description = "Size of the merge Lambda's /tmp in MB."
  type        = number
}

variable "checks_memory_mb" {
  description = "Memory of the checks Lambda in MB (issue #75)."
  type        = number
}

variable "checks_timeout_seconds" {
  description = "How long the checks of one night may take, in seconds."
  type        = number
}

variable "checks_ephemeral_storage_mb" {
  description = "Size of the checks Lambda's /tmp in MB."
  type        = number
}

variable "checks_max_shrink_percent" {
  description = "A registry table that shrank more than this percent fails the night."
  type        = number
}

variable "checks_min_rows_for_shrink" {
  description = "Below this many rows, the shrink check does not run."
  type        = number
}

variable "checks_date_min" {
  description = "Dates before this (YYYY-MM-DD) are warnings."
  type        = string
}

variable "checks_date_max" {
  description = "Dates after this (YYYY-MM-DD) are warnings."
  type        = string
}

variable "erasure_list_writers" {
  description = "ARN patterns that may put and delete the erasure list in curated (#148)."
  type        = list(string)
}

variable "erasure_list_readers" {
  description = "ARN patterns that may also read the erasure list: the transform Lambda's role."
  type        = list(string)
}

variable "erasure_list_admins" {
  description = "ARN patterns that may read, restore and write the erasure list's copy in raw-dr (#148): the administrators only."
  type        = list(string)
}

variable "reports_retention_days" {
  description = "Winelake Reports keeps a conversation this many days after its last message, and a saved report this many days after it was made (the reports bucket's lifecycle and the index's TTL)."
  type        = number
}



variable "reports_domain_prefix" {
  description = "Cognito hosted domain prefix for the reports sign-in."
  type        = string
}

variable "reports_saml_metadata_url" {
  description = "Metadata URL of the Identity Center SAML app \"Winelake Reports\"; empty until the app is made by hand (docs/reports-sign-in.md)."
  type        = string
}

variable "reports_callback_urls" {
  description = "Where the reports sign-in may return the user, besides the page itself."
  type        = list(string)
}

variable "reports_logout_urls" {
  description = "Where the reports sign-out may send the user, besides the page itself."
  type        = list(string)
}

variable "reports_web_bucket_name" {
  description = "Bucket of the reports page's static files (not a lake bucket: it holds no data)."
  type        = string
}

variable "reports_log_retention_days" {
  description = "How long CloudWatch keeps the reports logs."
  type        = number
}

variable "reports_model_id" {
  description = "The EU inference profile the reports agent calls."
  type        = string
}

variable "reports_agent_images_to_keep" {
  description = "How many agent images ECR keeps."
  type        = number
}

variable "reports_agent_log_group_name" {
  description = "The log group AgentCore created for the reports agent's runtime; empty until the runtime exists."
  type        = string
}

variable "reports_user_monthly_limit_usd" {
  description = "What one reports user may spend on the model in a month, in US dollars. 0 = no cap."
  type        = number
}

variable "reports_model_prices" {
  description = "Price of reports_model_id in US dollars per million tokens, for the per-user estimate."
  type = object({
    input       = number
    output      = number
    cache_read  = number
    cache_write = number
  })
}

variable "name_prefix" {
  description = "In front of every name that must be unique in the account (Lambdas, roles, workgroups, alarms)."
  type        = string
}

variable "db_prefix" {
  description = "In front of the Glue database names."
  type        = string
}

variable "iam_path" {
  description = "IAM path of every role winelake creates. winelake's deploy role may only create roles here."
  type        = string
}

variable "boundary_policy_name" {
  description = "The permissions boundary every winelake role must carry (under /github-actions/)."
  type        = string
}

variable "reports_users" {
  description = "Cognito users of the reports page (the jury), keyed by user name: e-mail, display name, group (analysts or personal-data)."
  type = map(object({
    email = string
    name  = string
    group = string
  }))
}

variable "reports_user_passwords" {
  description = "Password of each reports user, keyed by user name. From the GitHub secret REPORTS_USER_PASSWORDS (TF_VAR_reports_user_passwords), never committed."
  type        = map(string)
  sensitive   = true
}
