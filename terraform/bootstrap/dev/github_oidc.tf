# GitHub Actions authenticates with short-lived OIDC tokens — there are no
# AWS access keys stored in GitHub. Two roles, split by what the workflow is
# allowed to do:
#
#   plan    assumable from pull requests                  read-only
#   deploy  assumable from this environment's branch only  can change the lake
#
# develop deploys dev, main deploys prod (var.deploy_branch). Code on a PR
# branch can never apply anything, and the develop branch can never reach
# prod, whatever the workflow file on that branch says.

locals {
  ci_role_path  = "/github-actions/"
  workload_path = "/datalake/"

  state_bucket_arn = aws_s3_bucket.tfstate.arn
  lake_bucket_arn  = "arn:aws:s3:::${var.lake_bucket_prefix}-*"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "trust" {
  for_each = {
    plan   = "${var.github_oidc_subject_prefix}:pull_request"
    deploy = "${var.github_oidc_subject_prefix}:ref:refs/heads/${var.deploy_branch}"
  }

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [each.value]
    }
  }
}

# CI manages the lake, it never reads what is in it: the landing and raw
# zones hold PII and the ERP's plaintext passwords. Attached to both roles.
# The bootstrap state is off limits too — CI has no business with the stack
# that defines its own permissions.
data "aws_iam_policy_document" "ci_guardrails" {
  statement {
    sid       = "DenyReadingLakeObjects"
    effect    = "Deny"
    actions   = ["s3:GetObject*"]
    resources = ["${local.lake_bucket_arn}/*"]
  }

  # One exception: decrypting through the Lambda service. Lambda encrypts a
  # function's environment variables and decrypts them as the caller on
  # every GetFunction, so without it CI sees every function as having no
  # variables and plans to put them back on each run. That path only ever
  # returns configuration, never an object from the lake.
  statement {
    sid       = "DenyDecrypt"
    effect    = "Deny"
    actions   = ["kms:Decrypt"]
    resources = ["*"]

    condition {
      test     = "StringNotEquals"
      variable = "kms:ViaService"
      values   = ["lambda.${var.aws_region}.amazonaws.com"]
    }
  }

  statement {
    sid    = "DenyQueries"
    effect = "Deny"

    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryResults*",
    ]

    resources = ["*"]
  }

  statement {
    sid       = "DenyBootstrapState"
    effect    = "Deny"
    actions   = ["s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*"]
    resources = ["${local.state_bucket_arn}/bootstrap/*"]
  }

  statement {
    sid    = "DenyStateBucketReconfiguration"
    effect = "Deny"

    actions = [
      "s3:DeleteBucket*",
      "s3:PutBucket*",
      "s3:PutEncryptionConfiguration",
      "s3:PutLifecycleConfiguration",
    ]

    resources = [local.state_bucket_arn]
  }
}

resource "aws_iam_policy" "ci_guardrails" {
  name        = "datalake-${var.environment}-ci-guardrails"
  path        = local.ci_role_path
  description = "Denies shared by both GitHub Actions roles: no lake data, no bootstrap state."
  policy      = data.aws_iam_policy_document.ci_guardrails.json
}

# --- plan --------------------------------------------------------------------

