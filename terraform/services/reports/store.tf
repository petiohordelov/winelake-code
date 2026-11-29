# Conversations and saved reports (docs/project/AI_REPORTS_BUILD_PLAN.md,
# Task 5; the code is src/reports_agent/store.py). The content is in the
# bucket winelake-<env>-reports (services/storage, so it gets the lake
# bucket baseline, access logging and the DataLakeProtection SCP); this
# table is the index: one row per conversation and per report, under the
# user's e-mail.
#
# Kept one year: every row carries expires_at (epoch seconds), pushed a year
# forward on every message of a conversation, and DynamoDB's TTL deletes the
# row once it has passed. The bucket's lifecycle does the same for the
# content.

# No point-in-time recovery, on purpose: it would keep every deleted row for
# 35 more days, and "delete" in this app has to mean deleted (plan, Task 5).
# Nothing here is the only copy of business data: the numbers are in the
# lake, a lost conversation is asked again.
#
# Encrypted with DynamoDB's own (AWS-owned) key, not the lake key. With a
# customer-managed key, changing the table's TTL needs kms:Decrypt from the
# caller, and CI is denied that by its guardrails (bootstrap,
# DenyDecrypt); allowing it through DynamoDB would let CI read the rows
# (first apply, 15.11.2026). The rows are only the index (e-mail, title,
# dates); the content is in the reports bucket under the lake key.
#trivy:ignore:AWS-0024
#trivy:ignore:AWS-0025
resource "aws_dynamodb_table" "store" {
  name         = "${var.bucket_prefix}-${var.environment}-reports"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user"
  range_key    = "item"

  attribute {
    name = "user"
    type = "S"
  }

  # c#<conversation id> or r#<report id>
  attribute {
    name = "item"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  deletion_protection_enabled = true

  lifecycle {
    prevent_destroy = true
  }
}

# What the agent may do with the store: read and write objects only under
# users/ in the bucket, list their versions to delete every one of them, and
# the item calls on the table. No Scan: the agent always knows whose rows it
# wants.
data "aws_iam_policy_document" "store" {
  statement {
    sid = "StoreObjects"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:DeleteObjectVersion",
    ]
    resources = ["${var.store_bucket_arn}/users/*"]
  }

  statement {
    sid       = "StoreListVersions"
    actions   = ["s3:ListBucketVersions"]
    resources = [var.store_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["users/*"]
    }
  }

  statement {
    sid = "StoreIndex"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem", # the per-user token counters: an atomic ADD (#127)
      "dynamodb:DeleteItem",
      "dynamodb:Query",
    ]
    resources = [aws_dynamodb_table.store.arn]
  }

  # The bucket is encrypted with the lake key; the agent uses it only
  # through S3.
  statement {
    sid       = "StoreKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "agent_store" {
  name   = "reports-agent-store"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.store.json
}
