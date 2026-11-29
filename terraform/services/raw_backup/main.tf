# A copy of raw in a second region (#116). If eu-central-1 lost the lake, or
# someone deleted it, raw is what everything is rebuilt from: stage and
# curated come back by replaying the nights (docs/restore-raw.md).
#
# Raw only. Landing still holds the USERS1 passwords. Curated can't be
# copied: Iceberg files point at the Frankfurt bucket by full path, and the
# nightly VACUUM and OPTIMIZE would fill Deep Archive with files we pay 180
# days for.
#
# Two things decide whether the copy is there when we need it:
# - It is encrypted with a key in the second region. The Frankfurt key would
#   go with Frankfurt.
# - Deletes are never replicated. A delete in raw, or raw's own 455-day
#   expiry, leaves the copy alone. So it keeps the history longer than raw
#   does, and after 455 days it is the only way to rebuild curated.
#
# The erasure list (#148) comes along from curated: control/ only, by its own
# rule and role (at the end of this file). It's the only record that a person
# must stay erased, and curated keeps a deleted version 7 days only.

data "aws_caller_identity" "current" {}

data "aws_region" "home" {}

data "aws_region" "dr" {
  provider = aws.dr
}

locals {
  account_id   = data.aws_caller_identity.current.account_id
  boundary_arn = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"

  # Spelled out: module.raw_dr's ARN would point its own policy at itself.
  raw_dr_control_arn = "arn:aws:s3:::${var.bucket_prefix}-${var.environment}-raw-dr/control/*"
  curated_control    = "${var.curated_bucket_arn}/control/*"
}

resource "aws_kms_key" "dr" {
  provider = aws.dr

  description             = "Encrypts the ${var.environment} raw backup (raw-dr)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "dr" {
  provider = aws.dr

  name          = "alias/${var.bucket_prefix}-${var.environment}-dr"
  target_key_id = aws_kms_key.dr.key_id
}

# Objects arrive already in DEEP_ARCHIVE (the replication sets the storage
# class), so no transition. Current copies go after 10 years. Old versions
# stay 180 days: if something overwrites a file in raw, the good copy is still
# here, and Deep Archive bills 180 days anyway.
#
# AWS-0089: S3 access logs must go to a bucket in the same region, and the
# access-logs bucket is in eu-central-1. No second log bucket for this one
# (agreed on #116).
#trivy:ignore:AWS-0089
module "raw_dr" {
  source = "../../modules/lake_bucket"

  providers = {
    aws = aws.dr
  }

  bucket_name                        = "${var.bucket_prefix}-${var.environment}-raw-dr"
  kms_key_arn                        = aws_kms_key.dr.arn
  expiration_days                    = var.expiration_days
  noncurrent_version_expiration_days = var.noncurrent_version_expiration_days
  extra_policy_json                  = data.aws_iam_policy_document.raw_dr_control.json
}

# The copy of the erasure list is never looser than the original: control/*
# in raw-dr is for the administrators only, to read (and restore from Deep
# Archive) and to write. In dev as in prod. The replication still gets
# through: it reads with s3:GetObjectVersionForReplication and writes with
# s3:ReplicateObject, and neither is denied here or on curated (#148).
data "aws_iam_policy_document" "raw_dr_control" {
  statement {
    sid    = "ErasureListAdminsOnly"
    effect = "Deny"
    actions = [
      "s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectAttributes", "s3:GetObjectVersionAttributes",
      "s3:RestoreObject", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion",
    ]
    resources = [local.raw_dr_control_arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = var.erasure_list_admins
    }
  }
}

# The role S3 uses to copy. Read and decrypt on raw, replicate and encrypt on
# raw-dr, nothing else. No s3:ReplicateDelete: the role couldn't carry a
# delete even if the rule asked for it.
resource "aws_iam_role" "replication" {
  name                 = "${var.name_prefix}raw-replication"
  path                 = var.iam_path
  permissions_boundary = local.boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "s3.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike      = { "aws:SourceArn" = var.raw_bucket_arn }
      }
    }]
  })
}

