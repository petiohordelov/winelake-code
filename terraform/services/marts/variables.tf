variable "database" {
  description = "Glue database the views go into (the catalog's \"marts\")."
  type        = string
}

variable "db_prefix" {
  description = "Put in front of the database names the views read (winelake_curated). Empty in winelake's own account."
  type        = string
  default     = ""
}
