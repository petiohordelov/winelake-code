output "repository_name" {
  description = "Name of the DuckDB image repository (CI pushes here)."
  value       = aws_ecr_repository.duckdb.name
}

output "image_tag" {
  description = "Tag of the image built from the code being planned (a hash of images/duckdb/inputs.txt)."
  value       = local.image_tag
}

output "image_uri" {
  description = "What a Lambda runs: <repository>@<digest>, or <repository>:<tag> while that tag is not pushed yet."
  value       = local.image_uri
}
