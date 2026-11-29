# Storage layer of the lake: one KMS key and the zone buckets
# (docs/architecture.md §5.1). Only landing exists so far — raw, stage and
# curated follow the same pattern.

resource "aws_kms_key" "lake" {
  description             = "Encrypts the ${var.environment} data lake buckets"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "lake" {
  name          = "alias/${var.bucket_prefix}-${var.environment}"
  target_key_id = aws_kms_key.lake.key_id
}

# Landing: the nightly export.zip arrives here exactly as the ERP owners
# uploaded it. Short-lived by design — the verified copy is kept in raw.
module "landing" {
  source = "../../modules/lake_bucket"

  bucket_name       = "${var.bucket_prefix}-${var.environment}-landing"
  kms_key_arn       = aws_kms_key.lake.arn
  expiration_days   = var.landing_expiration_days
  extra_policy_json = data.aws_iam_policy_document.landing_scan_tag.json
}

# The malware scan's tag (#120, services/malware_scan): the pipeline loads a
# zip only if GuardDutyMalwareScanStatus says NO_THREATS_FOUND, so the tag is
# only worth something if nobody else can write it. Only the scan's role and
# the administrators may put or delete object tags in landing, and nobody else
# may upload an object that already carries the scan tag. Any put of tags is
# denied, not only one with the scan key: a put replaces the whole tag set, so
# it could remove the scan tag. As on the AWS page "Using tag-based access
# control with Malware Protection for S3", by aws:PrincipalArn. The role is
# spelled out: services/malware_scan needs this bucket first.
locals {
  landing_tag_writers = concat(
    ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role${var.iam_path}${var.name_prefix}guardduty-malware-scan"],
    var.landing_tag_admins,
  )
  landing_objects_arn = "arn:aws:s3:::${var.bucket_prefix}-${var.environment}-landing/*"
}

data "aws_iam_policy_document" "landing_scan_tag" {
  statement {
    sid    = "OnlyTheScanWritesTags"
    effect = "Deny"
    actions = [
      "s3:PutObjectTagging",
      "s3:PutObjectVersionTagging",
      "s3:DeleteObjectTagging",
      "s3:DeleteObjectVersionTagging",
    ]
    resources = [local.landing_objects_arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = local.landing_tag_writers
    }
  }

  statement {
    sid       = "NoUploadWithTheScanTag"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = [local.landing_objects_arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "s3:RequestObjectTagKeys"
      values   = ["GuardDutyMalwareScanStatus"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = local.landing_tag_writers
    }
  }
}

# Raw: the as-received archive (docs/architecture.md §5.1). Objects move to
# Deep Archive after 90 days and are deleted after 455; the copy in the second
# region (services/raw_backup, #116) keeps them longer.
module "raw" {
  source = "../../modules/lake_bucket"

  bucket_name                        = "${var.bucket_prefix}-${var.environment}-raw"
  kms_key_arn                        = aws_kms_key.lake.arn
  transition_to_deep_archive_days    = var.raw_transition_to_deep_archive_days
  expiration_days                    = var.raw_expiration_days
  noncurrent_version_expiration_days = var.raw_noncurrent_version_expiration_days
}

# Stage: typed daily snapshots per table (docs/architecture.md §5.1).
module "stage" {
  source = "../../modules/lake_bucket"

  bucket_name     = "${var.bucket_prefix}-${var.environment}-stage"
  kms_key_arn     = aws_kms_key.lake.arn
  expiration_days = var.stage_expiration_days
}

# Curated: permanent Iceberg tables (docs/architecture.md §5.1). No
# expiration or transition -- current objects are kept forever.
#
# Old versions are a different matter (issue #74). Iceberg replaces and
# deletes files every night, and every deleted file stays behind as an old
# version, personal data included. The merge expires Iceberg's own snapshots
# after 7 days (VACUUM); the old S3 versions then go after 7 more days, and
# so do the delete markers left with nothing behind them. A file Iceberg drops
# is gone within about 14 days.
module "curated" {
  source = "../../modules/lake_bucket"

  bucket_name                        = "${var.bucket_prefix}-${var.environment}-curated"
  kms_key_arn                        = aws_kms_key.lake.arn
  noncurrent_version_expiration_days = var.curated_noncurrent_version_expiration_days
  expire_delete_markers              = true
  extra_policy_json                  = data.aws_iam_policy_document.erasure_list.json
}

# The erasure list (#148, docs/erase-a-person.md): control/erased-contractors.json
# in curated holds the codes of people who must stay erased. Curated is the
# only zone where an object is kept for good. Real codes, so only the
# principals named per environment may touch control/: the writers put and
# delete it, the writers and readers (the transform role) get it. Everyone
# else is denied, CI and the analysts included. By aws:PrincipalArn, which
# includes an Identity Center role's path (aws-reserved/sso.amazonaws.com/...).
# The bucket name is spelled out: module.curated's ARN would point the policy
# at itself.
locals {
  erasure_list_prefix_arn = "arn:aws:s3:::${var.bucket_prefix}-${var.environment}-curated/control/*"
}

data "aws_iam_policy_document" "erasure_list" {
  statement {
    sid       = "ErasureListWritersOnly"
    effect    = "Deny"
    actions   = ["s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"]
    resources = [local.erasure_list_prefix_arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = var.erasure_list_writers
    }
  }

  statement {
    sid       = "ErasureListReadersOnly"
    effect    = "Deny"
    actions   = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectAttributes", "s3:GetObjectVersionAttributes"]
    resources = [local.erasure_list_prefix_arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = distinct(concat(var.erasure_list_writers, var.erasure_list_readers))
    }
  }
}

# Athena query results (docs/architecture.md §5.4). Athena writes every
# answer to S3 as a file. One bucket, two prefixes set by the workgroups:
# analysts/ and pipeline/ -- pipeline results can contain personal data
# from raw and stage, and the analyst permission set only reaches
# analysts/*. Results are throwaway, so they expire quickly.
#
# No versioning: every result is written once under its own name and is
# thrown away, so there is nothing to protect -- and versioning only kept
# expired results around as old versions. In dev the bucket was created
# versioned, so it ends up Suspended (S3 can't fully undo versioning); the
# old versions left there go a day after they became noncurrent, which is
# why noncurrent_version_expiration_days stays at 1.
module "athena_results" {
  source = "../../modules/lake_bucket"

  bucket_name                        = "${var.bucket_prefix}-${var.environment}-athena-results"
  kms_key_arn                        = aws_kms_key.lake.arn
  expiration_days                    = var.athena_results_expiration_days
  noncurrent_version_expiration_days = 1
  versioning_enabled                 = false
}

# Reports: the conversations and saved reports of Winelake Reports
# (docs/project AI_REPORTS_BUILD_PLAN, Task 5; the index table and the agent's
# access are in services/reports/store.tf). Kept one year: an object goes 365
# days after it was last written (a conversation is rewritten on every
# message), its old versions a day after they stop being current, and the
# delete markers left with nothing behind them after that, so no version
# outlives the year. Deleting by hand removes every version (store.py).
module "reports" {
  source = "../../modules/lake_bucket"

  bucket_name                        = "${var.bucket_prefix}-${var.environment}-reports"
  kms_key_arn                        = aws_kms_key.lake.arn
  expiration_days                    = var.reports_expiration_days
  noncurrent_version_expiration_days = 1
  expire_delete_markers              = true
}

# Access logs: records who read/wrote objects in the logged buckets (the
# logged_buckets map below; docs/architecture.md §7). A separate,
# purpose-built bucket -- not the lake_bucket module -- because it needs
# different encryption (SSE-S3, not KMS) and must never log itself.

data "aws_caller_identity" "current" {}

resource "aws_s3_bucket" "access_logs" {
  bucket = "${var.bucket_prefix}-${var.environment}-access-logs"

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# AWS-0132: this bucket must use SSE-S3 (AES256), not SSE-KMS -- AWS does
# not support KMS-encrypted destination buckets for S3 server access
# logging. Confirmed by the rule's own description. False positive.
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  rule {
    id     = "expire-logs"
    status = "Enabled"

    filter {}

    expiration {
      days = var.access_log_expiration_days
    }
  }
}

resource "aws_s3_bucket_policy" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id
  policy = data.aws_iam_policy_document.access_logs.json

  depends_on = [aws_s3_bucket_public_access_block.access_logs]
}

data "aws_iam_policy_document" "access_logs" {
  statement {
    sid    = "S3ServerAccessLogsPolicy"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["logging.s3.amazonaws.com"]
    }

    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.access_logs.arn}/*"]

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = [for bucket in local.logged_buckets : bucket.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.access_logs.arn,
      "${aws_s3_bucket.access_logs.arn}/*",
    ]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

# Server access logging. Every bucket in this map gets logging switched on
# AND is allowed by the log bucket's policy above -- both are built from the
# same map, so one cannot be added without the other. (A bucket with logging
# on that the policy does not name applies cleanly and then silently
# delivers nothing.) The key is the prefix the bucket's logs go under.
# To log a new bucket, add one line here.
locals {
  logged_buckets = {
    "landing"        = module.landing
    "raw"            = module.raw
    "stage"          = module.stage
    "curated"        = module.curated
    "athena-results" = module.athena_results
    "reports"        = module.reports
  }
}

resource "aws_s3_bucket_logging" "this" {
  for_each = local.logged_buckets

  bucket = each.value.id

  target_bucket = aws_s3_bucket.access_logs.id
  target_prefix = "${each.key}/"
}

# The four logging resources became one with for_each. These tell Terraform
# they are the same resources, so nothing is re-created.
moved {
  from = aws_s3_bucket_logging.landing
  to   = aws_s3_bucket_logging.this["landing"]
}

moved {
  from = aws_s3_bucket_logging.raw
  to   = aws_s3_bucket_logging.this["raw"]
}

moved {
  from = aws_s3_bucket_logging.stage
  to   = aws_s3_bucket_logging.this["stage"]
}

moved {
  from = aws_s3_bucket_logging.athena_results
  to   = aws_s3_bucket_logging.this["athena-results"]
}
