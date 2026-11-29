output "uploader_user_name" {
  description = "IAM user the ERP owners' upload job signs in as."
  value       = aws_iam_user.uploader.name
}

output "uploader_user_arn" {
  description = "ARN of the upload user."
  value       = aws_iam_user.uploader.arn
}
