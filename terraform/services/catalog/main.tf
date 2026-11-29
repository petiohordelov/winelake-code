# Catalog side of the lake (docs/architecture.md §5.4): one Glue database
# per zone. The databases are empty until the ingest pipeline creates
# tables. Names have no environment suffix because dev and prod are
# separate AWS accounts, and the analyst permission set in the organization's foundations repository
# expects exactly "curated" and "marts".
resource "aws_glue_catalog_database" "zone" {
  for_each = toset(["raw", "stage", "curated", "marts"])

  name        = "${var.db_prefix}${each.key}"
  description = "${each.key} zone of the ${var.environment} data lake"
}

# Personal data from curated (issue #74, docs/architecture.md 5.2). Its
# tables point under pii/ in the curated bucket. The name is fixed by the
# access rules in the organization's foundations repository: analysts and engineers are denied it, only
# the personal-data group (WinelakeAnalystPersonalData) may read it.
resource "aws_glue_catalog_database" "curated_pii" {
  name        = "${var.db_prefix}curated_pii"
  description = "Personal data from the curated zone of the ${var.environment} data lake (issue #74)"
}

# Workgroup for Winelake employees (docs/architecture.md §5.4). The analyst
# permission set in the organization's foundations repository only allows this workgroup, by name.
# A single query may scan at most 1 GiB, which caps the cost of a mistake.
resource "aws_athena_workgroup" "analysts" {
  name = "${var.name_prefix}analysts"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.analysts_query_limit_bytes

    result_configuration {
      output_location = "s3://${var.results_bucket}/${var.name_prefix}analysts/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# Workgroup for the people allowed to read personal data (issue #74). Athena
# writes every answer to S3 as a file, so an answer from curated_pii holds
# personal data: it must land under analysts-pii/, which analysts cannot read,
# not under analysts/. The permission set WinelakeAnalystPersonalData in
# the organization's foundations repository allows only this workgroup, by name. Same limits as
# analysts; the daily scan alarm comes from daily_scan_alarm_bytes.
resource "aws_athena_workgroup" "analysts_pii" {
  name = "${var.name_prefix}analysts-pii"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.analysts_query_limit_bytes

    result_configuration {
      output_location = "s3://${var.results_bucket}/${var.name_prefix}analysts-pii/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# Workgroups for Winelake Reports, the AI reports app
# (docs/project/AI_REPORTS_BUILD_PLAN.md). The agent runs every query as the
# user's role: reports-general-<env> may use only "reports", reports-pii-<env>
# only "reports-pii" (services/reports/roles.tf). Two workgroups for the same
# reason as analysts / analysts-pii: an answer from curated_pii is a file of
# personal data, so it must not land under a prefix the general role reads.
# Same 1 GiB per query as the analysts.
resource "aws_athena_workgroup" "reports" {
  for_each = toset(["reports", "reports-pii"])

  name = "${var.name_prefix}${each.key}"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.analysts_query_limit_bytes

    result_configuration {
      output_location = "s3://${var.results_bucket}/${var.name_prefix}${each.key}/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# Workgroup for the ingest pipeline (docs/architecture.md §5.4). Its own
# workgroup keeps the pipeline's query cost apart from the analysts' and
# its results under their own prefix. The limit is higher than for
# analysts because the nightly merge reads whole tables, but it still
# stops a runaway query.
resource "aws_athena_workgroup" "pipeline" {
  name = "${var.name_prefix}pipeline"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.pipeline_query_limit_bytes

    result_configuration {
      output_location = "s3://${var.results_bucket}/pipeline/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# AWS creates the "primary" workgroup in every account and it can't be
# deleted. A query that names no workgroup lands here, so it gets the same
# rules as analysts instead of being an open door: 1 GiB per query,
# enforced settings, results encrypted with the lake key under their own
# prefix. Nobody is meant to use it. It is taken over with an import
# block in envs/<env>/main.tf.
resource "aws_athena_workgroup" "primary" {
  # Off where another stack in the account already owns "primary" (winelake
  # next to another data lake).
  count = var.manage_primary_workgroup ? 1 : 0

  name = "primary"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.analysts_query_limit_bytes

    result_configuration {
      output_location = "s3://${var.results_bucket}/primary/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# Daily scan alarm per workgroup (docs/architecture.md §5.4). Athena has
# no monthly cap that stops queries, only the per-query limit above. This
# tells us the same day when a workgroup scans more than it should, for
# example a loop of queries that are each under the limit. It only mails;
# nothing is stopped. Monthly spend is covered by the account budgets.
resource "aws_cloudwatch_metric_alarm" "daily_scan" {
  for_each = var.daily_scan_alarm_bytes

  alarm_name        = "${var.name_prefix}athena-${each.key}-${var.environment}-daily-scan"
  alarm_description = "Athena workgroup ${each.key} scanned more than ${each.value} bytes in one day. Check the workgroup's query history."

  namespace   = "AWS/Athena"
  metric_name = "ProcessedBytes"
  dimensions = {
    WorkGroup = "${var.name_prefix}${each.key}"
  }

  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = each.value
  comparison_operator = "GreaterThanThreshold"

  # No queries means no data, which is the normal state, not an alarm.
  treat_missing_data = "notBreaching"

  alarm_actions = [var.pipeline_topic_arn]
}

moved {
  from = aws_athena_workgroup.primary
  to   = aws_athena_workgroup.primary[0]
}
