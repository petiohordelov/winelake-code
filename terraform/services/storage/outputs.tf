output "kms_key_arn" {
  description = "KMS key that encrypts the lake buckets."
  value       = aws_kms_key.lake.arn
}

output "landing_bucket" {
  description = "Name of the landing bucket."
  value       = module.landing.id
}

output "landing_bucket_arn" {
  description = "ARN of the landing bucket."
  value       = module.landing.arn
}

output "athena_results_bucket" {
  description = "Name of the bucket where Athena writes query results."
  value       = module.athena_results.id
}

output "raw_bucket" {
  description = "Name of the raw bucket."
  value       = module.raw.id
}

output "raw_bucket_arn" {
  description = "ARN of the raw bucket."
  value       = module.raw.arn
}

output "stage_bucket" {
  description = "Name of the stage bucket."
  value       = module.stage.id
}

output "stage_bucket_arn" {
  description = "ARN of the stage bucket."
  value       = module.stage.arn
}

output "curated_bucket" {
  description = "Name of the curated bucket."
  value       = module.curated.id
}

output "curated_bucket_arn" {
  description = "ARN of the curated bucket."
  value       = module.curated.arn
}

output "athena_results_bucket_arn" {
  description = "ARN of the bucket where Athena writes query results."
  value       = module.athena_results.arn
}

output "erasure_list_key" {
  description = "Key of the erasure list in the curated bucket (#148)."
  value       = var.erasure_list_key
}

output "reports_bucket" {
  description = "Name of the bucket of Winelake Reports' conversations and saved reports."
  value       = module.reports.id
}

output "reports_bucket_arn" {
  description = "ARN of the bucket of Winelake Reports' conversations and saved reports."
  value       = module.reports.arn
}
