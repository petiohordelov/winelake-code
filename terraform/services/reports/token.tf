# The pre token Lambda (src/reports_token): puts the user's e-mail into the
# access token, which is all the agent receives. Without an e-mail it refuses
# the sign-in.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
}

resource "aws_iam_role" "token" {
  name                 = "${var.name_prefix}reports-token-lambda"
  path                 = var.iam_path
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/github-actions/${coalesce(var.boundary_policy_name, "datalake-${var.environment}-workload-boundary")}"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# It calls nothing; it only writes its own logs.
data "aws_iam_policy_document" "token" {
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.token.arn}:*"]
  }
}

resource "aws_iam_role_policy" "token" {
  name   = "reports-token-permissions"
  role   = aws_iam_role.token.id
  policy = data.aws_iam_policy_document.token.json
}

resource "aws_cloudwatch_log_group" "token" {
  name              = "/aws/lambda/${var.name_prefix}reports-token-${var.environment}"
  retention_in_days = var.log_retention_days
}

data "archive_file" "token" {
  type             = "zip"
  source_file      = "${path.module}/../../../src/reports_token/handler.py"
  output_path      = "${path.module}/token.zip"
  output_file_mode = "0644"
}

resource "aws_lambda_function" "token" {
  function_name = "${var.name_prefix}reports-token-${var.environment}"
  role          = aws_iam_role.token.arn

  filename         = data.archive_file.token.output_path
  source_code_hash = data.archive_file.token.output_base64sha256

  handler = "handler.lambda_handler"
  runtime = "python3.14"

  timeout     = 5
  memory_size = 128

  depends_on = [
    aws_cloudwatch_log_group.token,
    aws_iam_role_policy.token,
  ]
}

# Only this user pool may invoke it.
resource "aws_lambda_permission" "cognito" {
  statement_id  = "AllowReportsUserPool"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.token.function_name
  principal     = "cognito-idp.amazonaws.com"
  source_arn    = aws_cognito_user_pool.reports.arn
}
