# Sign-in for Winelake Reports (#124, docs/project AI_REPORTS_BUILD_PLAN Task 2).
#
# Identity Center (SAML app "Winelake Reports") -> this Cognito user pool (SAML
# identity provider) -> the page gets a Cognito access token -> the agent on
# AgentCore checks it (custom JWT authorizer, Task 4).
#
# Who may sign in is decided in Identity Center: only groups assigned to the
# SAML app (the organization's foundations repository, reports.tf) get an assertion. Nobody signs up here
# and nobody has a password here.
#
# Two steps, because the Identity Center SAML app can only be made by hand and
# needs this pool's ACS URL and audience (outputs saml_acs_url and
# saml_audience). Step 1: pool, domain, token Lambda. Step 2: the app's
# metadata URL goes into saml_metadata_url, which creates the SAML provider and
# the app client.

locals {
  saml_provider_name = "IdentityCenter"
  saml_enabled       = var.saml_metadata_url != ""
  # Cognito's own users instead of Identity Center (no Identity Center in
  # the account: winelake next to another lake).
  native_sign_in  = length(var.cognito_users) > 0
  sign_in_enabled = local.saml_enabled || local.native_sign_in
}

resource "aws_cognito_user_pool" "reports" {
  name = "${var.bucket_prefix}-${var.environment}-reports"

  # Essentials, not Lite: only Essentials lets the pre token Lambda add a
  # claim to the access token. Federated users: the first 50 a month are free
  # on every tier, and we have 2-3.
  user_pool_tier      = "ESSENTIALS"
  deletion_protection = "ACTIVE"

  # Self sign-up off: users only come in through Identity Center.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  # No local passwords to recover. MFA is Identity Center's (enforced there).
  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }

  lambda_config {
    pre_token_generation_config {
      lambda_arn     = aws_lambda_function.token.arn
      lambda_version = "V2_0"
    }
  }
}

# The hosted sign-in endpoints (/oauth2/authorize, /oauth2/token, the SAML
# ACS URL). Classic hosted UI: the page sends identity_provider=IdentityCenter,
# so the user goes straight to Identity Center and never sees a Cognito form.
resource "aws_cognito_user_pool_domain" "reports" {
  domain                = var.domain_prefix
  user_pool_id          = aws_cognito_user_pool.reports.id
  managed_login_version = 1
}

resource "aws_cognito_identity_provider" "identity_center" {
  count = local.saml_enabled ? 1 : 0

  user_pool_id  = aws_cognito_user_pool.reports.id
  provider_name = local.saml_provider_name
  provider_type = "SAML"

  provider_details = {
    MetadataURL = var.saml_metadata_url
  }

  # "email" is the attribute name set in the Identity Center app's attribute
  # mappings (email -> ${user:email}). Written on every sign-in.
  attribute_mapping = {
    email = "email"
  }

  # Cognito adds these three to provider_details itself (read from the
  # metadata); without this every plan wants to remove them. MetadataURL is
  # still watched.
  lifecycle {
    ignore_changes = [
      provider_details["ActiveEncryptionCertificate"],
      provider_details["SLORedirectBindingURI"],
      provider_details["SSORedirectBindingURI"],
    ]
  }
}

# The page's client: public (no secret, it runs in the browser), code flow.
# Cognito accepts PKCE on the code flow but cannot require it, so the page
# always sends a code_challenge (web/reports/app.mjs).
resource "aws_cognito_user_pool_client" "web" {
  count = local.sign_in_enabled ? 1 : 0

  name         = "reports-web"
  user_pool_id = aws_cognito_user_pool.reports.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  # No aws.cognito.signin.user.admin: with it a user could change their own
  # e-mail attribute through the Cognito API, and the e-mail is who they are
  # to the agent.
  allowed_oauth_scopes         = ["openid", "email"]
  supported_identity_providers = local.native_sign_in ? ["COGNITO"] : [aws_cognito_identity_provider.identity_center[0].provider_name]
  # The page's addresses (web.tf: its own name once attached, and the
  # CloudFront one), plus whatever the environment adds (dev: localhost, for
  # tools/reports_web/serve.py).
  callback_urls = distinct(concat([local.web_url, local.web_cloudfront_url], var.callback_urls))
  logout_urls   = distinct(concat([local.web_url, local.web_cloudfront_url], var.logout_urls))

  # Only refresh; sign-in itself is the hosted OAuth flow, never a password.
  explicit_auth_flows           = ["ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  # A work day on the refresh token; access and ID tokens an hour. Removing
  # someone in Identity Center stops new sign-ins at once and the group
  # lookup (15-minute cache, Task 3) stops their queries.
  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 12
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "hours"
  }

  # The SAML-mapped attribute must be writable by the client or federation
  # fails; only Cognito itself writes it (no user.admin scope, see above).
  # The email scope covers email and email_verified; without read access to
  # both, /oauth2/token answers invalid_grant.
  read_attributes  = ["email", "email_verified"]
  write_attributes = ["email"]
}
