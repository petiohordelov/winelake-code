output "landing_bucket" {
  description = "Where the nightly ERP export is uploaded."
  value       = module.storage.landing_bucket
}

output "kms_key_arn" {
  description = "KMS key that encrypts the lake buckets."
  value       = module.storage.kms_key_arn
}

output "erp_uploader_user" {
  description = "IAM user the ERP owners' nightly upload signs in as."
  value       = module.erp_upload.uploader_user_name
}

output "duckdb_image_uri" {
  description = "The DuckDB image the Lambdas run: <repository>@<digest>, or <repository>:<tag> before that tag is pushed."
  value       = module.images.image_uri
}

output "duckdb_image_tag" {
  description = "Tag of the DuckDB image for this code; must equal what images/duckdb/image_tag.py prints."
  value       = module.images.image_tag
}

output "raw_dr_bucket" {
  description = "The backup of raw in the second region."
  value       = module.raw_backup.bucket
}

output "raw_dr_kms_key_arn" {
  description = "KMS key in the second region that encrypts raw-dr."
  value       = module.raw_backup.kms_key_arn
}


output "jury_user_names" {
  description = "The jury's Identity Center user names, per role."
  value       = module.jury_access.user_names
}

output "reports_saml_acs_url" {
  description = "ACS URL for the Identity Center SAML app (docs/reports-sign-in.md)."
  value       = module.reports.saml_acs_url
}

output "reports_saml_audience" {
  description = "SAML audience for the Identity Center SAML app."
  value       = module.reports.saml_audience
}

output "reports_url" {
  description = "Address of the reports page."
  value       = module.reports.web_url
}

output "reports_agent_repository" {
  description = "ECR repository of the reports agent image."
  value       = module.reports.agent_repository_name
}

output "reports_agent_image_tag" {
  description = "Tag the agent image must be pushed with for this code."
  value       = module.reports.agent_image_tag
}

output "reports_agent_runtime_arn" {
  description = "The reports agent's runtime; empty until the SAML app is set."
  value       = module.reports.agent_runtime_arn
}
