variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "bucket_prefix" {
  description = "Name prefix shared by all lake resources."
  type        = string
}

variable "delivery_topic_subscribers" {
  description = "Email addresses notified when the nightly export doesn't arrive (ERP owners + the data team)."
  type        = list(string)
}

variable "pipeline_topic_subscribers" {
  description = "Email addresses that get everything on the pipeline topic: failed nights, the nightly loaded mail, alarms (the data team only)."
  type        = list(string)
}

variable "pipeline_failure_subscribers" {
  description = "Email addresses that get only the failed-night mail from the pipeline topic, not the nightly loaded mail or alarms (the ERP owners)."
  type        = list(string)
  default     = []
}
