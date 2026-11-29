variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "images_to_keep" {
  description = "How many tagged images the repository keeps. Older ones are deleted by the lifecycle policy."
  type        = number
}

variable "name_prefix" {
  description = "Put in front of every name that has to be unique in the account. Empty in winelake's own account, \"winelake-\" next to another lake."
  type        = string
  default     = ""
}
