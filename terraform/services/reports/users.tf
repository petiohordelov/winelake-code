# Cognito's own users, for an account without Identity Center (winelake next
# to another lake): the jury's two accounts. Their passwords come from a
# GitHub secret (TF_VAR_cognito_user_passwords), never from git.

resource "aws_cognito_user_group" "access" {
  for_each = local.native_sign_in ? toset(["analysts", "personal-data"]) : toset([])

  name         = each.key
  user_pool_id = aws_cognito_user_pool.reports.id
}

resource "aws_cognito_user" "native" {
  for_each = var.cognito_users

  user_pool_id   = aws_cognito_user_pool.reports.id
  username       = each.key
  password       = var.cognito_user_passwords[each.key]
  message_action = "SUPPRESS"

  attributes = {
    email          = each.value.email
    email_verified = true
    name           = each.value.name
  }
}

resource "aws_cognito_user_in_group" "native" {
  for_each = var.cognito_users

  user_pool_id = aws_cognito_user_pool.reports.id
  group_name   = aws_cognito_user_group.access[each.value.group].name
  username     = aws_cognito_user.native[each.key].username
}
