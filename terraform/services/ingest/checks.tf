# Step 4, checks (issue #75): data-quality checks on one night, after transform
# and before the merge, so a night that fails a hard check never reaches
# curated. It runs the DuckDB image on tonight's stage files and reads the
# last merged night from the curated tables' Glue parameters (set by the merge).
#
# Read only: stage files, the Glue tables of curated. No Athena, no writes
# anywhere but its own logs.

resource "aws_iam_role" "checks" {
  name                 = "${var.name_prefix}checks-lambda"
  path                 = var.iam_path
  permissions_boundary = local.boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

data "aws_iam_policy_document" "checks" {
  # ListBucket only so a missing file is "not found" (a night past stage's
  # 90 days), not "access denied".
  statement {
    sid       = "ListStage"
    actions   = ["s3:ListBucket"]
    resources = [var.stage_bucket_arn]
  }

  statement {
    sid       = "ReadStage"
    actions   = ["s3:GetObject"]
    resources = [local.stage_arn]
  }

  statement {
    sid       = "DecryptStage"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = [local.s3_service]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.stage_bucket_arn, local.stage_arn]
    }
  }

  # merged_night on the curated tables. Read only.
  statement {
    sid     = "ReadCuratedTables"
    actions = ["glue:GetTable"]
    resources = [
      "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:catalog",
      "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:database/${var.db_prefix}curated",
      "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:table/${var.db_prefix}curated/*",
    ]
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.checks.arn}:*"]
  }
}

resource "aws_iam_role_policy" "checks" {
  name   = "checks-permissions"
  role   = aws_iam_role.checks.id
  policy = data.aws_iam_policy_document.checks.json
}

resource "aws_cloudwatch_log_group" "checks" {
  name              = "/aws/lambda/${var.name_prefix}checks-${var.environment}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "checks" {
  function_name = "${var.name_prefix}checks-${var.environment}"
  role          = aws_iam_role.checks.arn

  package_type  = "Image"
  image_uri     = var.duckdb_image_uri
  architectures = ["x86_64"]

  image_config {
    command = ["checks.handler.lambda_handler"]
  }

  memory_size = var.checks_memory_mb
  timeout     = var.checks_timeout_seconds

  ephemeral_storage {
    size = var.checks_ephemeral_storage_mb
  }

  environment {
    variables = merge({
      STAGE_BUCKET               = var.stage_bucket
      CHECKS_MAX_SHRINK_PERCENT  = tostring(var.checks_max_shrink_percent)
      CHECKS_MIN_ROWS_FOR_SHRINK = tostring(var.checks_min_rows_for_shrink)
      CHECKS_DATE_MIN            = var.checks_date_min
      CHECKS_DATE_MAX            = var.checks_date_max
    }, var.db_prefix == "" ? {} : { DB_PREFIX = var.db_prefix })
  }

  depends_on = [
    aws_cloudwatch_log_group.checks,
    aws_iam_role_policy.checks,
  ]
}
