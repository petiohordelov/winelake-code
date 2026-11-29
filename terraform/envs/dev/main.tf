# The dev data lake. This file only wires services together; what differs
# between environments lives in terraform.tfvars.

module "storage" {
  source = "../../services/storage"

  environment                                = var.environment
  bucket_prefix                              = var.bucket_prefix
  landing_expiration_days                    = var.landing_expiration_days
  raw_transition_to_deep_archive_days        = var.raw_transition_to_deep_archive_days
  raw_expiration_days                        = var.raw_expiration_days
  raw_noncurrent_version_expiration_days     = var.raw_noncurrent_version_expiration_days
  stage_expiration_days                      = var.stage_expiration_days
  curated_noncurrent_version_expiration_days = var.curated_noncurrent_version_expiration_days
  athena_results_expiration_days             = var.athena_results_expiration_days
  reports_expiration_days                    = var.reports_retention_days
  access_log_expiration_days                 = var.access_log_expiration_days
  erasure_list_writers                       = var.erasure_list_writers
  erasure_list_readers                       = var.erasure_list_readers
  # The same administrators as for the erasure list's copy (#120): only they
  # and the malware scan may write object tags in landing.
  landing_tag_admins = var.erasure_list_admins
}

# A copy of raw in the second region (#116, docs/restore-raw.md).
module "raw_backup" {
  source = "../../services/raw_backup"

  providers = {
    aws    = aws
    aws.dr = aws.dr
  }

  environment                        = var.environment
  bucket_prefix                      = var.bucket_prefix
  raw_bucket                         = module.storage.raw_bucket
  raw_bucket_arn                     = module.storage.raw_bucket_arn
  raw_kms_key_arn                    = module.storage.kms_key_arn
  expiration_days                    = var.raw_dr_expiration_days
  noncurrent_version_expiration_days = var.raw_dr_noncurrent_version_expiration_days
  curated_bucket                     = module.storage.curated_bucket
  curated_bucket_arn                 = module.storage.curated_bucket_arn
  erasure_list_admins                = var.erasure_list_admins
}

module "erp_upload" {
  source = "../../services/erp_upload"

  environment          = var.environment
  landing_bucket_arn   = module.storage.landing_bucket_arn
  kms_key_arn          = module.storage.kms_key_arn
  allowed_source_cidrs = var.erp_upload_allowed_cidrs
}

module "notifications" {
  source = "../../services/notifications"

  environment                  = var.environment
  bucket_prefix                = var.bucket_prefix
  delivery_topic_subscribers   = var.delivery_topic_subscribers
  pipeline_topic_subscribers   = var.pipeline_topic_subscribers
  pipeline_failure_subscribers = var.pipeline_failure_subscribers
}

module "watchdog" {
  source = "../../services/watchdog"

  environment        = var.environment
  landing_bucket     = module.storage.landing_bucket
  landing_bucket_arn = module.storage.landing_bucket_arn
  delivery_topic_arn = module.notifications.delivery_topic_arn
  pipeline_topic_arn = module.notifications.pipeline_topic_arn
  log_retention_days = var.watchdog_log_retention_days
  schedule_state     = var.watchdog_schedule_state
}

# The DuckDB image repository (images/duckdb). module.images.image_uri is
# what the transform Lambda (services/ingest) runs.
module "images" {
  source = "../../services/images"

  environment    = var.environment
  images_to_keep = var.duckdb_images_to_keep
}

module "ingest" {
  source = "../../services/ingest"

  environment        = var.environment
  landing_bucket     = module.storage.landing_bucket
  landing_bucket_arn = module.storage.landing_bucket_arn
  raw_bucket         = module.storage.raw_bucket
  raw_bucket_arn     = module.storage.raw_bucket_arn
  stage_bucket       = module.storage.stage_bucket
  stage_bucket_arn   = module.storage.stage_bucket_arn
  kms_key_arn        = module.storage.kms_key_arn
  duckdb_image_uri   = module.images.image_uri
  pipeline_topic_arn = module.notifications.pipeline_topic_arn
  rule_state         = var.ingest_rule_state

  curated_bucket            = module.storage.curated_bucket
  curated_bucket_arn        = module.storage.curated_bucket_arn
  athena_results_bucket_arn = module.storage.athena_results_bucket_arn
  pipeline_workgroup        = module.catalog.pipeline_workgroup
  pipeline_workgroup_arn    = module.catalog.pipeline_workgroup_arn
  erasure_list_key          = module.storage.erasure_list_key

  memory_mb            = var.validate_memory_mb
  timeout_seconds      = var.validate_timeout_seconds
  ephemeral_storage_mb = var.validate_ephemeral_storage_mb
  log_retention_days   = var.validate_log_retention_days