data "aws_iam_policy_document" "replication" {
  statement {
    sid       = "ReadRawConfiguration"
    actions   = ["s3:GetReplicationConfiguration", "s3:ListBucket"]
    resources = [var.raw_bucket_arn]
  }

  statement {
    sid = "ReadRawObjects"
    actions = [
      "s3:GetObjectVersionForReplication",
      "s3:GetObjectVersionAcl",
      "s3:GetObjectVersionTagging",
    ]
    resources = ["${var.raw_bucket_arn}/*"]
  }

  statement {
    sid       = "WriteCopies"
    actions   = ["s3:ReplicateObject", "s3:ReplicateTags"]
    resources = ["${module.raw_dr.arn}/*"]
  }

  # With a bucket key the encryption context is the bucket ARN, without one
  # the object ARN; both are allowed.
  statement {
    sid       = "DecryptRaw"
    actions   = ["kms:Decrypt"]
    resources = [var.raw_kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.home.region}.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.raw_bucket_arn, "${var.raw_bucket_arn}/*"]
    }
  }

  statement {
    sid       = "EncryptCopies"
    actions   = ["kms:Encrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.dr.arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.dr.region}.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [module.raw_dr.arn, "${module.raw_dr.arn}/*"]
    }
  }
}

resource "aws_iam_role_policy" "replication" {
  name   = "${var.name_prefix}raw-replication"
  role   = aws_iam_role.replication.id
  policy = data.aws_iam_policy_document.replication.json
}

# The rule sits on raw (home region). Without sse_kms_encrypted_objects, S3
# skips every KMS-encrypted object -- all of raw -- and the backup stays empty
# without an error. Replication copies only what is written after the rule
# exists; older nights are copied by hand (#116).
resource "aws_s3_bucket_replication_configuration" "raw" {
  bucket = var.raw_bucket
  role   = aws_iam_role.replication.arn

  rule {
    id     = "raw-to-dr"
    status = "Enabled"

    filter {}

    delete_marker_replication {
      status = "Disabled"
    }

    source_selection_criteria {
      sse_kms_encrypted_objects {
        status = "Enabled"
      }
    }

    destination {
      bucket        = module.raw_dr.arn
      storage_class = "DEEP_ARCHIVE"

      encryption_configuration {
        replica_kms_key_id = aws_kms_key.dr.arn
      }
    }
  }

  depends_on = [aws_iam_role_policy.replication, module.raw_dr]
}

# --- the erasure list, curated control/ -> raw-dr control/ (#148) -------------
# Its own role, so raw-replication keeps reading raw only. Same shape: read
# and decrypt on curated control/, replicate and encrypt on raw-dr control/.
resource "aws_iam_role" "control_replication" {
  name                 = "${var.name_prefix}control-replication"
  path                 = var.iam_path
  permissions_boundary = local.boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "s3.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike      = { "aws:SourceArn" = var.curated_bucket_arn }
      }
    }]
  })
}

data "aws_iam_policy_document" "control_replication" {
  statement {
    sid       = "ReadCuratedConfiguration"
    actions   = ["s3:GetReplicationConfiguration", "s3:ListBucket"]
    resources = [var.curated_bucket_arn]
  }

  statement {
    sid = "ReadControlObjects"
    actions = [
      "s3:GetObjectVersionForReplication",
      "s3:GetObjectVersionAcl",
      "s3:GetObjectVersionTagging",
    ]
    resources = [local.curated_control]
  }

  statement {
    sid       = "WriteControlCopies"
    actions   = ["s3:ReplicateObject", "s3:ReplicateTags"]
    resources = ["${module.raw_dr.arn}/control/*"]
  }

  statement {
    sid       = "DecryptCurated"
    actions   = ["kms:Decrypt"]
    resources = [var.raw_kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.home.region}.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.curated_bucket_arn, local.curated_control]
    }
  }

  statement {
    sid       = "EncryptControlCopies"
    actions   = ["kms:Encrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.dr.arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.dr.region}.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [module.raw_dr.arn, "${module.raw_dr.arn}/control/*"]
    }
  }
}

resource "aws_iam_role_policy" "control_replication" {
  name   = "${var.name_prefix}control-replication"
  role   = aws_iam_role.control_replication.id
  policy = data.aws_iam_policy_document.control_replication.json
}

# On curated, control/ only, into raw-dr's control/, Deep Archive like raw
# (agreed on #148). Deletes are not replicated. Like raw: only what is written
# after the rule exists is copied, so the list is written once more after the
# apply (the PR says how).
resource "aws_s3_bucket_replication_configuration" "curated_control" {
  bucket = var.curated_bucket
  role   = aws_iam_role.control_replication.arn

  rule {
    id     = "erasure-list-to-dr"
    status = "Enabled"

    filter {
      prefix = "control/"
    }

    delete_marker_replication {
      status = "Disabled"
    }

    source_selection_criteria {
      sse_kms_encrypted_objects {
        status = "Enabled"
      }
    }

    destination {
      bucket        = module.raw_dr.arn
      storage_class = "DEEP_ARCHIVE"

      encryption_configuration {
        replica_kms_key_id = aws_kms_key.dr.arn
      }
    }
  }

  depends_on = [aws_iam_role_policy.control_replication, module.raw_dr]
}
