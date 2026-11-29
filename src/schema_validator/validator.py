"""Checks the schema registry in schemas/: one YAML file per ERP table.

It only reads the YAML files. It never reads exported data.
"""

import re
from pathlib import Path

import yaml


def load_registry(schemas_dir: Path) -> dict[str, dict]:
    """Read every *.yml file in schemas_dir.

    Returns {file name without .yml: parsed file}, e.g. {"OBJ210": {...}}.
    """
    registry = {}
    for path in sorted(schemas_dir.glob("*.yml")):
        with path.open(encoding="utf-8") as f:
            registry[path.stem] = yaml.safe_load(f)
    return registry


REQUIRED_TABLE_FIELDS = ["source_table", "curated_table", "primary_key", "columns"]
REQUIRED_COLUMN_FIELDS = ["source", "name", "type"]


def check_required_fields(file_name: str, schema: dict) -> list[str]:
    """Return one error message per missing field. Empty list = all good."""
    errors = []

    for field in REQUIRED_TABLE_FIELDS:
        if field not in schema:
            errors.append(f"{file_name}: missing '{field}'")

    for i, column in enumerate(schema.get("columns", []), start=1):
        for field in REQUIRED_COLUMN_FIELDS:
            if field not in column:
                errors.append(f"{file_name}: column {i} is missing '{field}'")

    for entry in schema.get("dropped", []):
        if "source" not in entry or "reason" not in entry:
            errors.append(f"{file_name}: every dropped column needs 'source' and 'reason'")

    for entry in schema.get("unknown", []):
        if "source" not in entry:
            errors.append(f"{file_name}: every unknown column needs 'source'")

    return errors


def _repeated(values: list[str]) -> list[str]:
    """Values that appear more than once, each listed once, in order."""
    seen, repeated = set(), []
    for value in values:
        if value in seen and value not in repeated:
            repeated.append(value)
        seen.add(value)
    return repeated


def check_duplicates(file_name: str, schema: dict) -> list[str]:
    """Every source column appears once in the whole file (columns, dropped or
    unknown together), and every readable name appears once."""
    errors = []

    sources = [
        entry.get("source")
        for section in ("columns", "dropped", "unknown")
        for entry in schema.get(section, [])
    ]
    for source in _repeated(sources):
        errors.append(f"{file_name}: source column '{source}' is listed more than once")

    names = [column.get("name") for column in schema.get("columns", [])]
    for name in _repeated(names):
        errors.append(f"{file_name}: name '{name}' is used more than once")

    return errors


# The types the reference files use. Every one has a matching Glue/Athena type.
SIMPLE_TYPES = {"string", "int", "bigint", "boolean", "date", "timestamp"}
DECIMAL_TYPE = re.compile(r"decimal\((\d+),(\d+)\)")


def is_known_type(type_name) -> bool:
    if type_name in SIMPLE_TYPES:
        return True
    match = DECIMAL_TYPE.fullmatch(str(type_name))
    # decimal(precision,scale): scale can't be bigger than precision
    return bool(match) and int(match.group(2)) <= int(match.group(1))


def check_types(file_name: str, schema: dict) -> list[str]:
    errors = []
    for column in schema.get("columns", []):
        if "type" in column and not is_known_type(column["type"]):
            errors.append(
                f"{file_name}: column '{column.get('source')}' has unknown type '{column['type']}'"
            )
    return errors


def check_primary_key(file_name: str, schema: dict) -> list[str]:
    """Every name in primary_key must be the name of a column in the file."""
    errors = []
    names = {column.get("name") for column in schema.get("columns", [])}
    for key in schema.get("primary_key", []):
        if key not in names:
            errors.append(f"{file_name}: primary key '{key}' is not a column name")
    return errors


def check_foreign_key_min_match(file_name: str, schema: dict) -> list[str]:
    """foreign_key_min_match is the percent of non-empty values that must find
    their target (the checks step, #75): a number from 0 to 100, only on a
    column with a foreign_key."""
    errors = []
    for column in schema.get("columns") or []:
        if "foreign_key_min_match" not in column:
            continue
        value = column["foreign_key_min_match"]
        where = f"{file_name}: column '{column.get('source')}'"
        if "foreign_key" not in column:
            errors.append(f"{where} has foreign_key_min_match but no foreign_key")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
            errors.append(f"{where}: foreign_key_min_match must be a number from 0 to 100")
    return errors


# The types a "0 means no link" foreign key can have: checks compares with 0.
WHOLE_NUMBER_TYPES = {"bigint", "int"}


