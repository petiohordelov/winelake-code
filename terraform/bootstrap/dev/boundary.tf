# Permissions boundary for every role the lake stack creates under /datalake/
# (Lambda, Step Functions, schedulers ...). A boundary grants nothing by
# itself; it is the ceiling. Whatever policy a workload role is given, it can
# never do more than this — in particular no IAM, and no reconfiguring of
# buckets or keys, only using them.
data "aws_iam_policy_document" "workload_boundary" {
  statement {
    sid = "DataPlane"

    actions = [
      "s3:GetObject*",
      "s3:PutObject*",
      "s3:DeleteObject*",
      "s3:ListBucket*",
      "s3:GetBucketLocation",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
      # S3 replication of raw to the second region (the source side's
      # GetObjectVersionForReplication is covered by s3:GetObject*)
      "s3:GetReplicationConfiguration",
      "s3:ReplicateObject",
      "s3:ReplicateTags",
      # GuardDuty malware scan of landing: its role turns on the bucket's
      # EventBridge notifications
      "s3:GetBucketNotification",
      "s3:PutBucketNotification",
      "kms:Decrypt",
      "kms:Encrypt",
      "kms:ReEncrypt*",
      "kms:GenerateDataKey*",
      "kms:DescribeKey",
      "glue:Get*",
      "glue:BatchGet*",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:DeleteTable",
      "glue:CreatePartition",
      "glue:BatchCreatePartition",
      "glue:UpdatePartition",
      "glue:DeletePartition",
      "glue:BatchDeletePartition",
      "athena:*",
      "lambda:InvokeFunction",
      "states:StartExecution",
      "states:DescribeExecution",
      "states:StopExecution",
      "events:PutEvents",
      "events:PutRule",
      "events:PutTargets",
      "events:DescribeRule",
      # GuardDuty malware scan: its role manages its own
      # DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3* rule
      "events:DeleteRule",
      "events:RemoveTargets",
      "events:ListTargetsByRule",
      "sns:Publish",
      "sqs:SendMessage",
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "cloudwatch:PutMetricData",
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
    ]

    resources = ["*"]
  }

  # --- AI reports (docs/project/AI_REPORTS_BUILD_PLAN.md, Task 0 spike) ---
  # The agent runs on AgentCore Runtime. Its role pulls its own image, calls
  # Claude through the EU inference profile, hands every Athena query to the
  # user's role and keeps conversations in DynamoDB. Narrower than DataPlane
  # on purpose: these are new powers, so each is fenced to what the agent uses.

  statement {
    sid       = "ReportsImageToken"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # account-wide call, takes no resource
  }

  statement {
    sid       = "ReportsImagePull"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = ["arn:aws:ecr:${var.aws_region}:${local.account_id}:repository/*"]
  }

  # Claude only, only through an EU profile. The profile routes to
  # foundation models in the other EU regions, hence the region wildcard on
  # those; the RegionRestriction SCP keeps the routing inside the EU.
  statement {
    sid = "ReportsModel"
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
    ]
    resources = [
      "arn:aws:bedrock:${var.aws_region}:${local.account_id}:inference-profile/eu.anthropic.*",
      "arn:aws:bedrock:*::foundation-model/anthropic.*",
    ]
  }

  # Every query runs as the user: the agent assumes reports-general-<env> or
  # reports-pii-<env> with the user's e-mail as source identity, and asks the
  # management account's lookup role whether the user is in the
  # personal-data group.
  statement {
    sid     = "ReportsAssumeUserRoles"
    actions = ["sts:AssumeRole", "sts:SetSourceIdentity"]
    resources = [
      "arn:aws:iam::${local.account_id}:role${local.workload_path}reports-*",
      "arn:aws:iam::${var.management_account_id}:role/${var.reports_group_lookup_role}",
    ]
  }

  # Conversations and the saved-report index. Item actions only; the table
  # itself is CI's.
  statement {
    sid = "ReportsStore"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:BatchWriteItem",
    ]
    resources = ["arn:aws:dynamodb:${var.aws_region}:${local.account_id}:table/${var.lake_bucket_prefix}-*"]
  }
}

resource "aws_iam_policy" "workload_boundary" {
  name        = "datalake-${var.environment}-workload-boundary"
  path        = local.ci_role_path
  description = "Permissions boundary required on every role under /datalake/."
  policy      = data.aws_iam_policy_document.workload_boundary.json
}
