output "delivery_topic_arn" {
  description = "SNS topic that fires when the nightly export doesn't arrive."
  value       = aws_sns_topic.delivery.arn
}

output "pipeline_topic_arn" {
  description = "SNS topic that fires when an ingest pipeline run fails."
  value       = aws_sns_topic.pipeline.arn
}
