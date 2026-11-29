# Step 4, merge (issue #74): one night of one table, from stage into the
# Iceberg tables in curated, with the history of every row and personal data
# under pii/. It runs the DuckDB image (DuckDB reads the stage file's columns)
# and has Athena, in the pipeline workgroup, run the SQL. The state machine
# runs it once per table, ten at a time (pipeline.tf, ingest.asl.json).
#
# Athena reads and writes with the caller's credentials, so this role is what
# Athena may touch: stage to read, curated to write, the pipeline's own query
# results, and the Glue tables of stage, curated and curated_pii.

locals {
  merge_databases = [for db in ["stage", "curated", "curated_pii"] : "${var.db_prefix}${db}"]
}

data "aws_partition" "current" {}

resource "aws_iam_role" "merge" {
  name                 = "${var.name_prefix}merge-lambda"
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

data "aws_iam_policy_document" "merge" {
  # Queries only in the pipeline workgroup: its results go under pipeline/,
  # which analysts cannot read (stage holds personal data).
  statement {
    sid = "RunQueries"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
    ]
    resources = [var.pipeline_workgroup_arn]
  }

  # The short-lived stage table of the night, and the Iceberg tables of
  # curated and curated_pii (created the first time, columns added later,
  # every commit is a table update). No database is created or deleted.
  statement {
    sid = "Tables"
    actions = [
      "glue:GetDatabase",
      "glue:GetTable",
      "glue:GetTables",
      "glue:GetPartitions",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:DeleteTable",
    ]
    resources = concat(
      ["arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:catalog"],
      [for db in local.merge_databases : "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:database/${db}"],
      [for db in local.merge_databases : "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${local.account_id}:table/${db}/*"],
    )
  }

  statement {
    sid       = "ListBuckets"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [var.stage_bucket_arn, var.curated_bucket_arn, var.athena_results_bucket_arn]
  }

  # Tonight's stage files: downloaded for their columns, read by Athena.
  statement {
    sid       = "ReadStage"
    actions   = ["s3:GetObject"]
    resources = [local.stage_arn]
  }

  # Iceberg writes new files and deletes the ones VACUUM drops.
  statement {
    sid = "WriteCurated"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${var.curated_bucket_arn}/*"]
  }

  statement {
    sid = "QueryResults"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
    ]
    resources = ["${var.athena_results_bucket_arn}/pipeline/*"]
  }

  statement {
    sid       = "LakeKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = [local.s3_service]
    }
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.merge.arn}:*"]
  }
}

resource "aws_iam_role_policy" "merge" {
  name   = "merge-permissions"
  role   = aws_iam_role.merge.id
  policy = data.aws_iam_policy_document.merge.json
}

resource "aws_cloudwatch_log_group" "merge" {
  name              = "/aws/lambda/${var.name_prefix}merge-${var.environment}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "merge" {
  function_name = "${var.name_prefix}merge-${var.environment}"
  role          = aws_iam_role.merge.arn

  package_type  = "Image"
  image_uri     = var.duckdb_image_uri
  architectures = ["x86_64"]

  image_config {
    command = ["merge.handler.lambda_handler"]
  }

  memory_size = var.merge_memory_mb
  timeout     = var.merge_timeout_seconds

  ephemeral_storage {
    size = var.merge_ephemeral_storage_mb
  }

  environment {
    variables = merge({
      STAGE_BUCKET     = var.stage_bucket
      CURATED_BUCKET   = var.curated_bucket
      ATHENA_WORKGROUP = var.pipeline_workgroup
    }, var.db_prefix == "" ? {} : { DB_PREFIX = var.db_prefix })
  }

  depends_on = [
    aws_cloudwatch_log_group.merge,
    aws_iam_role_policy.merge,
  ]
}
