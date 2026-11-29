# The agent of Winelake Reports (docs/project/AI_REPORTS_BUILD_PLAN.md, Task 4):
# one container on AgentCore Runtime (src/reports_agent), called straight from
# the browser with the user's Cognito token. The runtime checks the token; the
# container asks Claude through the EU inference profile and runs every
# Athena query as the user (roles.tf), never as itself.

locals {
  repo_root = "${path.module}/../../.."

  # The image tag: the same hash `python images/duckdb/image_tag.py
  # src/reports_agent/image-inputs.txt` prints, computed the same way as for
  # the DuckDB image (services/images). Change one, change both.
  agent_input_patterns = [
    for line in split("\n", file("${local.repo_root}/src/reports_agent/image-inputs.txt")) :
    trimspace(line) if trimspace(line) != "" && !startswith(trimspace(line), "#")
  ]
  agent_input_files = sort(distinct(flatten([
    for pattern in local.agent_input_patterns : [
      for f in fileset(local.repo_root, pattern) : f if !startswith(basename(f), "test_") && basename(f) != "conftest.py"
    ]
  ])))
  agent_image_tag = substr(sha256(join("\n", [
    for f in local.agent_input_files : "${f} ${filesha256("${local.repo_root}/${f}")}"
  ])), 0, 16)

  # tag -> digest, looked up by the tag of the code being planned (an empty
  # repository gives null, not an empty list).
  agent_image_ids = data.aws_ecr_images.agent.image_ids == null ? [] : data.aws_ecr_images.agent.image_ids
  agent_digests = {
    for image in local.agent_image_ids : image.image_tag => image.image_digest
    if image.image_tag != null && image.image_tag != ""
  }
  agent_image_digest = lookup(local.agent_digests, local.agent_image_tag, null)

  # Before the tag is pushed (a pull request that changes the agent) the plan
  # shows the tag; CI pushes that image before it applies.
  agent_image_uri = (local.agent_image_digest != null
    ? "${aws_ecr_repository.agent.repository_url}@${local.agent_image_digest}"
  : "${aws_ecr_repository.agent.repository_url}:${local.agent_image_tag}")

  model_profile_arn = "arn:aws:bedrock:${local.region}:${local.account_id}:inference-profile/${var.model_id}"
}

# --- Image -------------------------------------------------------------------

# Default encryption (AES256), not a customer-managed key: the image holds our
# code, the prompt and the knowledge files, all of them in GitHub, and no data
# (the same reasoning as the DuckDB repository).
#trivy:ignore:AWS-0033
resource "aws_ecr_repository" "agent" {
  name                 = "${var.name_prefix}reports-agent-${var.environment}"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

data "aws_ecr_images" "agent" {
  repository_name = aws_ecr_repository.agent.name
  registry_id     = aws_ecr_repository.agent.registry_id
}

resource "aws_ecr_lifecycle_policy" "agent" {
  repository = aws_ecr_repository.agent.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Untagged images (left over from failed pushes) go after a day"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 1
        }
        action = { type = "expire" }
      },
      {
        # CI pushes an image only right before the apply that deploys it, so
        # the running image is always among the newest.
        rulePriority = 2
        description  = "Keep the last ${var.agent_images_to_keep} images"
        selection = {
          tagStatus      = "tagged"
          tagPatternList = ["*"]
          countType      = "imageCountMoreThan"
          countNumber    = var.agent_images_to_keep
        }
        action = { type = "expire" }
      },
    ]
  })
}

# --- Role --------------------------------------------------------------------

# Only AgentCore, and only for runtimes of this account. The name is fixed:
# the user roles (roles.tf) and the group lookup role in the management
# account (the organization's foundations repository) trust exactly this ARN. Never rename it: a
# replaced role and a runtime update in one apply fail on IAM propagation
# (Task 0 spike).
data "aws_iam_policy_document" "agent_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:bedrock-agentcore:${local.region}:${local.account_id}:*"]
    }
  }
}

resource "aws_iam_role" "agent" {
  name                 = "${var.name_prefix}reports-agent-${var.environment}"
  path                 = var.iam_path
  description          = "Winelake Reports: the agent on AgentCore Runtime"
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"
  assume_role_policy   = data.aws_iam_policy_document.agent_trust.json
}

