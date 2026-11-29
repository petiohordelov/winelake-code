# The page of Winelake Reports (docs/project/AI_REPORTS_BUILD_PLAN.md, Task 6):
# the static files of web/reports in a private bucket, served by CloudFront.
# The page signs the user in through Cognito (cognito.tf) and then calls the
# agent (agent.tf) straight from the browser; nothing here sees a token or a
# number. What protects the user is the response headers below: a strict
# Content-Security-Policy, so the page can run only its own scripts and can
# connect only to the agent and to the sign-in.

locals {
  web_root = "${local.repo_root}/web/reports"

  # Everything under web/reports is the page, except its notes.
  web_files = toset([for f in fileset(local.web_root, "**") : f if !endswith(f, ".md")])

  web_content_types = {
    html  = "text/html; charset=utf-8"
    js    = "text/javascript; charset=utf-8"
    mjs   = "text/javascript; charset=utf-8"
    css   = "text/css; charset=utf-8"
    woff2 = "font/woff2"
    webp  = "image/webp"
    txt   = "text/plain; charset=utf-8"
  }

  # The page has two addresses once it has a name of its own: the name, and
  # the distribution's cloudfront.net address, which CloudFront keeps serving.
  # Sign-in works from both (cognito.tf), so nothing breaks at the switch.
  web_has_domain      = var.web_domain_name != ""
  web_domain_attached = var.web_domain_attached
  web_cloudfront_url  = "https://${aws_cloudfront_distribution.web.domain_name}/"
  web_url             = local.web_domain_attached ? "https://${var.web_domain_name}/" : local.web_cloudfront_url
  hosted_domain       = "https://${aws_cognito_user_pool_domain.reports.domain}.auth.${local.region}.amazoncognito.com"

  # The page may load only its own files and connect only to the agent's
  # endpoint and the sign-in domain. No inline script or style anywhere, no
  # eval (the charts run Vega in its interpreter mode), nobody may frame the
  # page, and a report cannot fetch anything: it is shown in a frame without
  # scripts, and this policy holds inside that frame too.
  # tools/reports_web/serve.py sends the same policy locally: change both.
  web_csp = join("; ", [
    "default-src 'none'",
    "script-src 'self'",
    "worker-src 'self'",
    "style-src 'self'",
    "font-src 'self'",
    "img-src 'self' data:",
    "connect-src https://bedrock-agentcore.${local.region}.amazonaws.com ${local.hosted_domain}",
    "frame-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ])
}

# --- Bucket --------------------------------------------------------------------

# Not a lake bucket (no winelake- prefix, not modules/lake_bucket), on
# purpose: it holds the page's code, which is public and in GitHub, and no
# data. CI may not read objects in lake buckets (ci-guardrails), and Terraform
# has to read these to manage them. No access log: CloudFront is the only
# reader.
resource "aws_s3_bucket" "web" {
  bucket = var.web_bucket_name
}

resource "aws_s3_bucket_ownership_controls" "web" {
  bucket = aws_s3_bucket.web.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "web" {
  bucket = aws_s3_bucket.web.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# SSE-S3, not the lake key: the files are the page's code, public by nature
# and in GitHub, and CI, which uploads them, may not decrypt with the lake key
# (ci-guardrails).
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "web" {
  bucket = aws_s3_bucket.web.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# The previous page stays for a month after a deploy, in case one has to be
# looked at again.
resource "aws_s3_bucket_versioning" "web" {
  bucket = aws_s3_bucket.web.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "web" {
  bucket = aws_s3_bucket.web.id

  rule {
    id     = "housekeeping"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 30
    }

    expiration {
      expired_object_delete_marker = true
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.web]
}

# Only this distribution reads the bucket (origin access control: CloudFront
# signs its requests, the bucket checks which distribution they come from).
data "aws_iam_policy_document" "web_bucket" {
  statement {
    sid       = "CloudFrontReads"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.web.arn}/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.web.arn]
    }
  }

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.web.arn,
      "${aws_s3_bucket.web.arn}/*",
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

resource "aws_s3_bucket_policy" "web" {
  bucket = aws_s3_bucket.web.id
  policy = data.aws_iam_policy_document.web_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.web]
}

# --- Files ---------------------------------------------------------------------

# The page is deployed by the same apply as everything else: one object per
# file, replaced when the file changes. `no-cache` makes the browser ask every
# time whether a file changed (a cheap 304), so a deploy is seen at once; the
# fonts never change and are kept for a year.
resource "aws_s3_object" "web" {
  for_each = local.web_files

  bucket        = aws_s3_bucket.web.id
  key           = each.value
  source        = "${local.web_root}/${each.value}"
  source_hash   = filemd5("${local.web_root}/${each.value}")
  content_type  = lookup(local.web_content_types, reverse(split(".", each.value))[0], "application/octet-stream")
  cache_control = startswith(each.value, "fonts/") ? "public, max-age=31536000, immutable" : "no-cache"
}

# What the page needs to know about this environment. Nothing in it is a
# secret: the client id and the runtime's ARN are useless without a sign-in.
resource "aws_s3_object" "web_config" {
  bucket = aws_s3_bucket.web.id
  key    = "config.js"

  content = "window.REPORTS_CONFIG = ${jsonencode({
    region            = local.region
    client_id         = one(aws_cognito_user_pool_client.web[*].id)
    hosted_domain     = local.hosted_domain
    identity_provider = local.native_sign_in ? "COGNITO" : local.saml_provider_name
    runtime_arn       = one(aws_bedrockagentcore_agent_runtime.agent[*].agent_runtime_arn)
  })};\n"

  content_type  = local.web_content_types["js"]
  cache_control = "no-cache"
}

