# The nightly pipeline (issue #71): when GuardDuty has scanned
# incoming/dt=<date>/export.zip in landing (#120), the state machine ingest-<env> runs validate -> archive ->
# transform for that date and mails the pipeline topic when a night fails,
# or succeeds with columns or values the registry does not expect yet.
# The definition, step by step, is in ingest.asl.json.

# S3 sends every event of the landing bucket to EventBridge's default bus.
# This is the bucket's only notification configuration: it had none before.
# Ingest no longer starts on these (#120). The malware protection plan's role
# turns the same setting on by itself; with both, the plan stays clean (the
# #228 dev test), so it stays exactly as it is.
resource "aws_s3_bucket_notification" "landing" {
  bucket      = var.landing_bucket
  eventbridge = true
}

# --- the state machine -------------------------------------------------------

resource "aws_iam_role" "ingest_sfn" {
  name                 = "${var.name_prefix}ingest-sfn"
  path                 = var.iam_path
  permissions_boundary = local.boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "states.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
    }]
  })
}

data "aws_iam_policy_document" "ingest_sfn" {
  # The three steps, nothing else. ":*" covers a version or alias of the same
  # function, which is how Step Functions may name it.
  statement {
    sid     = "RunTheSteps"
    actions = ["lambda:InvokeFunction"]
    resources = flatten([
      for f in [aws_lambda_function.validate, aws_lambda_function.archive, aws_lambda_function.transform, aws_lambda_function.checks, aws_lambda_function.merge] :
      [f.arn, "${f.arn}:*"]
    ])
  }

  # The pipeline topic has no KMS key (#27), so publishing needs nothing more.
  statement {
    sid       = "TellUs"
    actions   = ["sns:Publish"]
    resources = [var.pipeline_topic_arn]
  }
}

resource "aws_iam_role_policy" "ingest_sfn" {
  name   = "ingest-sfn-permissions"
  role   = aws_iam_role.ingest_sfn.id
  policy = data.aws_iam_policy_document.ingest_sfn.json
}

# No logging_configuration, on purpose: the workload boundary does not allow
# the log-delivery permissions, and the execution history is enough for now.
resource "aws_sfn_state_machine" "ingest" {
  name     = "${var.name_prefix}ingest-${var.environment}"
  type     = "STANDARD"
  role_arn = aws_iam_role.ingest_sfn.arn

  definition = jsonencode(jsondecode(templatefile("${path.module}/ingest.asl.json", {
    environment   = var.environment
    validate_arn  = aws_lambda_function.validate.arn
    archive_arn   = aws_lambda_function.archive.arn
    transform_arn = aws_lambda_function.transform.arn
    checks_arn    = aws_lambda_function.checks.arn
    merge_arn     = aws_lambda_function.merge.arn
    topic_arn     = var.pipeline_topic_arn
  })))

  depends_on = [aws_iam_role_policy.ingest_sfn]
}

# --- what starts it ----------------------------------------------------------

# Ingest starts on GuardDuty's scan result for incoming/dt=<anything>/export.zip
# in our landing bucket (#120), not on the upload: the scan and the load no
# longer race. EVERY result starts a run, not only a clean one: validate fails
# anything but NO_THREATS_FOUND before it opens the zip, and the failure mail
# (kind = failure) reaches the ERP owners too. One rule, one mail path. A key
# with a strange date still starts a run; validate rejects the date.
# The plan scans all of incoming/ (services/malware_scan), so the test zips in
# incoming/scan-test/ are scanned but start nothing.
resource "aws_cloudwatch_event_rule" "export_arrived" {
  name        = "${var.name_prefix}ingest-export-arrived-${var.environment}"
  description = "GuardDuty scanned an export.zip in incoming/dt=<date>/: start ${var.name_prefix}ingest-${var.environment}."
  state       = var.rule_state

  event_pattern = jsonencode({
    source        = ["aws.guardduty"]
    "detail-type" = ["GuardDuty Malware Protection Object Scan Result"]
    detail = {
      s3ObjectDetails = {
        bucketName = [var.landing_bucket]
        objectKey  = [{ wildcard = "incoming/dt=*/export.zip" }]
      }
    }
  })
}

# EventBridge cannot cut a string, so it passes the key and GetDate takes the
# date out of it. It also passes the version GuardDuty scanned and the result:
# validate and archive read exactly that version, so a newer upload of the
# same date (not scanned yet) is never loaded by this run. EventBridge names
# every execution itself (a unique id), so a second upload of the same date
# always starts its own run; the last one wins (issue #71). statusReasons is
# GuardDuty's list of fixed words (for example PASSWORD_PROTECTED), or null.
resource "aws_cloudwatch_event_target" "start_ingest" {
  rule     = aws_cloudwatch_event_rule.export_arrived.name
  arn      = aws_sfn_state_machine.ingest.arn
  role_arn = aws_iam_role.ingest_events.arn

  input_transformer {
    input_paths = {
      key     = "$.detail.s3ObjectDetails.objectKey"
      version = "$.detail.s3ObjectDetails.versionId"
      status  = "$.detail.scanResultDetails.scanResultStatus"
      reasons = "$.detail.scanResultDetails.statusReasons"
    }
    input_template = "{\"key\": <key>, \"version_id\": <version>, \"scan\": {\"status\": <status>, \"reasons\": <reasons>}}"
  }
}

# Like the watchdog's scheduler role: this one only decides who may START the
# state machine; what the run may do is the role above.
resource "aws_iam_role" "ingest_events" {
  name                 = "${var.name_prefix}ingest-events"
  path                 = var.iam_path
  permissions_boundary = local.boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
    }]
  })
}

data "aws_iam_policy_document" "ingest_events" {
  statement {
    sid       = "StartIngest"
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.ingest.arn]
  }
}

resource "aws_iam_role_policy" "ingest_events" {
  name   = "start-ingest"
  role   = aws_iam_role.ingest_events.id
  policy = data.aws_iam_policy_document.ingest_events.json
}

# --- a second phone ----------------------------------------------------------

# The state machine mails the pipeline topic itself when a night fails. If that
# publish fails too, the run ends red and nobody hears about it. This alarm is
# AWS counting failed runs on its own, so a failed night always reaches the
# topic, even then. A normal failed night sends two mails: ours with the
# detail, and this one (issue #71 review). Same pattern as the watchdog alarm.
resource "aws_cloudwatch_metric_alarm" "ingest_failed" {
  alarm_name        = "${var.name_prefix}ingest-${var.environment}-failed"
  alarm_description = "A run of the state machine ${var.name_prefix}ingest-${var.environment} failed. Open it in the Step Functions console; how to rerun the night is in docs/rerun-a-night.md."

  namespace   = "AWS/States"
  metric_name = "ExecutionsFailed"
  dimensions = {
    StateMachineArn = aws_sfn_state_machine.ingest.arn
  }

  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"

  # Most 5-minute periods have no run at all. No data means "nothing failed".
  treat_missing_data = "notBreaching"

  alarm_actions = [var.pipeline_topic_arn]
}