resource "aws_iam_role" "plan" {
  name                 = "datalake-${var.environment}-plan"
  path                 = local.ci_role_path
  description          = "GitHub Actions: terraform plan on pull requests (read-only)."
  assume_role_policy   = data.aws_iam_policy_document.trust["plan"].json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "plan_read_only" {
  role       = aws_iam_role.plan.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy_attachment" "plan_guardrails" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.ci_guardrails.arn
}

# --- deploy ------------------------------------------------------------------

# A deploy role has to manage every lake bucket. What it must not do is
# fenced off by ci_guardrails and the DataLakeProtection SCP instead.
#trivy:ignore:AWS-0345
resource "aws_iam_role" "deploy" {
  name                 = "datalake-${var.environment}-deploy"
  path                 = local.ci_role_path
  description          = "GitHub Actions: terraform apply from the ${var.deploy_branch} branch."
  assume_role_policy   = data.aws_iam_policy_document.trust["deploy"].json
  max_session_duration = 3600
}

# A deploy role has to manage every lake bucket. What it must not do is
# fenced off by ci_guardrails and the DataLakeProtection SCP instead.
#trivy:ignore:AWS-0345
data "aws_iam_policy_document" "deploy" {
  # The services the lake is built from (docs/architecture.md). A new service
  # means a change here — deliberate: it is the moment to talk about why.
  statement {
    sid = "LakeServices"

    actions = [
      "s3:*",
      "kms:*",
      "glue:*",
      "athena:*",
      "lambda:*",
      "ecr:*",
      "states:*",
      "events:*",
      "scheduler:*",
      "sns:*",
      "sqs:*",
      "logs:*",
      "cloudwatch:*",
      # AI reports on the marts (DELIVERY_PLAN item 16)
      "bedrock:*",
      "bedrock-agentcore:*",
      "cognito-idp:*",
      "dynamodb:*",
      "cloudfront:*",
      # the certificate of the reports page's own address
      # (reports.apps.example.com). Its DNS is not here: the zone is in the
      # Networking account (the organization's foundations repository, networking/).
      "acm:*",
    ]

    resources = ["*"]
  }

  statement {
    sid       = "IamRead"
    actions   = ["iam:Get*", "iam:List*"]
    resources = ["*"]
  }

  # Malware Protection for S3 on the lake's own buckets. Plans only: CI must
  # never be able to change or switch off GuardDuty itself, so no
  # guardduty:* (GuardDuty is not in LakeServices).
  statement {
    sid = "GuardDutyMalwareProtectionPlans"

    actions = [
      "guardduty:CreateMalwareProtectionPlan",
      "guardduty:UpdateMalwareProtectionPlan",
      "guardduty:DeleteMalwareProtectionPlan",
      "guardduty:GetMalwareProtectionPlan",
      "guardduty:ListMalwareProtectionPlans",
      "guardduty:TagResource",
      "guardduty:UntagResource",
      "guardduty:ListTagsForResource",
    ]

    resources = ["*"]
  }

  # Workload roles (Lambda, Step Functions, ...) may only be created under
  # /datalake/ and only with the permissions boundary attached, so CI cannot
  # mint a role more powerful than the boundary allows.
  statement {
    sid = "IamWorkloadRolesWithBoundary"

    actions = [
      "iam:CreateRole",
      "iam:PutRolePermissionsBoundary",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
    ]

    resources = ["arn:aws:iam::${local.account_id}:role${local.workload_path}*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.workload_boundary.arn]
    }
  }

  statement {
    sid = "IamWorkloadRolesHousekeeping"

    actions = [
      "iam:DeleteRole",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy",
      "iam:TagRole",
      "iam:UntagRole",
    ]

    resources = ["arn:aws:iam::${local.account_id}:role${local.workload_path}*"]
  }

  statement {
    sid = "IamWorkloadPolicies"

    actions = [
      "iam:CreatePolicy",
      "iam:DeletePolicy",
      "iam:CreatePolicyVersion",
      "iam:DeletePolicyVersion",
      "iam:TagPolicy",
      "iam:UntagPolicy",
    ]

    resources = ["arn:aws:iam::${local.account_id}:policy${local.workload_path}*"]
  }

  statement {
    sid       = "IamPassWorkloadRoles"
    actions   = ["iam:PassRole"]
    resources = ["arn:aws:iam::${local.account_id}:role${local.workload_path}*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"

      values = [
        "lambda.amazonaws.com",
        "states.amazonaws.com",
        "events.amazonaws.com",
        "scheduler.amazonaws.com",
        "glue.amazonaws.com",
        "s3.amazonaws.com", # replication role
        "malware-protection-plan.guardduty.amazonaws.com",
        "bedrock-agentcore.amazonaws.com", # the reports agent's runtime role
      ]
    }
  }

  # Workload users: the ERP owners' upload job runs outside AWS and needs an
  # IAM user (services/erp_upload). Same fence as roles — /datalake/ and the
  # boundary. Access keys and console passwords are never CI's business: an
  # administrator creates the key by hand, so the secret stays out of state.
  statement {
    sid = "IamWorkloadUsersWithBoundary"

    actions = [
      "iam:CreateUser",
      "iam:PutUserPermissionsBoundary",
      "iam:AttachUserPolicy",
      "iam:DetachUserPolicy",
      "iam:PutUserPolicy",
      "iam:DeleteUserPolicy",
    ]

    resources = ["arn:aws:iam::${local.account_id}:user${local.workload_path}*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.workload_boundary.arn]
    }
  }

  statement {
    sid = "IamWorkloadUsersHousekeeping"

    actions = [
      "iam:DeleteUser",
      "iam:UpdateUser",
      "iam:TagUser",
      "iam:UntagUser",
    ]

    resources = ["arn:aws:iam::${local.account_id}:user${local.workload_path}*"]
  }

  statement {
    sid    = "DenyRemovingBoundary"
    effect = "Deny"

    actions = [
      "iam:DeleteRolePermissionsBoundary",
      "iam:DeleteUserPermissionsBoundary",
    ]

    resources = ["*"]
  }

  statement {
    sid    = "DenyUserCredentials"
    effect = "Deny"

    actions = [
      "iam:CreateAccessKey",
      "iam:UpdateAccessKey",
      "iam:CreateLoginProfile",
      "iam:UpdateLoginProfile",
    ]

    resources = ["*"]
  }
}

# A deploy role has to manage every lake bucket. What it must not do is
# fenced off by ci_guardrails and the DataLakeProtection SCP instead.
#trivy:ignore:AWS-0345
resource "aws_iam_policy" "deploy" {
  name        = "datalake-${var.environment}-deploy"
  path        = local.ci_role_path
  description = "What terraform apply from CI may change in this account."
  policy      = data.aws_iam_policy_document.deploy.json
}

resource "aws_iam_role_policy_attachment" "deploy" {
  role       = aws_iam_role.deploy.name
  policy_arn = aws_iam_policy.deploy.arn
}

resource "aws_iam_role_policy_attachment" "deploy_guardrails" {
  role       = aws_iam_role.deploy.name
  policy_arn = aws_iam_policy.ci_guardrails.arn
}