# --- The page's own address ----------------------------------------------------

# reports[.dev].apps.example.com. The certificate is made here, in the app's
# account; the zone apps.example.com is in the Networking account and is
# managed by an administrator (the organization's foundations repository, networking/), so this stack
# writes no DNS. In order:
#
#   1. web_domain_name is set: the certificate is created and waits
#      (output web_certificate_validation).
#   2. That record, and the alias to the distribution, go into the zone.
#      ACM issues the certificate a few minutes later.
#   3. web_domain_attached = true: the distribution answers for the name.
#
# In us-east-1 because CloudFront reads certificates only from there. Public
# ACM certificates cost nothing and renew themselves for as long as the
# validation record stays in the zone.
resource "aws_acm_certificate" "web" {
  count    = local.web_has_domain ? 1 : 0
  provider = aws.us_east_1

  domain_name       = var.web_domain_name
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

# --- CloudFront ----------------------------------------------------------------

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "${var.name_prefix}reports-web-${var.environment}"
  description                       = "The reports page reads its bucket."
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

resource "aws_cloudfront_response_headers_policy" "web" {
  name    = "${var.name_prefix}reports-web-${var.environment}"
  comment = "Security headers of the reports page."

  security_headers_config {
    content_security_policy {
      content_security_policy = local.web_csp
      override                = true
    }

    content_type_options {
      override = true
    }

    frame_options {
      frame_option = "DENY"
      override     = true
    }

    referrer_policy {
      referrer_policy = "no-referrer"
      override        = true
    }

    strict_transport_security {
      access_control_max_age_sec = 63072000
      include_subdomains         = true
      override                   = true
    }
  }

  custom_headers_config {
    items {
      header   = "Permissions-Policy"
      value    = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
      override = true
    }

    items {
      header   = "Cross-Origin-Opener-Policy"
      value    = "same-origin"
      override = true
    }
  }
}

# No WAF: the distribution serves a handful of static files to two or three
# people; there is no form, no API and no data behind it (the agent has its
# own token check), and a web ACL costs more a month than the whole page.
# No access log, for the same reason: the sign-ins are in Cognito's and the
# agent's logs. TLS: with the page's own name the minimum is TLS 1.2
# (TLSv1.2_2021). Until the name is attached the cloudfront.net certificate
# fixes the minimum at TLSv1 (browsers negotiate 1.3 anyway) and CloudFront
# accepts no other value with it. AWS-0013 is ignored for that state only in
# spirit: trivy cannot see which branch is live, so check the tfvars, where
# web_domain_attached = true means TLS 1.2.
#trivy:ignore:AWS-0011
#trivy:ignore:AWS-0013
resource "aws_cloudfront_distribution" "web" {
  comment             = "Winelake Reports (${var.environment})"
  enabled             = true
  is_ipv6_enabled     = true
  http_version        = "http2and3"
  price_class         = "PriceClass_100" # Europe and North America: the cheapest class, the users are in Bulgaria
  default_root_object = "index.html"
  aliases             = local.web_domain_attached ? [var.web_domain_name] : []

  origin {
    origin_id                = "web"
    domain_name              = aws_s3_bucket.web.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
  }

  default_cache_behavior {
    target_origin_id           = "web"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.web.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = !local.web_domain_attached
    acm_certificate_arn            = local.web_domain_attached ? aws_acm_certificate.web[0].arn : null
    ssl_support_method             = local.web_domain_attached ? "sni-only" : null
    minimum_protocol_version       = local.web_domain_attached ? "TLSv1.2_2021" : "TLSv1"
  }
}
