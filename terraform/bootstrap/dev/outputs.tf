output "state_bucket" {
  description = "Terraform state bucket for stacks in this account."
  value       = aws_s3_bucket.tfstate.id
}

output "plan_role_arn" {
  description = "Role assumed by the pull request workflow."
  value       = aws_iam_role.plan.arn
}

output "deploy_role_arn" {
  description = "Role assumed by the apply workflow on main."
  value       = aws_iam_role.deploy.arn
}

output "workload_boundary_arn" {
  description = "Set this as permissions_boundary on every role created under /datalake/."
  value       = aws_iam_policy.workload_boundary.arn
}
