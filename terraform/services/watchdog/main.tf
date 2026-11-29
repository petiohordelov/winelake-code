# Watchdog: a scheduled Lambda that checks every morning whether last
# night's ERP export arrived, and alerts the "delivery" SNS topic if not
# (docs/architecture.md Sec 5.3, docs/onboarding.md task 6).

data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
}

# The identity the Lambda runs as. Nothing implicit: it can do exactly
# what the policy below grants, nothing more.
resource "aws_iam_role" "watchdog" {
  name                 = "${var.name_prefix}watchdog-lambda"
  path                 = var.iam_path
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

data "aws_iam_policy_document" "watchdog" {
  # The handler calls ListObjectsV2 with the export's exact key as the
  # prefix, not HeadObject -- HeadObject needs s3:GetObject (S3 has no
  # separate "head" permission, head and get share one), which would let
  # this role read the object's content. A list call needs only
  # s3:ListBucket and never touches the content, and the s3:prefix
  # condition below means it can only ever list under incoming/, nothing
  # else in the bucket. No kms:Decrypt statement either, on purpose: this
  # role never reads an object body, so it never needs the lake KMS key.
  statement {
    sid = "CheckLanding"

    actions   = ["s3:ListBucket"]
    resources = [var.landing_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["incoming/*"]
    }
  }

  # The scan result tag of tonight's export (#120): tags only, never the
  # content, and no KMS key needed. Without it the watchdog cannot tell an
  # export whose scan never reported (no ingest run, no mail) from a good one.
  statement {
    sid       = "ReadScanTag"
    actions   = ["s3:GetObjectTagging"]
    resources = ["${var.landing_bucket_arn}/incoming/dt=*/export.zip"]
  }

  statement {
    sid       = "PublishDeliveryAlert"
    actions   = ["sns:Publish"]
    resources = [var.delivery_topic_arn]
  }

  # An export that arrived but was not scanned is ours to fix, not the ERP
  # owners': that mail goes to the pipeline topic.
  statement {
    sid       = "PublishScanAlert"
    actions   = ["sns:Publish"]
    resources = [var.pipeline_topic_arn]
  }

  # Lambda's default execution role would auto-create this log group with
  # no retention limit (logs kept forever). We create it ourselves below
  # with an explicit retention instead, so this grants only writing to
  # that specific, already-created log group -- not logs:CreateLogGroup.
  statement {
    sid = "WriteOwnLogs"

    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]

    resources = ["${aws_cloudwatch_log_group.watchdog.arn}:*"]
  }
}

resource "aws_iam_role_policy" "watchdog" {
  name   = "watchdog-permissions"
  role   = aws_iam_role.watchdog.id
  policy = data.aws_iam_policy_document.watchdog.json
}

# Created explicitly (instead of letting Lambda auto-create it) so we
# control how long logs are kept -- otherwise CloudWatch Logs keeps them
# forever by default.
resource "aws_cloudwatch_log_group" "watchdog" {
  name              = "/aws/lambda/${var.name_prefix}watchdog-${var.environment}"
  retention_in_days = var.log_retention_days
}

# Zips src/watchdog/handler.py at plan/apply time -- no separate build
# step, Terraform does the packaging itself.
data "archive_file" "watchdog" {
  type             = "zip"
  source_file      = "${path.module}/../../../src/watchdog/handler.py"
  output_path      = "${path.module}/watchdog.zip"
  output_file_mode = "0644"
}

resource "aws_lambda_function" "watchdog" {
  function_name = "${var.name_prefix}watchdog-${var.environment}"
  role          = aws_iam_role.watchdog.arn

  filename         = data.archive_file.watchdog.output_path
  source_code_hash = data.archive_file.watchdog.output_base64sha256

  handler = "handler.lambda_handler"
  runtime = "python3.14"

  timeout     = 30
  memory_size = 128

  environment {
    variables = {
      LANDING_BUCKET     = var.landing_bucket
      DELIVERY_TOPIC_ARN = var.delivery_topic_arn
      PIPELINE_TOPIC_ARN = var.pipeline_topic_arn
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.watchdog,
    aws_iam_role_policy.watchdog,
  ]
}

# EventBridge Scheduler: the "alarm clock" that actually calls the Lambda
# every morning. Needs its own role, separate from the Lambda's own role
# above -- that one governs what the Lambda can do once running; this one
# governs who is allowed to START it.
resource "aws_iam_role" "watchdog_scheduler" {
  name                 = "${var.name_prefix}watchdog-scheduler"
  path                 = var.iam_path
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

data "aws_iam_policy_document" "watchdog_scheduler" {
  statement {
    sid       = "InvokeWatchdog"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.watchdog.arn]
  }
}

resource "aws_iam_role_policy" "watchdog_scheduler" {
  name   = "invoke-watchdog"
  role   = aws_iam_role.watchdog_scheduler.id
  policy = data.aws_iam_policy_document.watchdog_scheduler.json
}

# schedule_expression_timezone makes this fire at 06:00 Sofia LOCAL time,
# correctly through the EET/EEST (summer/winter) switch -- the old
# EventBridge Rule + cron would always mean 06:00 UTC, which drifts to
# 07:00 or 09:00 Sofia time depending on the season.
resource "aws_scheduler_schedule" "watchdog" {
  name  = "${var.name_prefix}watchdog-daily-check-${var.environment}"
  state = var.schedule_state

  schedule_expression          = "cron(0 6 * * ? *)"
  schedule_expression_timezone = "Europe/Sofia"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.watchdog.arn
    role_arn = aws_iam_role.watchdog_scheduler.arn
  }
}

# Alarm when the watchdog itself fails: a crash, or an S3/SNS call that is
# refused (the handler does not catch exceptions, so every failure counts
# in Errors). It notifies the "pipeline" topic -- that is for the data team,
# the ERP owners can't fix our Lambda. The description goes out as plain
# e-mail, so it names the function and the log group, nothing else.
resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name        = "${var.name_prefix}watchdog-${var.environment}-errors"
  alarm_description = "The watchdog Lambda ${var.name_prefix}watchdog-${var.environment} failed. See its logs in /aws/lambda/${var.name_prefix}watchdog-${var.environment}."

  namespace   = "AWS/Lambda"
  metric_name = "Errors"
  dimensions = {
    FunctionName = aws_lambda_function.watchdog.function_name
  }

  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"

  # The Lambda runs once a day, so most 5-minute periods have no data.
  # No data means "nothing failed", not "alarm".
  treat_missing_data = "notBreaching"

  alarm_actions = [var.pipeline_topic_arn]
}
