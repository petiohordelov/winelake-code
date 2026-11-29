output "database_names" {
  description = "Glue database names, keyed by zone."
  value       = { for k, db in aws_glue_catalog_database.zone : k => db.name }
}

output "pipeline_workgroup" {
  description = "Name of the Athena workgroup the pipeline's queries run in."
  value       = aws_athena_workgroup.pipeline.name
}

output "pipeline_workgroup_arn" {
  description = "ARN of the Athena workgroup the pipeline's queries run in."
  value       = aws_athena_workgroup.pipeline.arn
}

output "reports_workgroups" {
  description = "Athena workgroups of Winelake Reports: name keyed by access level (general, personal_data)."
  value = {
    general       = aws_athena_workgroup.reports["reports"].name
    personal_data = aws_athena_workgroup.reports["reports-pii"].name
  }
}

output "pii_database_name" {
  description = "Glue database of the personal-data tables in curated."
  value       = aws_glue_catalog_database.curated_pii.name
}
