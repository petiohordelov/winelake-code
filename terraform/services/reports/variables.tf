variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "bucket_prefix" {
  description = "Name prefix shared by all lake resources."
  type        = string
}

variable "domain_prefix" {
  description = "Cognito hosted domain prefix: <prefix>.auth.<region>.amazoncognito.com. Unique per region across AWS."
  type        = string
}

variable "saml_metadata_url" {
  description = "Metadata URL of the Identity Center SAML application \"Winelake Reports\" for this environment. Empty until that app is made by hand in the console; the SAML provider and the app client are created once it is set."
  type        = string

  validation {
    condition     = var.saml_metadata_url == "" || startswith(var.saml_metadata_url, "https://portal.sso.")
    error_message = "Use the Identity Center application's metadata URL (https://portal.sso.<region>.amazonaws.com/saml/metadata/...), or leave it empty."
  }
}

variable "callback_urls" {
  description = "Where Cognito may send the user back after sign-in, besides the page itself (its CloudFront address is always allowed)."
  type        = list(string)
}

variable "logout_urls" {
  description = "Where Cognito may send the user after sign-out, besides the page itself."
  type        = list(string)
}

variable "web_bucket_name" {
  description = "Bucket of the page's static files (web/reports). Not a lake bucket: no data in it, so no winelake- prefix."
  type        = string

  validation {
    condition     = !startswith(var.web_bucket_name, var.guarded_bucket_prefix)
    error_message = "The page's bucket must not carry the prefix of the buckets CI may not read: Terraform manages these files."
  }
}

variable "web_domain_name" {
  description = "The page's own address, for example reports.dev.apps.example.com. Empty: the page is reached only at its CloudFront address. Setting it makes the certificate; the address is switched on by web_domain_attached."
  type        = string

  validation {
    condition     = var.web_domain_name == "" || can(regex("^[a-z0-9-]+(\\.[a-z0-9-]+)+$", var.web_domain_name))
    error_message = "Give a host name in lower case without https:// or a trailing dot, or leave it empty."
  }
}

variable "web_domain_attached" {
  description = "Put web_domain_name on the CloudFront distribution and make it the page's address for sign-in. Only after the certificate is issued, which needs its validation record in the apps.example.com zone (the organization's foundations repository, networking/)."
  type        = bool

  validation {
    condition     = !var.web_domain_attached || var.web_domain_name != ""
    error_message = "web_domain_attached needs web_domain_name."
  }
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps the token Lambda's logs."
  type        = number
}

variable "curated_bucket_arn" {
  description = "The curated zone bucket; the marts are views over it."
  type        = string
}

variable "athena_results_bucket_arn" {
  description = "Where Athena writes query results, one prefix per workgroup."
  type        = string
}

variable "kms_key_arn" {
  description = "The lake key that encrypts curated and the query results."
  type        = string
}

variable "workgroups" {
  description = "Athena workgroup per access level (general, personal_data), from services/catalog."
  type        = map(string)

  validation {
    condition     = toset(keys(var.workgroups)) == toset(["general", "personal_data"])
    error_message = "Give exactly the keys general and personal_data."
  }
}

variable "pii_database" {
  description = "Glue database of the personal-data tables (curated_pii)."
  type        = string
}

variable "pii_prefix" {
  description = "Prefix in the curated bucket that holds the personal-data tables."
  type        = string
  default     = "pii"
}

variable "model_id" {
  description = "The EU inference profile the agent calls, for example eu.anthropic.claude-opus-4-6-v1. The agent role may invoke this model and no other."
  type        = string

  validation {
    condition     = startswith(var.model_id, "eu.anthropic.")
    error_message = "Use an EU inference profile of a Claude model (eu.anthropic....): data must not leave the EU."
  }
}

variable "group_lookup_role_arn" {
  description = "The read-only role in the management account that tells the agent which groups a user is in (the organization's foundations repository, foundations/reports.tf)."
  type        = string
}

variable "identity_store_id" {
  description = "The Identity Center identity store the users and groups live in."
  type        = string
}

variable "group_ids" {
  description = "Identity Center group ids: analysts (WinelakeAnalysts) and personal_data (WinelakePersonalData)."
  type        = map(string)

  validation {
    condition     = toset(keys(var.group_ids)) == toset(["analysts", "personal_data"])
    error_message = "Give exactly the keys analysts and personal_data."
  }
}

variable "agent_images_to_keep" {
  description = "How many agent images the ECR repository keeps."
  type        = number
}

variable "agent_log_group_name" {
  description = "The log group AgentCore created for the agent's runtime (/aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT). Empty until the runtime exists in this environment; then set it and add the import block."
  type        = string

  validation {
    condition     = var.agent_log_group_name == "" || startswith(var.agent_log_group_name, "/aws/bedrock-agentcore/runtimes/")
    error_message = "Use the runtime's own log group, /aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT, or leave it empty."
  }
}

variable "store_bucket" {
  description = "The bucket of conversations and saved reports (services/storage, winelake-<env>-reports)."
  type        = string
}

variable "store_bucket_arn" {
  description = "ARN of the bucket of conversations and saved reports."
  type        = string
}

variable "retention_days" {
  description = "How long a conversation (after its last message) and a saved report (after it was made) are kept. Must equal the reports bucket's expiration (storage reports_expiration_days)."
  type        = number
}

variable "user_monthly_limit_usd" {
  description = "What one user may spend on the model in a calendar month, in US dollars, as the agent estimates it from the token counts (src/reports_agent/usage.py). At the limit the user is stopped until the first of the next month. 0 = no cap."
  type        = number

  validation {
    condition     = var.user_monthly_limit_usd >= 0
    error_message = "user_monthly_limit_usd cannot be negative."
  }
}

variable "model_prices" {
  description = "The price of the model in model_id, in US dollars per million tokens, for the per-user estimate: input, output, cache_read and cache_write. Change it together with model_id."
  type = object({
    input       = number
    output      = number
    cache_read  = number
    cache_write = number
  })
}

variable "name_prefix" {
  description = "Put in front of every name that has to be unique in the account. Empty in winelake's own account, \"winelake-\" next to another lake."
  type        = string
  default     = ""
}

variable "db_prefix" {
  description = "Put in front of the Glue database names (winelake_curated). Empty in winelake's own account."
  type        = string
  default     = ""
}

variable "iam_path" {
  description = "IAM path of the roles this service creates."
  type        = string
  default     = "/datalake/"
}

variable "boundary_policy_name" {
  description = "Name of the permissions boundary policy under /github-actions/. Null means datalake-<environment>-workload-boundary."
  type        = string
  default     = null
}

variable "cognito_users" {
  description = "Cognito's own users, keyed by user name, when the account has no Identity Center: e-mail, display name and group (analysts or personal-data). Empty: sign-in through Identity Center."
  type = map(object({
    email = string
    name  = string
    group = string
  }))
  default = {}

  validation {
    condition     = alltrue([for u in values(var.cognito_users) : contains(["analysts", "personal-data"], u.group)])
    error_message = "group must be analysts or personal-data."
  }
}

variable "cognito_user_passwords" {
  description = "Password of each user in cognito_users, keyed by user name. From a GitHub secret, never committed."
  type        = map(string)
  default     = {}
  sensitive   = true
}

variable "guarded_bucket_prefix" {
  description = "Prefix of the buckets whose objects CI may not read (the guardrails of the account's CI roles). The page's bucket must not have it. winelake- in winelake's own account; yotovi-lake- next to the Yotovi lake."
  type        = string
  default     = "winelake-"
}
