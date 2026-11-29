# Test accounts for the jury (John Atanasov tournament, distributed apps:
# "test accounts for every main role"). Two roles, the same split the lake
# makes everywhere else:
#
#   analyst        Athena workgroup "analysts": marts and curated, never
#                  curated_pii or the pii/ prefix (explicit deny).
#   personal_data  Athena workgroup "analysts-pii": the above plus curated_pii.
#
# Each role is an Identity Center group with a permission set on this
# account, and one user in it. Read-only: nobody here can change the lake.
# The users' passwords are made by hand (console: Users > Reset password >
# Generate a one-time password), never in Terraform or its state.

data "aws_ssoadmin_instances" "this" {}
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  instance_arn      = tolist(data.aws_ssoadmin_instances.this.arns)[0]
  identity_store_id = tolist(data.aws_ssoadmin_instances.this.identity_store_ids)[0]
  account_id        = data.aws_caller_identity.current.account_id
  region            = data.aws_region.current.region

  roles = {
    analyst = {
      group         = "WinelakeJuryAnalysts"
      permission    = "WinelakeAnalyst"
      description   = "Read the winery marts and curated in Athena; no personal data."
      workgroup     = "analysts"
      databases     = ["${var.db_prefix}marts", "${var.db_prefix}curated"]
      personal_data = false
    }
    personal_data = {
      group         = "WinelakeJuryPersonalData"
      permission    = "WinelakePersonalData"
      description   = "Read the winery marts, curated and curated_pii in Athena."
      workgroup     = "analysts-pii"
      databases     = ["${var.db_prefix}marts", "${var.db_prefix}curated", var.pii_database]
      personal_data = true
    }
  }
}

# --- Groups and users ------------------------------------------------------------

resource "aws_identitystore_group" "jury" {
  for_each = local.roles

  identity_store_id = local.identity_store_id
  display_name      = each.value.group
  description       = "Jury test account (${var.environment}): ${each.value.description}"
}

resource "aws_identitystore_user" "jury" {
  for_each = var.users

  identity_store_id = local.identity_store_id
  user_name         = each.value.user_name
  display_name      = "${each.value.given_name} ${each.value.family_name}"

  name {
    given_name  = each.value.given_name
    family_name = each.value.family_name
  }

  emails {
    value   = each.value.email
    primary = true
  }
}

resource "aws_identitystore_group_membership" "jury" {
  for_each = var.users

  identity_store_id = local.identity_store_id
  group_id          = aws_identitystore_group.jury[each.key].group_id
  member_id         = aws_identitystore_user.jury[each.key].user_id
}

# --- Permission sets ---------------------------------------------------------------

resource "aws_ssoadmin_permission_set" "jury" {
  for_each = local.roles

  instance_arn     = local.instance_arn
  name             = each.value.permission
  description      = each.value.description
  session_duration = var.session_duration
}

data "aws_iam_policy_document" "jury" {
  for_each = local.roles

  # The Athena console lists workgroups, catalogs and history before a query.
  statement {
    sid = "AthenaConsole"
    actions = [
      "athena:GetDataCatalog",
      "athena:ListDataCatalogs",
      "athena:ListDatabases",
      "athena:ListEngineVersions",
      "athena:ListWorkGroups",
    ]
    resources = ["*"]
  }

  statement {
    sid = "AthenaWorkgroup"
    actions = [
      "athena:BatchGetQueryExecution",
      "athena:GetDatabase",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:GetQueryRuntimeStatistics",
      "athena:GetTableMetadata",
      "athena:GetWorkGroup",
      "athena:ListQueryExecutions",
      "athena:ListTableMetadata",
      "athena:StartQueryExecution",
      "athena:StopQueryExecution",
    ]
    resources = [
      "arn:aws:athena:${local.region}:${local.account_id}:workgroup/${each.value.workgroup}",
      "arn:aws:athena:${local.region}:${local.account_id}:datacatalog/AwsDataCatalog",
    ]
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

  # Without personal data: closed by an explicit deny, whatever the allows say.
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

  # Each workgroup writes its results under its own name (services/catalog).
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

  # SSE-KMS with the lake key: reading needs Decrypt, results need GenerateDataKey.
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

resource "aws_ssoadmin_permission_set_inline_policy" "jury" {
  for_each = local.roles

  instance_arn       = local.instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.jury[each.key].arn
  inline_policy      = data.aws_iam_policy_document.jury[each.key].json
}

resource "aws_ssoadmin_account_assignment" "jury" {
  for_each = local.roles

  instance_arn       = local.instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.jury[each.key].arn
  principal_type     = "GROUP"
  principal_id       = aws_identitystore_group.jury[each.key].group_id
  target_type        = "AWS_ACCOUNT"
  target_id          = local.account_id

  depends_on = [aws_ssoadmin_permission_set_inline_policy.jury]
}

# --- Group lookup for Winelake Reports ----------------------------------------------

# The reports agent (services/reports) asks Identity Center whether a user is
# in the analyst or the personal-data group, through this read-only role. It
# lives here, next to the groups, because Identity Center is in this account
# (no AWS Organization). The name is fixed: the workload boundary
# (bootstrap/dev, boundary.tf) lets the agent assume exactly this role.
# Trusted by the account with a condition on the agent's role ARN, so it can
# be made before the agent role exists. No boundary: it is not a workload
# role, and it can only read three things in the identity store.
data "aws_iam_policy_document" "group_lookup_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account_id}:root"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = ["arn:aws:iam::${local.account_id}:role${var.iam_path}${var.name_prefix}reports-agent-${var.environment}"]
    }
  }
}

resource "aws_iam_role" "group_lookup" {
  name                 = "winelake-reports-group-lookup"
  path                 = var.iam_path
  description          = "Winelake Reports: which jury group is a user in (read-only)"
  max_session_duration = 3600
  assume_role_policy   = data.aws_iam_policy_document.group_lookup_trust.json
}

data "aws_iam_policy_document" "group_lookup" {
  statement {
    sid     = "ReadUsersAndGroups"
    actions = ["identitystore:GetUserId", "identitystore:IsMemberInGroups", "identitystore:DescribeUser"]
    resources = [
      "arn:aws:identitystore::${local.account_id}:identitystore/${local.identity_store_id}",
      "arn:aws:identitystore:::user/*",
      "arn:aws:identitystore:::group/*",
      "arn:aws:identitystore:::membership/*",
    ]
  }
}

resource "aws_iam_role_policy" "group_lookup" {
  name   = "read-groups"
  role   = aws_iam_role.group_lookup.id
  policy = data.aws_iam_policy_document.group_lookup.json
}
