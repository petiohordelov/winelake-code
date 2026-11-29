# The two roles every query of Winelake Reports runs as
# (docs/project/AI_REPORTS_BUILD_PLAN.md, "Rights"). The agent never queries
# with its own role: for each request it assumes one of these with the
# user's e-mail as source identity (src/reports_agent/roles.py), so
# CloudTrail names the person behind every query.
#
#   general        marts + curated, never curated_pii or curated/pii/
#   personal_data  the same plus curated_pii; only for members of
#                  WinelakePersonalData (the agent checks the group in
#                  Identity Center first, src/reports_agent/groups.py)
#
# The same shape as the analyst permission sets in the organization's foundations repository
# (foundations/identity-center.tf). IAM is the guard for personal data: for
# the general role it is an explicit deny, so no later allow can open it.

locals {
  # Created with the agent in Task 4. Matched by ARN, so the trust below can
  # exist before the role does (a principal ARN would have to exist).
  agent_role_arn = "arn:aws:iam::${local.account_id}:role${var.iam_path}${var.name_prefix}reports-agent-${var.environment}"

  region = data.aws_region.current.region

  user_roles = {
    general = {
      name          = "${var.name_prefix}reports-general-${var.environment}"
      workgroup     = var.workgroups["general"]
      databases     = ["${var.db_prefix}curated", "${var.db_prefix}marts"]
      personal_data = false
    }
    personal_data = {
      name          = "${var.name_prefix}reports-pii-${var.environment}"
      workgroup     = var.workgroups["personal_data"]
      databases     = ["${var.db_prefix}curated", "${var.db_prefix}marts", var.pii_database]
      personal_data = true
    }
  }
}

# Only the agent role, and only with a source identity that looks like an
# e-mail: a session without one cannot be traced to a person, so it is not
# allowed at all. sts:SetSourceIdentity is its own action in the trust.
data "aws_iam_policy_document" "user_role_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:SetSourceIdentity"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account_id}:root"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.agent_role_arn]
    }

    condition {
      test     = "StringLike"
      variable = "sts:SourceIdentity"
      values   = ["?*@?*"]
    }
  }
}

resource "aws_iam_role" "user" {
  for_each = local.user_roles

  name                 = each.value.name
  path                 = var.iam_path
  description          = "Winelake Reports: queries on behalf of a user (${each.key})"
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"
  assume_role_policy   = data.aws_iam_policy_document.user_role_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "user" {
  for_each = local.user_roles

  statement {
    sid = "AthenaWorkgroup"
    actions = [
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:GetQueryRuntimeStatistics",
      "athena:GetWorkGroup",
      "athena:StartQueryExecution",
      "athena:StopQueryExecution",
    ]
    resources = ["arn:aws:athena:${local.region}:${local.account_id}:workgroup/${each.value.workgroup}"]
  }

  statement {
    sid = "GlueCatalogRead"
    actions = [
      "glue:BatchGetPartition",
      "glue:GetDatabase",
      "glue:GetDatabases",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:GetTable",
      "glue:GetTables",
    ]
    resources = concat(
      ["arn:aws:glue:${local.region}:${local.account_id}:catalog"],
      [for db in each.value.databases : "arn:aws:glue:${local.region}:${local.account_id}:database/${db}"],
      [for db in each.value.databases : "arn:aws:glue:${local.region}:${local.account_id}:table/${db}/*"],
    )
  }

  # The marts are views over curated, so reading a mart reads curated.
  statement {
    sid       = "CuratedZoneRead"
    actions   = ["s3:GetBucketLocation", "s3:GetObject", "s3:ListBucket"]
    resources = [var.curated_bucket_arn, "${var.curated_bucket_arn}/*"]
  }

  # Without personal data: the pii/ prefix and the curated_pii catalog are
  # closed by an explicit deny, whatever the allows above say.
  dynamic "statement" {
    for_each = each.value.personal_data ? [] : [1]
    content {
      sid       = "NoPersonalDataObjects"
      effect    = "Deny"
      actions   = ["s3:GetObject*"]
      resources = ["${var.curated_bucket_arn}/${var.pii_prefix}/*"]
    }
  }

  dynamic "statement" {
    for_each = each.value.personal_data ? [] : [1]
    content {
      sid       = "NoPersonalDataListing"
      effect    = "Deny"
      actions   = ["s3:ListBucket"]
      resources = [var.curated_bucket_arn]

      condition {
        test     = "StringLike"
        variable = "s3:prefix"
        values   = [var.pii_prefix, "${var.pii_prefix}/*"]
      }
    }
  }

  dynamic "statement" {
    for_each = each.value.personal_data ? [] : [1]
    content {
      sid     = "NoPersonalDataCatalog"
      effect  = "Deny"
      actions = ["glue:*"]
      resources = [
        "arn:aws:glue:${local.region}:${local.account_id}:database/${var.pii_database}",
        "arn:aws:glue:${local.region}:${local.account_id}:table/${var.pii_database}/*",
      ]
    }
  }

  # Each workgroup writes its results under its own name (services/catalog);
  # the role reads and writes only that prefix.
  statement {
    sid       = "AthenaQueryResultsBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket"]
    resources = [var.athena_results_bucket_arn]
  }

  statement {
    sid = "AthenaQueryResultsObjects"
    actions = [
      "s3:AbortMultipartUpload",
      "s3:GetObject",
      "s3:ListMultipartUploadParts",
      "s3:PutObject",
    ]
    resources = ["${var.athena_results_bucket_arn}/${each.value.workgroup}/*"]
  }

  # The lake buckets are SSE-KMS with the lake key: reading curated needs
  # Decrypt, writing results needs GenerateDataKey. Only through S3.
  statement {
    sid       = "LakeKeyViaS3"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "user" {
  for_each = local.user_roles

  name   = "query-as-user"
  role   = aws_iam_role.user[each.key].id
  policy = data.aws_iam_policy_document.user[each.key].json
}
