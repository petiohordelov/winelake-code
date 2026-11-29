output "bucket" {
  description = "Name of the raw-dr bucket in the second region."
  value       = module.raw_dr.id
}

output "kms_key_arn" {
  description = "KMS key in the second region that encrypts raw-dr."
  value       = aws_kms_key.dr.arn
}
