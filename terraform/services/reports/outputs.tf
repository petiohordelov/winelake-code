output "user_pool_id" {
  description = "The reports user pool."
  value       = aws_cognito_user_pool.reports.id
}

output "issuer_url" {
  description = "Token issuer; <issuer>/.well-known/openid-configuration is the discovery URL for the agent's JWT authorizer."
  value       = "https://cognito-idp.${data.aws_region.current.region}.amazonaws.com/${aws_cognito_user_pool.reports.id}"
}

output "hosted_domain" {
  description = "The hosted sign-in domain (authorize and token endpoints)."
  value       = "https://${aws_cognito_user_pool_domain.reports.domain}.auth.${data.aws_region.current.region}.amazoncognito.com"
}

output "saml_acs_url" {
  description = "For the Identity Center SAML app: Application ACS URL."
  value       = "https://${aws_cognito_user_pool_domain.reports.domain}.auth.${data.aws_region.current.region}.amazoncognito.com/saml2/idpresponse"
}

output "saml_audience" {
  description = "For the Identity Center SAML app: Application SAML audience."
  value       = "urn:amazon:cognito:sp:${aws_cognito_user_pool.reports.id}"
}

output "web_client_id" {
  description = "The page's app client; empty until saml_metadata_url is set."
  value       = one(aws_cognito_user_pool_client.web[*].id)
}

output "user_role_arns" {
  description = "Roles the agent assumes per access level (general, personal_data) to query as the user."
  value       = { for level, role in aws_iam_role.user : level => role.arn }
}

output "agent_runtime_arn" {
  description = "The agent's runtime; the page calls its invocations endpoint. Empty until saml_metadata_url is set."
  value       = one(aws_bedrockagentcore_agent_runtime.agent[*].agent_runtime_arn)
}

output "agent_role_arn" {
  description = "The role the agent runs as."
  value       = aws_iam_role.agent.arn
}

output "agent_repository_name" {
  description = "ECR repository of the agent image."
  value       = aws_ecr_repository.agent.name
}

output "agent_image_tag" {
  description = "Tag of the agent image for this code; must equal what image_tag.py prints for src/reports_agent/image-inputs.txt."
  value       = local.agent_image_tag
}

output "agent_image_uri" {
  description = "The image the runtime runs: <repository>@<digest>, or <repository>:<tag> before that tag is pushed."
  value       = local.agent_image_uri
}

output "store_table_name" {
  description = "The index of conversations and saved reports."
  value       = aws_dynamodb_table.store.name
}

output "web_url" {
  description = "Address of the reports page."
  value       = local.web_url
}

output "web_cloudfront_domain" {
  description = "The distribution's own address: the target of the alias record for the page's name (the organization's foundations repository, networking/, cloudfront_aliases)."
  value       = aws_cloudfront_distribution.web.domain_name
}

output "web_certificate_validation" {
  description = "The DNS record ACM asks for before it issues the page's certificate, as name => value for certificate_validations in the organization's foundations repository, networking/. Empty without web_domain_name."
  value = {
    for o in flatten(aws_acm_certificate.web[*].domain_validation_options) :
    o.resource_record_name => o.resource_record_value
  }
}

output "web_bucket" {
  description = "Bucket of the page's static files."
  value       = aws_s3_bucket.web.bucket
}
