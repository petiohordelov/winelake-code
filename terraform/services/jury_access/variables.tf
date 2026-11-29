variable "environment" {
  description = "Environment name (dev)."
  type        = string
}

variable "users" {
  description = "The jury's test accounts in Identity Center, one per role: analyst (general data only) and personal_data (also curated_pii). The e-mail must be unique in the identity store; nothing is sent to it, the password is made by hand in the console."
  type = map(object({
    user_name   = string
    given_name  = string
    family_name = string
    email       = string
  }))

  validation {
    condition     = length(setsubtract(keys(var.users), ["analyst", "personal_data"])) == 0
    error_message = "users may only have the keys analyst and personal_data."
  }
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

variable "pii_database" {
  description = "Glue database of the personal-data tables (curated_pii)."
  type        = string
}

variable "pii_prefix" {
  description = "Prefix in the curated bucket that holds the personal-data tables."
  type        = string
  default     = "pii"
}

variable "session_duration" {
  description = "How long a console session lasts (ISO 8601)."
  type        = string
  default     = "PT4H"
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
