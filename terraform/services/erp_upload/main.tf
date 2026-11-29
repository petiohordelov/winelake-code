# The identity the ERP owners' nightly job uses to upload export.zip into
# landing (docs/architecture.md §4). It runs on a server in their data
# center, outside AWS, so it cannot use SSO or a role — it is an IAM user
# with an access key.
#
# It can do exactly one thing: write objects under landing/incoming/. No
# listing, no reading, no deleting. A leaked key can at worst add a file,
# and versioning keeps whatever it overwrites.
#
# The access key is NOT created here: a key made by Terraform ends up in
# plaintext in the state. An administrator creates it by hand and hands it
# over (docs/erp-upload.md). CI is not allowed to create keys at all.

data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  upload_arn = "${var.landing_bucket_arn}/incoming/*"
}

# One machine user with one fixed job — a group around it would add a
# resource and nothing else.
#trivy:ignore:AWS-0143
resource "aws_iam_user" "uploader" {
  name                 = "${var.name_prefix}erp-uploader"
  path                 = var.iam_path
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"
}

data "aws_iam_policy_document" "uploader" {
  statement {
    sid = "UploadExport"

    # PutObject covers the multipart calls `aws s3 cp` makes for large files.
    actions = [
      "s3:PutObject",
      "s3:AbortMultipartUpload",
    ]

    resources = [local.upload_arn]
  }

  # Landing is SSE-KMS. A multipart upload needs Decrypt as well as
  # GenerateDataKey. Only through S3 and only for the landing bucket (with a
  # bucket key the encryption context is the bucket ARN, without one the
  # object ARN).
  statement {
    sid = "EncryptWithLakeKey"

    actions = [
      "kms:GenerateDataKey",
      "kms:Decrypt",
    ]

    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.current.region}.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [var.landing_bucket_arn, local.upload_arn]
    }
  }

  # Only from the ERP owners' data center, once we know its address. The
  # ViaAWSService condition keeps the KMS calls S3 makes on the user's behalf
  # working — those do not come from the data center's IP.
  dynamic "statement" {
    for_each = length(var.allowed_source_cidrs) > 0 ? [1] : []

    content {
      sid       = "DenyOutsideDataCenter"
      effect    = "Deny"
      actions   = ["*"]
      resources = ["*"]

      condition {
        test     = "NotIpAddress"
        variable = "aws:SourceIp"
        values   = var.allowed_source_cidrs
      }

      condition {
        test     = "Bool"
        variable = "aws:ViaAWSService"
        values   = ["false"]
      }
    }
  }
}

resource "aws_iam_user_policy" "uploader" {
  name   = "upload-erp-export"
  user   = aws_iam_user.uploader.name
  policy = data.aws_iam_policy_document.uploader.json
}
