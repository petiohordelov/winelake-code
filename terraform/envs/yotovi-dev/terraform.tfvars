environment   = "yotovi"
bucket_prefix = "winelake"

# Next to the Yotovi lake in the same account: everything starts with winelake
# (the fence in winelake's deploy role, terraform/bootstrap/dev/winelake.tf).
name_prefix          = "winelake-"
db_prefix            = "winelake_"
iam_path             = "/winelake/"
boundary_policy_name = "winelake-workload-boundary"

landing_expiration_days                    = 30
raw_transition_to_deep_archive_days        = 90
raw_expiration_days                        = 455
raw_noncurrent_version_expiration_days     = 455
stage_expiration_days                      = 90
curated_noncurrent_version_expiration_days = 7
athena_results_expiration_days             = 7
access_log_expiration_days                 = 365

tags = {
  ManagedBy  = "terraform"
  Repository = "petiohordelov/winelake"
  Stack      = "winelake-yotovi-dev"
  # winelake's deploy role may change keys, user pools, distributions and
  # runtimes only with this tag.
  Project = "winelake"
}

# Email subscribers are set in terraform-local.auto.tfvars (gitignored). Each
# address gets a confirmation mail from AWS and receives nothing until the
# link in it is clicked.
delivery_topic_subscribers   = []
pipeline_topic_subscribers   = []
pipeline_failure_subscribers = []

watchdog_log_retention_days = 30
watchdog_schedule_state     = "DISABLED"

analysts_query_limit_bytes = 1073741824
pipeline_query_limit_bytes = 10737418240
athena_daily_scan_alarm_bytes = {
  analysts       = 10737418240
  "analysts-pii" = 10737418240
  reports        = 10737418240
  "reports-pii"  = 10737418240
  pipeline       = 10737418240
}

validate_memory_mb            = 1769
validate_timeout_seconds      = 300
validate_ephemeral_storage_mb = 1024
validate_log_retention_days   = 30

archive_memory_mb            = 1769
archive_timeout_seconds      = 300
archive_ephemeral_storage_mb = 1024

duckdb_images_to_keep = 3

transform_memory_mb            = 2048
transform_timeout_seconds      = 300
transform_ephemeral_storage_mb = 2048

ingest_rule_state = "ENABLED"

merge_memory_mb            = 1024
merge_timeout_seconds      = 900
merge_ephemeral_storage_mb = 2048

checks_memory_mb            = 1024
checks_timeout_seconds      = 300
checks_ephemeral_storage_mb = 2048
checks_max_shrink_percent   = 20
checks_min_rows_for_shrink  = 100
checks_date_min             = "2005-01-01"
checks_date_max             = "2030-01-01"

reports_retention_days = 365

# Winelake Reports (services/reports). Sign-in: docs/reports-sign-in.md. The
# metadata URL stays empty until the Identity Center SAML app is made by hand.
# localhost is allowed for running the page from a laptop
# (tools/reports_web/serve.py) against the real agent.
reports_domain_prefix          = "winelake-reports-yotovi"
reports_saml_metadata_url      = ""
reports_callback_urls          = ["http://localhost:8765/callback"]
reports_logout_urls            = ["http://localhost:8765/"]
reports_web_bucket_name        = "winelake-yotovi-reports-web-000000000000"
reports_log_retention_days     = 30
reports_model_id               = "eu.anthropic.claude-sonnet-4-6"
reports_agent_images_to_keep   = 3
reports_agent_log_group_name   = ""
reports_user_monthly_limit_usd = 10
# Claude Sonnet 4.6, US dollars per million tokens. Check against the Bedrock
# pricing page before relying on the per-user estimate.
reports_model_prices = {
  input       = 3
  output      = 15
  cache_read  = 0.3
  cache_write = 3.75
}

# Who may write and read the erasure list in curated: the engineers' SSO role
# (an empty list is put there by hand once) and the transform Lambda.
erasure_list_writers = [
  "arn:aws:iam::000000000000:role/aws-reserved/sso.amazonaws.com/*/AWSReservedSSO_DataEngineer_*",
]
erasure_list_readers = [
  "arn:aws:iam::000000000000:role/winelake/winelake-transform-lambda",
]
erasure_list_admins = [
  "arn:aws:iam::000000000000:role/aws-reserved/sso.amazonaws.com/*/AWSReservedSSO_DataEngineer_*",
]

# The jury's two accounts. Not real addresses: the agent finds the user by
# this e-mail, nothing is ever sent to it. Passwords: GitHub secret.
reports_users = {
  "jury-analyst" = {
    email = "jury-analyst@winelake.example"
    name  = "Жури (анализатор)"
    group = "analysts"
  }
  "jury-personal-data" = {
    email = "jury-personal-data@winelake.example"
    name  = "Жури (лични данни)"
    group = "personal-data"
  }
}