data "aws_iam_policy_document" "agent" {
  # Pull its own image. GetAuthorizationToken is an account-wide call and
  # takes no resource.
  statement {
    sid       = "ImageToken"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid       = "ImagePull"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.agent.arn]
  }

  # The runtime writes the container's output to a log group it names after
  # the runtime's id, so the group cannot be created here first.
  statement {
    sid     = "WriteOwnLogs"
    actions = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [
      "arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*",
      "arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*",
    ]
  }

  # One model, only through its EU inference profile. The profile hands the
  # call to the same model in another EU region, which is a second
  # authorization on the foundation model there: allowed in any region, but
  # only when the call came through this profile. The RegionRestriction SCP
  # keeps those regions inside the EU.
  statement {
    sid       = "ModelThroughEuProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [local.model_profile_arn]
  }

  statement {
    sid       = "ModelBehindTheProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = ["arn:aws:bedrock:*::foundation-model/${trimprefix(var.model_id, "eu.")}"]

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.model_profile_arn]
    }
  }

  # Every query runs as the user: one of the two roles in roles.tf, with the
  # user's e-mail as source identity.
  statement {
    sid       = "QueryAsTheUser"
    actions   = ["sts:AssumeRole", "sts:SetSourceIdentity"]
    resources = [for role in aws_iam_role.user : role.arn]
  }

  # Is the user in the analysts or the personal-data group? Asked of Identity
  # Center through a read-only role in the management account.
  dynamic "statement" {
    for_each = local.native_sign_in ? [] : [1]
    content {
      sid       = "GroupLookup"
      actions   = ["sts:AssumeRole"]
      resources = [var.group_lookup_role_arn]
    }
  }

  # Without Identity Center: the user pool's own groups (groups.py).
  dynamic "statement" {
    for_each = local.native_sign_in ? [1] : []
    content {
      sid       = "CognitoGroups"
      actions   = ["cognito-idp:ListUsers", "cognito-idp:AdminListGroupsForUser"]
      resources = [aws_cognito_user_pool.reports.arn]
    }
  }
}

resource "aws_iam_role_policy" "agent" {
  name   = "reports-agent-permissions"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.agent.json
}

# --- Runtime -----------------------------------------------------------------

# Created together with the page's app client: the runtime lets in only
# tokens issued to that client.
resource "aws_bedrockagentcore_agent_runtime" "agent" {
  count = local.sign_in_enabled ? 1 : 0

  agent_runtime_name = "${replace(var.name_prefix, "-", "_")}reports_agent_${var.environment}"
  description        = "Winelake Reports: answers questions about the lake in Bulgarian"
  role_arn           = aws_iam_role.agent.arn

  agent_runtime_artifact {
    container_configuration {
      container_uri = local.agent_image_uri
    }
  }

  # Public: the browser calls the runtime directly. Nothing gets in without a
  # token of the reports user pool (below); the lake has no VPC to put it in.
  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = "https://cognito-idp.${local.region}.amazonaws.com/${aws_cognito_user_pool.reports.id}/.well-known/openid-configuration"
      allowed_clients = [aws_cognito_user_pool_client.web[0].id]
    }
  }

  # The container reads the user's e-mail from the token the runtime checked.
  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }

  # Names and ids only, no secrets.
  environment_variables = merge({
    REGION                 = local.region
    MODEL_ID               = var.model_id
    GENERAL_ROLE_ARN       = aws_iam_role.user["general"].arn
    PII_ROLE_ARN           = aws_iam_role.user["personal_data"].arn
    GENERAL_WORKGROUP      = var.workgroups["general"]
    PII_WORKGROUP          = var.workgroups["personal_data"]
    ANALYSTS_GROUP_ID      = local.native_sign_in ? "analysts" : var.group_ids["analysts"]
    PERSONAL_DATA_GROUP_ID = local.native_sign_in ? "personal-data" : var.group_ids["personal_data"]
    STORE_BUCKET           = var.store_bucket
    STORE_TABLE            = aws_dynamodb_table.store.name
    RETENTION_DAYS         = tostring(var.retention_days)
    USER_MONTHLY_LIMIT_USD = tostring(var.user_monthly_limit_usd)
    MODEL_PRICES           = jsonencode(var.model_prices)
    },
    local.native_sign_in ? { COGNITO_USER_POOL_ID = aws_cognito_user_pool.reports.id } : {
      GROUP_LOOKUP_ROLE_ARN                       = var.group_lookup_role_arn
      IDENTITY_STORE_ID                           = var.identity_store_id
    },
  var.db_prefix == "" ? {} : { DB_PREFIX = var.db_prefix })

  # The role must be able to pull the image, write logs and reach the store
  # before the runtime starts its first container.
  depends_on = [aws_iam_role_policy.agent, aws_iam_role_policy.agent_store]
}

# The runtime's log group. AgentCore creates it itself the moment the runtime
# exists, named after the runtime's id and with no retention, so it cannot be
# created here first: it is imported once its name is known (the import block
# is in the environment's main.tf) and from then on its retention is ours.
# Empty name = not imported yet in this environment.
resource "aws_cloudwatch_log_group" "agent" {
  count = var.agent_log_group_name == "" ? 0 : 1

  name              = var.agent_log_group_name
  retention_in_days = var.log_retention_days
}