  archive_memory_mb            = var.archive_memory_mb
  archive_timeout_seconds      = var.archive_timeout_seconds
  archive_ephemeral_storage_mb = var.archive_ephemeral_storage_mb

  transform_memory_mb            = var.transform_memory_mb
  transform_timeout_seconds      = var.transform_timeout_seconds
  transform_ephemeral_storage_mb = var.transform_ephemeral_storage_mb

  merge_memory_mb            = var.merge_memory_mb
  merge_timeout_seconds      = var.merge_timeout_seconds
  merge_ephemeral_storage_mb = var.merge_ephemeral_storage_mb

  checks_memory_mb            = var.checks_memory_mb
  checks_timeout_seconds      = var.checks_timeout_seconds
  checks_ephemeral_storage_mb = var.checks_ephemeral_storage_mb
  checks_max_shrink_percent   = var.checks_max_shrink_percent
  checks_min_rows_for_shrink  = var.checks_min_rows_for_shrink
  checks_date_min             = var.checks_date_min
  checks_date_max             = var.checks_date_max
}

module "catalog" {
  source = "../../services/catalog"

  environment    = var.environment
  results_bucket = module.storage.athena_results_bucket
  kms_key_arn    = module.storage.kms_key_arn

  analysts_query_limit_bytes = var.analysts_query_limit_bytes
  pipeline_query_limit_bytes = var.pipeline_query_limit_bytes
  daily_scan_alarm_bytes     = var.athena_daily_scan_alarm_bytes
  pipeline_topic_arn         = module.notifications.pipeline_topic_arn
}

# The marts views (#93): one Glue view per pair of files in
# services/marts/views. Into the catalog's "marts" database.
module "marts" {
  source = "../../services/marts"

  database = module.catalog.database_names["marts"]
}

# The "primary" Athena workgroup already exists (AWS creates it), so
# Terraform takes it over instead of creating it. CI applies this.
import {
  to = module.catalog.aws_athena_workgroup.primary[0]
  id = "primary"
}

# Winelake Reports (services/reports): the sign-in, the hosted agent and the
# web page. The groups and the group lookup role come from jury_access: the
# jury's two accounts are the reports users. Sign-in needs the Identity Center
# SAML app, made by hand (docs/reports-sign-in.md); until its metadata URL is
# set, only the pool, the page, the image repository and the roles exist.
module "reports" {
  source = "../../services/reports"

  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }

  environment         = var.environment
  bucket_prefix       = var.bucket_prefix
  domain_prefix       = var.reports_domain_prefix
  saml_metadata_url   = var.reports_saml_metadata_url
  callback_urls       = var.reports_callback_urls
  logout_urls         = var.reports_logout_urls
  web_bucket_name     = var.reports_web_bucket_name
  web_domain_name     = ""
  web_domain_attached = false
  log_retention_days  = var.reports_log_retention_days

  curated_bucket_arn        = module.storage.curated_bucket_arn
  athena_results_bucket_arn = module.storage.athena_results_bucket_arn
  kms_key_arn               = module.storage.kms_key_arn
  workgroups                = module.catalog.reports_workgroups
  pii_database              = module.catalog.pii_database_name
  store_bucket              = module.storage.reports_bucket
  store_bucket_arn          = module.storage.reports_bucket_arn
  retention_days            = var.reports_retention_days
  user_monthly_limit_usd    = var.reports_user_monthly_limit_usd
  model_prices              = var.reports_model_prices

  model_id              = var.reports_model_id
  group_lookup_role_arn = module.jury_access.group_lookup_role_arn
  identity_store_id     = module.jury_access.identity_store_id
  group_ids             = module.jury_access.reports_group_ids
  agent_images_to_keep  = var.reports_agent_images_to_keep
  agent_log_group_name  = var.reports_agent_log_group_name
}

# Malware scan of the nightly upload (#120): the plan on landing and its role.
module "malware_scan" {
  source = "../../services/malware_scan"

  environment        = var.environment
  landing_bucket     = module.storage.landing_bucket
  landing_bucket_arn = module.storage.landing_bucket_arn
  kms_key_arn        = module.storage.kms_key_arn
}

# Test accounts for the jury (John Atanasov tournament): one Identity Center
# user per role, read-only in Athena. Passwords are made by hand.
module "jury_access" {
  source = "../../services/jury_access"

  environment               = var.environment
  users                     = var.jury_users
  curated_bucket_arn        = module.storage.curated_bucket_arn
  athena_results_bucket_arn = module.storage.athena_results_bucket_arn
  kms_key_arn               = module.storage.kms_key_arn
  pii_database              = module.catalog.pii_database_name
}
