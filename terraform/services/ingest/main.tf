# Ingest. Step 1, validate (issue #45): takes a date, opens
# incoming/dt=<date>/export.zip in landing and says whether the export is
# usable. It only reads: its role cannot write or delete in landing.
# Step 2, archive: copies every CSV of that zip to raw as
# dt=<date>/<TABLE>.csv.gz, with the USERS1 password cut out while reading.
# Its role can only add objects under dt=*/ in raw, never delete.
# Step 3, transform (issue #56): reads raw dt=<date>/<TABLE>.csv.gz and writes
# <table>/dt=<date>/data.parquet to stage. It runs the DuckDB image
# (images/duckdb), not a zip. Its role reads raw and writes stage, no delete.
# It also reads the erasure list in curated (#148) and stops the night when
# it can't.
# The state machine that runs the three every night is in pipeline.tf.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id   = data.aws_caller_identity.current.account_id
  incoming_arn = "${var.landing_bucket_arn}/incoming/*"
  raw_days_arn = "${var.raw_bucket_arn}/dt=*/*"
  stage_arn    = "${var.stage_bucket_arn}/*/dt=*/*"
  boundary_arn = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"
  s3_service   = "s3.${data.aws_region.current.region}.amazonaws.com"

  # registry.json for both Lambdas, built from schemas/*.yml every time, so
  # nothing generated is committed and a schema PR only touches its own YAML
  # file (issue #45 review).
  registry_json = jsonencode({
    for f in fileset("${path.module}/../../../schemas", "*.yml") :
    trimsuffix(f, ".yml") => yamldecode(file("${path.module}/../../../schemas/${f}"))
  })

  # Where a contractor's code sits per table (#148): validate fails a night
  # when a column it names is missing.
  erasure_json = jsonencode(yamldecode(file("${path.module}/../../../schemas/erasure/columns.yml")))

  erasure_list_arn = "${var.curated_bucket_arn}/${var.erasure_list_key}"
}

resource "aws_iam_role" "validate" {
  name                 = "${var.name_prefix}validate-lambda"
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

data "aws_iam_policy_document" "validate" {
  # Read the export. Nothing else: no PutObject, no DeleteObject.
  # GetObjectVersion: it reads the version GuardDuty scanned, not whatever is
  # current (#120).
  statement {
    sid       = "ReadExport"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [local.incoming_arn]
  }

  # The scan result tag, on a run started by hand (#120). Tags only, and
  # never a put: the bucket policy lets only the scan's role write them.
  statement {
    sid       = "ReadScanTag"
    actions   = ["s3:GetObjectTagging", "s3:GetObjectVersionTagging"]
    resources = [local.incoming_arn]
  }

  # The handler lists with the export's exact key as the prefix before it
  # downloads, so "no export tonight" is a normal answer. (A download of a
  # missing object would give 403: a GET carries no s3:prefix, so this
  # condition does not cover it.) Listing never reads content.
  statement {
    sid       = "ListIncoming"
    actions   = ["s3:ListBucket"]
    resources = [var.landing_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["incoming/*"]
    }
  }

  # Landing is SSE-KMS: reading an object needs Decrypt. Only through S3 and
  # only for landing (with a bucket key the encryption context is the bucket
  # ARN, without one the object ARN).
  statement {
    sid       = "DecryptLanding"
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
      values   = [var.landing_bucket_arn, local.incoming_arn]
    }
  }

  # Only into its own log group, created below with a retention.
  statement {
    sid = "WriteOwnLogs"

    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]

    resources = ["${aws_cloudwatch_log_group.validate.arn}:*"]
  }
}

resource "aws_iam_role_policy" "validate" {
  name   = "validate-permissions"
  role   = aws_iam_role.validate.id
  policy = data.aws_iam_policy_document.validate.json
}

resource "aws_cloudwatch_log_group" "validate" {
  name              = "/aws/lambda/${var.name_prefix}validate-${var.environment}"
  retention_in_days = var.log_retention_days
}

# The package: handler.py plus registry.json (see locals).
# output_file_mode keeps the hash the same on every machine (see #22).
data "archive_file" "validate" {
  type             = "zip"
  output_path      = "${path.module}/validate.zip"
  output_file_mode = "0644"

  source {
    content  = file("${path.module}/../../../src/validate/handler.py")
    filename = "handler.py"
  }

  source {
    content  = local.registry_json
    filename = "registry.json"
  }

  source {
    content  = local.erasure_json
    filename = "erasure.json"
  }
}

resource "aws_lambda_function" "validate" {
  function_name = "${var.name_prefix}validate-${var.environment}"
  role          = aws_iam_role.validate.arn

  filename         = data.archive_file.validate.output_path
  source_code_hash = data.archive_file.validate.output_base64sha256

  handler = "handler.lambda_handler"
  runtime = "python3.14"

  memory_size = var.memory_mb
  timeout     = var.timeout_seconds

  ephemeral_storage {
    size = var.ephemeral_storage_mb
  }

  environment {
    variables = {
      LANDING_BUCKET = var.landing_bucket
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.validate,
    aws_iam_role_policy.validate,
  ]
}

# --- archive: landing -> raw ------------------------------------------------------

resource "aws_iam_role" "archive" {
  name                 = "${var.name_prefix}archive-lambda"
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

data "aws_iam_policy_document" "archive" {
  # Read the export, exactly like validate: the version validate checked (#120).
  statement {
    sid       = "ReadExport"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [local.incoming_arn]
  }

  statement {
    sid       = "ListIncoming"
    actions   = ["s3:ListBucket"]
    resources = [var.landing_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["incoming/*"]
    }
  }

  # Write the night's files, only under dt=*/ in raw. A rerun overwrites them
  # with the same bytes. No GetObject, no DeleteObject, no ListBucket on raw,
  # and no AbortMultipartUpload: the handler uploads each file with one
  # put_object call (a multipart upload would also need kms:Decrypt on raw).
  statement {
    sid       = "WriteRawDays"
    actions   = ["s3:PutObject"]
    resources = [local.raw_days_arn]
  }

  # Landing and raw are SSE-KMS with the lake key. Decrypt only for landing
  # (to read the export), GenerateDataKey only for raw (to encrypt what it
  # writes). Only through S3 (with a bucket key the encryption context is the
  # bucket ARN, without one the object ARN).
  statement {
    sid       = "DecryptLanding"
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
      values   = [var.landing_bucket_arn, local.incoming_arn]
    }
  }

  statement {
    sid       = "EncryptRaw"
    actions   = ["kms:GenerateDataKey"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = [local.s3_service]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.raw_bucket_arn, local.raw_days_arn]
    }
  }

  statement {
    sid = "WriteOwnLogs"

    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]

    resources = ["${aws_cloudwatch_log_group.archive.arn}:*"]
  }
}

