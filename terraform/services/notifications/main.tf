# Notifications for the pipeline (docs/architecture.md §5.3). Two topics,
# different audiences: "delivery" tells the ERP owners (and the data team)
# when the nightly export didn't arrive; "pipeline" tells the data team only
# when an ingest run itself failed, since the ERP owners can't act on a
# transform bug.

# No KMS key on these topics, on purpose. The messages say "the export for
# date X did not arrive" or "this run failed" -- no ERP data -- and they
# leave AWS as plain e-mail anyway, so encrypting them at rest inside SNS
# protects next to nothing. A customer-managed key would also mean every
# AWS service that publishes here on its own (a CloudWatch alarm, an
# EventBridge rule) has to be written into the key policy.
#
# The rule that follows from this: never put personal data or anything from
# the export into a notification. Dates, table names and counts only.

# There used to be a key. It is dropped from Terraform without being
# destroyed -- CI is not allowed to delete KMS keys (DataLakeProtection
# SCP), an administrator schedules the deletion by hand.
removed {
  from = aws_kms_key.notifications

  lifecycle {
    destroy = false
  }
}

#trivy:ignore:AWS-0095
resource "aws_sns_topic" "delivery" {
  name = "${var.bucket_prefix}-${var.environment}-delivery"
}

#trivy:ignore:AWS-0095
resource "aws_sns_topic" "pipeline" {
  name = "${var.bucket_prefix}-${var.environment}-pipeline"
}

# Email subscriptions. Each one starts in "PendingConfirmation" -- AWS
# emails the address a confirmation link, and Terraform cannot click it
# on their behalf. Nothing arrives at that address until a human does.

resource "aws_sns_topic_subscription" "delivery_email" {
  for_each = toset(var.delivery_topic_subscribers)

  topic_arn = aws_sns_topic.delivery.arn
  protocol  = "email"
  endpoint  = each.value
}

resource "aws_sns_topic_subscription" "pipeline_email" {
  for_each = toset(var.pipeline_topic_subscribers)

  topic_arn = aws_sns_topic.pipeline.arn
  protocol  = "email"
  endpoint  = each.value
}

# People who should hear about a failed night but not get the "loaded" mail
# every night or our alarms: the ERP owners. The state machine marks its
# failure mail with the message attribute kind = failure; a subscription with
# this filter gets only those. Everything else on the topic (the loaded mail,
# CloudWatch alarms) has no such attribute, so it never reaches them.
resource "aws_sns_topic_subscription" "pipeline_failure_email" {
  for_each = toset(var.pipeline_failure_subscribers)

  topic_arn     = aws_sns_topic.pipeline.arn
  protocol      = "email"
  endpoint      = each.value
  filter_policy = jsonencode({ kind = ["failure"] })
}

# Who may use the pipeline topic. Setting a topic policy REPLACES the
# default one AWS gives every topic, so the first statement writes the
# default back: this account keeps the same actions it had before (CI,
# the watchdog). The second lets CloudWatch alarms publish -- an alarm
# publishes as the cloudwatch.amazonaws.com service, not with a role, so
# only a resource policy can allow it. aws:SourceAccount limits that to
# alarms in this account.
data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "pipeline_topic" {
  statement {
    sid = "AccountOwner"
    actions = [
      "SNS:AddPermission",
      "SNS:DeleteTopic",
      "SNS:GetTopicAttributes",
      "SNS:ListSubscriptionsByTopic",
      "SNS:Publish",
      "SNS:RemovePermission",
      "SNS:SetTopicAttributes",
      "SNS:Subscribe",
    ]
    resources = [aws_sns_topic.pipeline.arn]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchAlarms"
    actions   = ["SNS:Publish"]
    resources = [aws_sns_topic.pipeline.arn]

    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "pipeline" {
  arn    = aws_sns_topic.pipeline.arn
  policy = data.aws_iam_policy_document.pipeline_topic.json
}
