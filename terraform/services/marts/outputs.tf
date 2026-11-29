output "view_names" {
  description = "Names of the views in the marts database."
  value       = sort(keys(aws_glue_catalog_table.view))
}