resource "aws_iam_role_policy" "archive" {
  name   = "archive-permissions"
  role   = aws_iam_role.archive.id
  policy = data.aws_iam_policy_document.archive.json
}

resource "aws_cloudwatch_log_group" "archive" {
  name              = "/aws/lambda/${var.name_prefix}archive-${var.environment}"
  retention_in_days = var.log_retention_days
}

data "archive_file" "archive" {
  type             = "zip"
  output_path      = "${path.module}/archive.zip"
  output_file_mode = "0644"

  source {
    content  = file("${path.module}/../../../src/archive/handler.py")
    filename = "handler.py"
  }

  source {
    content  = local.registry_json
    filename = "registry.json"
  }
}

resource "aws_lambda_function" "archive" {
  function_name = "${var.name_prefix}archive-${var.environment}"
  role          = aws_iam_role.archive.arn

  filename         = data.archive_file.archive.output_path
  source_code_hash = data.archive_file.archive.output_base64sha256

  handler = "handler.lambda_handler"
  runtime = "python3.14"

  memory_size = var.archive_memory_mb
  timeout     = var.archive_timeout_seconds

  ephemeral_storage {
    size = var.archive_ephemeral_storage_mb
  }

  environment {
    variables = {
      LANDING_BUCKET = var.landing_bucket
      RAW_BUCKET     = var.raw_bucket
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.archive,
    aws_iam_role_policy.archive,
  ]
}

# --- transform: raw -> stage (the DuckDB image) ------------------------------------

resource "aws_iam_role" "transform" {
  name                 = "${var.name_prefix}transform-lambda"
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

data "aws_iam_policy_document" "transform" {
  # List one night's files in raw, then read them. Nothing outside dt=*/.
  statement {
    sid       = "ListRawDays"
    actions   = ["s3:ListBucket"]
    resources = [var.raw_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["dt=*"]
    }
  }

  statement {
    sid       = "ReadRawDays"
    actions   = ["s3:GetObject"]
    resources = [local.raw_days_arn]
  }

  # Write <table>/dt=<date>/data.parquet in stage, one put_object per file (no
  # multipart, so no kms:Decrypt on stage). A rerun overwrites the same key.
  # No read, no list, no delete in stage.
  statement {
    sid       = "WriteStageDays"
    actions   = ["s3:PutObject"]
    resources = [local.stage_arn]
  }

  statement {
    sid       = "DecryptRaw"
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
      values   = [var.raw_bucket_arn, local.raw_days_arn]
    }
  }

  # The erasure list (#148): that one object in curated, read at the start
  # of every night. The curated bucket policy also has to name this role as
  # a reader (erasure_list_readers in terraform.tfvars).
  statement {
    sid       = "ReadErasureList"
    actions   = ["s3:GetObject"]
    resources = [local.erasure_list_arn]
  }

  statement {
    sid       = "DecryptErasureList"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = [local.s3_service]
    }

    # Bucket keys: the context is the bucket's ARN, not the object's.
    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.curated_bucket_arn, local.erasure_list_arn]
    }
  }

  statement {
    sid       = "EncryptStage"
    actions   = ["kms:GenerateDataKey"]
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

  statement {
    sid = "WriteOwnLogs"

    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]

    resources = ["${aws_cloudwatch_log_group.transform.arn}:*"]
  }
}

resource "aws_iam_role_policy" "transform" {
  name   = "transform-permissions"
  role   = aws_iam_role.transform.id
  policy = data.aws_iam_policy_document.transform.json
}

resource "aws_cloudwatch_log_group" "transform" {
  name              = "/aws/lambda/${var.name_prefix}transform-${var.environment}"
  retention_in_days = var.log_retention_days
}

# The image is found by digest (services/images): CI pushes it before the
# apply, so the apply always sees <repository>@<digest>. The same image will
# run merge and the checks later, each with its own command.
resource "aws_lambda_function" "transform" {
  function_name = "${var.name_prefix}transform-${var.environment}"
  role          = aws_iam_role.transform.arn

  package_type  = "Image"
  image_uri     = var.duckdb_image_uri
  architectures = ["x86_64"]

  image_config {
    command = ["transform.handler.lambda_handler"]
  }

  memory_size = var.transform_memory_mb
  timeout     = var.transform_timeout_seconds

  ephemeral_storage {
    size = var.transform_ephemeral_storage_mb
  }

  environment {
    variables = {
      RAW_BUCKET          = var.raw_bucket
      STAGE_BUCKET        = var.stage_bucket
      ERASURE_LIST_BUCKET = var.curated_bucket
      ERASURE_LIST_KEY    = var.erasure_list_key
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.transform,
    aws_iam_role_policy.transform,
  ]
}
