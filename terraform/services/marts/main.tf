# The marts views (issue #93). Every view is two files in views/:
#   <name>.sql  the SELECT, reviewed as SQL in the pull request
#   <name>.yml  a description and the columns the SELECT returns, with their
#               Athena types, in the same order
# A new view is two new files and no change here. Deleting the files deletes
# the view on the next apply; a rename is a delete plus a create, so anyone
# querying the old name breaks (say so in that PR).
#
# Terraform writes each view straight into Glue, in the form Athena itself
# would write it: CI may not run Athena queries (DenyQueries in ci_guardrails),
# so no CREATE VIEW. Glue checks nothing: a wrong SELECT or a column list
# that doesn't match it fails only when someone queries the view ("view is
# stale"). Every PR that changes a view, or a curated table a view reads,
# queries those views in a dev run.
#
# The SQL is base64 inside view_original_text, so the plan only shows which
# view changed. Review the .sql diff.

locals {
  views_dir = "${path.module}/views"

  # Both files of every view. A .sql without its .yml, or the other way
  # round, fails the plan on the missing file.
  view_names = toset([
    for f in fileset(local.views_dir, "*.{sql,yml}") : replace(f, "/\\.(sql|yml)$/", "")
  ])

  views = {
    for name in local.view_names : name => merge(
      yamldecode(file("${local.views_dir}/${name}.yml")),
      # db_prefix: the views name curated.x; next to another lake the
      # databases are winelake_curated, so the names are rewritten here.
      { sql = replace(trimspace(file("${local.views_dir}/${name}.sql")), "/\\b(curated_pii|curated|marts)\\./", "${var.db_prefix}$1.") },
    )
  }

  # Athena type -> Glue type. decimal(p,s) is the same in both. Anything
  # else is not in the list on purpose and stops the plan (precondition
  # below): a type passed through unchanged would make a broken view that
  # nobody notices until it is queried.
  glue_types = {
    varchar   = "string"
    integer   = "int"
    bigint    = "bigint"
    smallint  = "smallint"
    tinyint   = "tinyint"
    double    = "double"
    real      = "float"
    boolean   = "boolean"
    date      = "date"
    timestamp = "timestamp"
  }

  columns = {
    for name, view in local.views : name => [
      for c in view.columns : {
        name   = c.name
        athena = c.type
        glue = (can(regex("^decimal\\([0-9]+,[0-9]+\\)$", c.type))
          ? c.type
        : lookup(local.glue_types, c.type, null))
      }
    ]
  }
}

resource "aws_glue_catalog_table" "view" {
  for_each = local.views

  database_name = var.database
  name          = each.key
  description   = trimspace(each.value.description)
  table_type    = "VIRTUAL_VIEW"

  parameters = {
    presto_view = "true"
    comment     = "Presto View"
  }

  # What Athena reads: the SQL and the columns, as base64 JSON.
  view_original_text = "/* Presto View: ${base64encode(jsonencode({
    originalSql = each.value.sql
    catalog     = "awsdatacatalog"
    schema      = var.database
    columns     = [for c in local.columns[each.key] : { name = c.name, type = c.athena }]
  }))} */"
  view_expanded_text = "/* Presto View */"

  storage_descriptor {
    dynamic "columns" {
      for_each = local.columns[each.key]
      content {
        name = columns.value.name
        type = columns.value.glue
      }
    }
  }

  lifecycle {
    precondition {
      condition = alltrue([for c in local.columns[each.key] : c.glue != null])
      error_message = "marts view ${each.key}: unknown column type: ${join(", ", [
        for c in local.columns[each.key] : "${c.name} ${c.athena}" if c.glue == null
      ])}. Add it to glue_types in terraform/services/marts/main.tf."
    }
  }
}