def check_zero_means_none(file_name: str, schema: dict) -> list[str]:
    """zero_means_none: true says the ERP writes 0 for "no link" in this column,
    so checks leaves the zeros out of the match rate. Only on a column with a
    foreign_key and a whole-number type. (Being true or false is checked with
    the other flags.)"""
    errors = []
    for column in schema.get("columns") or []:
        if "zero_means_none" not in column:
            continue
        where = f"{file_name}: column '{column.get('source')}'"
        if "foreign_key" not in column:
            errors.append(f"{where} has zero_means_none but no foreign_key")
        elif column.get("type") not in WHOLE_NUMBER_TYPES:
            errors.append(f"{where} has zero_means_none but type {column.get('type')!r}, "
                          f"it must be bigint or int")
    return errors


def check_foreign_keys(registry: dict[str, dict]) -> list[str]:
    """A foreign_key like "OBJ520.ID" must point to a table in the registry and
    to a source column of that table, unless the column is marked
    foreign_key_pending: true (the target table is not in the registry yet)."""
    errors = []
    for file_name, schema in registry.items():
        for column in schema.get("columns", []):
            target = column.get("foreign_key")
            if target is None or column.get("foreign_key_pending") is True:
                continue

            table, _, target_column = str(target).partition(".")
            if table not in registry:
                errors.append(
                    f"{file_name}: column '{column.get('source')}' points to {target}, "
                    f"but {table} is not in the registry (mark it foreign_key_pending: true)"
                )
                continue

            target_sources = {c.get("source") for c in registry[table].get("columns", [])}
            if target_column not in target_sources:
                errors.append(
                    f"{file_name}: column '{column.get('source')}' points to {target}, "
                    f"but {table} has no column {target_column}"
                )
    return errors


# Every field the registry may use. A field that is not listed here is an error,
# so a typo like "pi: true" fails instead of silently switching a flag off.
KNOWN_TABLE_FIELDS = {
    "source_table", "curated_table", "description", "primary_key", "grain",
    "volume_hint", "partition_by", "currency_rules", "columns", "dropped", "unknown",
}
KNOWN_COLUMN_FIELDS = {
    "source", "name", "type", "description", "caution", "transform", "format",
    "nullable", "required", "pii", "pii_unless", "foreign_key", "foreign_key_pending",
    "foreign_key_min_match", "zero_means_none", "currency",
}
KNOWN_DROPPED_FIELDS = {"source", "reason", "strip_from_raw"}
KNOWN_UNKNOWN_FIELDS = {"source", "observed", "note"}

# Flags that must be exactly true or false (not "yes", not "true" in quotes).
BOOLEAN_COLUMN_FIELDS = ["pii", "nullable", "required", "foreign_key_pending", "zero_means_none"]


def check_known_fields(file_name: str, schema: dict) -> list[str]:
    """Every field must be one we know, and every flag must be true or false."""
    errors = []

    for field in schema:
        if field not in KNOWN_TABLE_FIELDS:
            errors.append(f"{file_name}: unknown field '{field}'")

    sections = [
        ("columns", KNOWN_COLUMN_FIELDS),
        ("dropped", KNOWN_DROPPED_FIELDS),
        ("unknown", KNOWN_UNKNOWN_FIELDS),
    ]
    for section, known in sections:
        for entry in schema.get(section) or []:
            for field in entry:
                if field not in known:
                    errors.append(
                        f"{file_name}: {section} entry '{entry.get('source')}' "
                        f"has unknown field '{field}'"
                    )

    for column in schema.get("columns") or []:
        for flag in BOOLEAN_COLUMN_FIELDS:
            if flag in column and not isinstance(column[flag], bool):
                errors.append(
                    f"{file_name}: column '{column.get('source')}' has {flag}: "
                    f"{column[flag]!r}, it must be true or false"
                )

    # strip_from_raw decides whether a column (the password) is removed before
    # raw, so a typo like strip_from_raw: "yes" must not get through either.
    for entry in schema.get("dropped") or []:
        if "strip_from_raw" in entry and not isinstance(entry["strip_from_raw"], bool):
            errors.append(
                f"{file_name}: dropped entry '{entry.get('source')}' has strip_from_raw: "
                f"{entry['strip_from_raw']!r}, it must be true or false"
            )

    return errors


def check_file_name(file_name: str, schema: dict) -> list[str]:
    """The file name must equal source_table: OBJ520.yml has source_table: OBJ520.
    The foreign key check finds tables by file name, so a mismatch breaks it."""
    source_table = schema.get("source_table")
    if source_table is None or str(source_table) == file_name:
        return []  # a missing source_table is already reported by check_required_fields
    return [f"{file_name}: file name does not match source_table '{source_table}'"]


