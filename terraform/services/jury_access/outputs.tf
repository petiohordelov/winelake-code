output "user_names" {
  description = "The jury's Identity Center user names, per role."
  value       = { for k, u in aws_identitystore_user.jury : k => u.user_name }
}

output "identity_store_id" {
  description = "The Identity Center identity store of this account."
  value       = local.identity_store_id
}

output "reports_group_ids" {
  description = "Group ids for the reports agent: analysts and personal_data."
  value = {
    analysts      = aws_identitystore_group.jury["analyst"].group_id
    personal_data = aws_identitystore_group.jury["personal_data"].group_id
  }
}

output "group_lookup_role_arn" {
  description = "The role the reports agent assumes to read group membership."
  value       = aws_iam_role.group_lookup.arn
}
