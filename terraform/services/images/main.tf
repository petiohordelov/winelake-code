# The DuckDB image (images/duckdb): one repository per environment, shared by
# every Lambda that needs DuckDB. CI builds and pushes the image; this service
# only owns the repository and tells the Lambdas which image to run.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  repo_root = "${path.module}/../../.."

  # The image tag: the same hash images/duckdb/image_tag.py prints. Each file
  # listed in images/duckdb/inputs.txt as "<path> <sha256>", sorted, joined
  # with newlines, hashed again, first 16 hex characters. Change one, change
  # both.
  input_patterns = [
    for line in split("\n", file("${local.repo_root}/images/duckdb/inputs.txt")) :
    trimspace(line) if trimspace(line) != "" && !startswith(trimspace(line), "#")
  ]
  input_files = sort(distinct(flatten([
    for pattern in local.input_patterns : [
      for f in fileset(local.repo_root, pattern) : f if !startswith(basename(f), "test_") && basename(f) != "conftest.py"
    ]
  ])))
  image_tag = substr(sha256(join("\n", [
    for f in local.input_files : "${f} ${filesha256("${local.repo_root}/${f}")}"
  ])), 0, 16)

  # tag -> digest of every image in the repository. Looked up by the tag of
  # the code being planned, never "the newest image": after a revert the old
  # tag comes back and must find the old image.
  # An empty repository gives image_ids = null, not an empty list, and a for
  # expression cannot iterate over null (the first dev apply failed on it).
  image_ids = data.aws_ecr_images.duckdb.image_ids == null ? [] : data.aws_ecr_images.duckdb.image_ids
  digests = {
    for image in local.image_ids : image.image_tag => image.image_digest
    if image.image_tag != null && image.image_tag != ""
  }
  image_digest = lookup(local.digests, local.image_tag, null)

  # When the tag is not in ECR yet (a pull request that changes the image),
  # the plan shows the tag: CI pushes that image before it applies.
  image_uri = (local.image_digest != null
    ? "${aws_ecr_repository.duckdb.repository_url}@${local.image_digest}"
  : "${aws_ecr_repository.duckdb.repository_url}:${local.image_tag}")
}

# Default encryption (AES256), not a customer-managed KMS key: the image
# holds our code and the schemas, which are already in GitHub, and no export
# data. A KMS key would need its own key policy and grants for CI and Lambda
# and protect nothing (same reasoning as the notification topics).
#trivy:ignore:AWS-0033
resource "aws_ecr_repository" "duckdb" {
  name                 = "${var.name_prefix}duckdb-${var.environment}"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

# registry_id (not only the name) makes Terraform read this after the
# repository exists; on the very first plan it is simply "known after apply".
data "aws_ecr_images" "duckdb" {
  repository_name = aws_ecr_repository.duckdb.name
  registry_id     = aws_ecr_repository.duckdb.registry_id
}

resource "aws_ecr_lifecycle_policy" "duckdb" {
  repository = aws_ecr_repository.duckdb.name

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
        # CI tags the image a Lambda runs as deployed-<env>-<digest> after each
        # apply. An image matched by a rule cannot be expired by a rule with a
        # lower priority, so images pushed by a run whose apply then failed
        # (never deployed) cannot push the running image out of rule 3. Older
        # deployed images go after the last N; a revert to one of them simply
        # rebuilds it.
        rulePriority = 2
        description  = "Keep the last ${var.images_to_keep} deployed images (tagged deployed-)"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["deployed-"]
          countType     = "imageCountMoreThan"
          countNumber   = var.images_to_keep
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 3
        description  = "Keep the last ${var.images_to_keep} images"
        selection = {
          tagStatus      = "tagged"
          tagPatternList = ["*"]
          countType      = "imageCountMoreThan"
          countNumber    = var.images_to_keep
        }
        action = { type = "expire" }
      },
    ]
  })
}

# Lambda pulls the image as the lambda service. Without this statement
# Lambda adds one itself the first time a function is created, outside
# Terraform; here it is in the code, limited to this account's functions.
data "aws_iam_policy_document" "duckdb" {
  statement {
    sid = "LambdaPull"

    actions = [
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "aws:sourceArn"
      values   = ["arn:aws:lambda:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:function:*"]
    }
  }
}

resource "aws_ecr_repository_policy" "duckdb" {
  repository = aws_ecr_repository.duckdb.name
  policy     = data.aws_iam_policy_document.duckdb.json
}