def check_pii_unless(file_name: str, schema: dict) -> list[str]:
    """pii_unless: {column: Q31, in: [0, 4]} means "personal data, except on rows
    where Q31 is 0 or 4". It lists the SAFE values, so an empty or new value stays
    personal data. The column it names must be a column in the same file, and the
    column that has pii_unless must have pii: true."""
    errors = []
    sources = {c.get("source") for c in schema.get("columns") or []}

    for column in schema.get("columns") or []:
        rule = column.get("pii_unless")
        if rule is None:
            continue
        where = f"{file_name}: column '{column.get('source')}'"

        if column.get("pii") is not True:
            errors.append(f"{where} has pii_unless but not pii: true")

        if not isinstance(rule, dict) or set(rule) != {"column", "in"}:
            errors.append(f"{where}: pii_unless must have exactly 'column' and 'in'")
            continue

        if rule["column"] not in sources:
            errors.append(f"{where}: pii_unless column '{rule['column']}' is not a column in {file_name}")

        if not isinstance(rule["in"], list) or not rule["in"]:
            errors.append(f"{where}: pii_unless 'in' must be a non-empty list of values")

    return errors


ERASURE_FILE = "erasure/columns.yml"
ERASURE_RULE_FIELDS = {"drop_rows_by", "code_columns", "empty"}


def check_erasure_columns(erasure: dict | None, registry: dict[str, dict]) -> list[str]:
    """schemas/erasure/columns.yml (#148): where a contractor's code sits per
    table. Each table has exactly one of drop_rows_by (a column) or
    code_columns (a list of columns).
    - In a table with a registry file, every column must be one of its source
      columns, a whole number, and a code column never part of the
      primary_key: every erased person becomes -1, so two of them would break
      the key. `empty` is not allowed there: its pii columns are emptied.
    - In a table without one, code_columns needs `empty`: the columns to
      empty on an erased row (may be [])."""
    where = ERASURE_FILE
    if not isinstance(erasure, dict) or not isinstance(erasure.get("tables"), dict) or not erasure["tables"]:
        return [f"{where}: missing, or no tables"]
    if erasure.get("target") != "GROWERS.ID":
        return [f"{where}: target must be GROWERS.ID"]
    errors = []
    for table, rule in erasure["tables"].items():
        if not isinstance(rule, dict):
            errors.append(f"{where}: {table} must be a mapping")
            continue
        unknown = sorted(set(rule) - ERASURE_RULE_FIELDS)
        if unknown:
            errors.append(f"{where}: {table} has unknown fields {unknown}")
        kinds = [k for k in ("drop_rows_by", "code_columns") if k in rule]
        if len(kinds) != 1:
            errors.append(f"{where}: {table} needs exactly one of drop_rows_by, code_columns")
            continue
        if kinds[0] == "code_columns":
            columns = rule["code_columns"]
            if not isinstance(columns, list) or not columns or len(set(columns)) != len(columns):
                errors.append(f"{where}: {table}: code_columns must be a list of different columns")
                continue
        else:
            columns = [rule["drop_rows_by"]]
        schema = registry.get(table)
        if schema is None:
            if kinds[0] == "code_columns" and not isinstance(rule.get("empty"), list):
                errors.append(f"{where}: {table} has no registry file, so it needs `empty` (a list, may be [])")
            continue
        if "empty" in rule:
            errors.append(f"{where}: {table} has a registry file: its pii columns are emptied, "
                          f"`empty` is not used")
        by_source = {c.get("source"): c for c in schema.get("columns") or []}
        for column in columns:
            spec = by_source.get(column)
            if spec is None:
                errors.append(f"{where}: {table}.{column} is not a column in {table}.yml")
                continue
            if spec.get("type") not in WHOLE_NUMBER_TYPES:
                errors.append(f"{where}: {table}.{column} must be bigint or int, not {spec.get('type')!r}")
            if kinds[0] == "code_columns" and spec.get("name") in (schema.get("primary_key") or []):
                errors.append(f"{where}: {table}.{column} is part of the primary_key: two erased "
                              f"people would both be -1")
    return errors


def load_erasure(schemas_dir: Path) -> dict | None:
    path = schemas_dir / ERASURE_FILE
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def validate(schemas_dir: Path) -> list[str]:
    """Runs every check on every YAML file and returns all errors together."""
    registry = load_registry(schemas_dir)
    errors = []
    for file_name, schema in registry.items():
        errors += check_required_fields(file_name, schema)
        errors += check_known_fields(file_name, schema)
        errors += check_file_name(file_name, schema)
        errors += check_pii_unless(file_name, schema)
        errors += check_foreign_key_min_match(file_name, schema)
        errors += check_zero_means_none(file_name, schema)
        errors += check_duplicates(file_name, schema)
        errors += check_types(file_name, schema)
        errors += check_primary_key(file_name, schema)
    errors += check_foreign_keys(registry)
    errors += check_erasure_columns(load_erasure(schemas_dir), registry)
    return errors


if __name__ == "__main__":
    # Usage: python validator.py [schemas_dir]   (default: ../../schemas)
    import sys

    default_dir = Path(__file__).resolve().parents[2] / "schemas"
    schemas_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else default_dir
    found = validate(schemas_dir)
    for error in found:
        print(error)
    print(f"{len(found)} error(s) in {schemas_dir}")
    sys.exit(1 if found else 0)
