"""Transform Lambda (issue #56): one night's raw CSVs -> typed Parquet in stage.

For each raw dt=<date>/<TABLE>.csv.gz: decode cp1251 to a UTF-8 temp file,
let DuckDB read it with every column as text, and write one Parquet file to
stage <table>/dt=<date>/data.parquet with the names and types from the
registry (schemas/<TABLE>.yml). Everything is carried (docs/architecture.md
5.2): an unknown column goes through as text under its source name, a table
with no registry file goes through all text, dropped columns are left out, a
missing expected column is written empty. A value that cannot be cast
becomes null and is counted per column. Logs and errors hold table and
column names and counts only, never values.

Erasing a person (#148, docs/erase-a-person.md): the night is given the ids
on the erasure list and the rules in schemas/erasure/columns.yml. In a
drop_rows_by table the person's rows are left out; in each of a table's
code_columns the code becomes -1 and the columns that could still name the person are
emptied. Only counts of erased rows are reported, never the ids.
"""

from __future__ import annotations

import csv
import os
import re

import duckdb

from lakecore.decode import decode_gzip_file
from lakecore.erasure import ERASED_ID, ErasureListError, listed_columns

DATE_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Registry type -> DuckDB type. Anything else in a schema is a registry error.
SIMPLE_TYPES = {
    "bigint": "BIGINT",
    "int": "INTEGER",
    "boolean": "BOOLEAN",
    "string": "VARCHAR",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
}
DECIMAL = re.compile(r"^decimal\((\d+),\s*(\d+)\)$")

# The registry writes dates the Java way ("dd.MM.yyyy HH:mm:ss");
# DuckDB's strptime wants "%d.%m.%Y %H:%M:%S".
FORMAT_TOKENS = [("yyyy", "%Y"), ("MM", "%m"), ("dd", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S")]


class TransformError(Exception):
    """A table or the night cannot be transformed. Names and counts only."""


def check_date(date: str) -> str:
    if not isinstance(date, str) or not DATE_FORMAT.match(date):
        raise ValueError(f"date must be YYYY-MM-DD, got {date!r}")
    return date


def duckdb_type(registry_type: str) -> str:
    """'decimal(18,2)' -> 'DECIMAL(18,2)', 'bigint' -> 'BIGINT'."""
    match = DECIMAL.match(registry_type)
    if match:
        return f"DECIMAL({match.group(1)},{match.group(2)})"
    if registry_type in SIMPLE_TYPES:
        return SIMPLE_TYPES[registry_type]
    raise ValueError(f"unknown type in the registry: {registry_type!r}")


def strptime_format(java_format: str) -> str:
    """'dd.MM.yyyy HH:mm:ss' -> '%d.%m.%Y %H:%M:%S'."""
    result = java_format
    for token, replacement in FORMAT_TOKENS:
        result = result.replace(token, replacement)
    return result


def quote(name: str) -> str:
    """A column name as a DuckDB identifier, whatever it contains."""
    return '"' + name.replace('"', '""') + '"'


def sql_text(value: str) -> str:
    """A Python string as a DuckDB string literal."""
    return "'" + value.replace("'", "''") + "'"


def input_value(column: str, kind: str) -> str:
    """The source value as a typed column sees it: trimmed, blank -> null.

    Only for date and timestamp columns, the ERP's zero dates also mean
    "no date" -> null: "00.00.0000" and Delphi's day 0, "30.12.1899" (issue
    #91), each alone or with " 00:00:00". They are expected nulls, not
    failures. Any other day, 31.12.1899 included, stays a date.

    A 0 or 0.00 in a number or boolean column is a real value and stays
    (PR review: zeros were turned into nulls).
    """
    trimmed = f"NULLIF(TRIM({quote(column)}), '')"
    if kind in ("date", "timestamp"):
        return f"CASE WHEN regexp_full_match({trimmed}, '(00\\.00\\.0000|30\\.12\\.1899)( 00:00:00)?') THEN NULL ELSE {trimmed} END"
    return trimmed


def text_value(column: str, trim: bool) -> str:
    """A text column: blank -> null; trimmed only when the registry says so."""
    if trim:
        return f"NULLIF(TRIM({quote(column)}), '')"
    return f"CASE WHEN TRIM({quote(column)}) = '' THEN NULL ELSE {quote(column)} END"


def typed_value(column: str, spec: dict) -> str:
    """The SQL for one registry column. A value that cannot be cast gives null."""
    kind = spec["type"]
    if kind == "string":
        return text_value(column, spec.get("transform") == "trim")
    if kind in ("date", "timestamp"):
        if "format" not in spec:
            raise ValueError(f"{spec.get('name')}: a {kind} needs a format in the registry")
        fmt = sql_text(strptime_format(spec["format"]))
        return f"CAST(TRY_STRPTIME({input_value(column, kind)}, {fmt}) AS {duckdb_type(kind)})"
    value = input_value(column, kind)
    if kind in ("int", "bigint"):
        # TRY_CAST('12.50' AS INTEGER) is 13 in DuckDB, with no error. Only a
        # whole number is cast; anything else is null and counted as a failure.
        return f"CASE WHEN regexp_full_match({value}, '[+-]?[0-9]+') THEN TRY_CAST({value} AS {duckdb_type(kind)}) END"
    match = DECIMAL.match(kind)
    if match:
        # TRY_CAST('12.555' AS DECIMAL(18,2)) is 12.56 and '1e2' is 100.00, both
        # without an error. Only plain digits with at most the column's scale
        # are cast; anything else is null and counted (PR #63 review). A value
        # too big for the precision is null from TRY_CAST and counted too.
        scale = int(match.group(2))
        fraction = f"(\\.[0-9]{{1,{scale}}})?" if scale else ""
        return (
            f"CASE WHEN regexp_full_match({value}, '[+-]?[0-9]+{fraction}') "
            f"THEN TRY_CAST({value} AS {duckdb_type(kind)}) END"
        )
    return f"TRY_CAST({value} AS {duckdb_type(kind)})"


def erased_condition(raw_column: str, ids: list[int]) -> str:
    """True on a row whose code is on the erasure list; never null, so a row
    with an empty code is kept as it is."""
    values = ", ".join(str(int(i)) for i in ids)
    return f"COALESCE(TRY_CAST(NULLIF(TRIM({quote(raw_column)}), '') AS BIGINT) IN ({values}), false)"


def erasure_plan(present: dict[str, str], schema: dict | None, erasure: dict | None) -> dict | None:
    """What erasing does to this table, or None when nothing is erased here.

    erasure = {"rule": a table's rule from columns.yml, "ids": the list}.
    Returns {"condition": SQL true on an erased row, "drop": bool,
    "codes": {source column: SQL true when that column's code is erased},
    "empty": source columns to empty on erased rows}.
    """
    if not erasure or not erasure.get("ids") or not erasure.get("rule"):
        return None
    rule = erasure["rule"]
    missing = [c for c in listed_columns(rule) if c not in present]
    if missing:
        # validate checks this first; here as well, so the erasing can never
        # be skipped quietly.
        raise ErasureListError(f"a column on the erasure list is missing from the header: {missing}")
    keys = [rule["drop_rows_by"]] if rule.get("drop_rows_by") else list(rule["code_columns"])
    codes = {c: erased_condition(present[c], erasure["ids"]) for c in keys}
    if schema is None:
        empty = list(rule.get("empty") or [])
    else:
        # In a registered table: every column that can hold personal data.
        empty = [c["source"] for c in schema.get("columns") or [] if c.get("pii") or c.get("pii_unless")]
    return {
        "condition": " OR ".join(f"({c})" for c in codes.values()),
        "drop": "drop_rows_by" in rule,
        "codes": {} if "drop_rows_by" in rule else codes,
        "empty": [c for c in empty if c not in codes],
    }


def erase_value(expr: str, source: str, erase: dict | None, text: bool) -> str:
    """The column's SQL with the erasing applied, when it applies."""
    if not erase or erase["drop"]:
        return expr
    if source in erase["codes"]:
        # Only this column's own code: a row can carry two contractors (OBJ1003).
        erased = sql_text(str(ERASED_ID)) if text else str(ERASED_ID)
        return f"CASE WHEN {erase['codes'][source]} THEN {erased} ELSE {expr} END"
    if source in erase["empty"]:
        return f"CASE WHEN {erase['condition']} THEN NULL ELSE {expr} END"
    return expr


def plan_table(header: list[str], schema: dict | None, erasure: dict | None = None) -> dict:
    """Decide what each column becomes. Returns:

    select           SQL expressions, in output order
    checks           {output name: (input SQL, typed SQL)} for counting cast failures
    new_columns      source columns the registry does not know (carried as text)
    missing_columns  registry columns the header does not have (written empty)
    where            SQL that keeps a row ("true" unless rows are erased)
    erased           SQL that is true on an erased row, or None
    """
    present = {name.strip(): name for name in header}
    select, checks, new, missing = [], {}, [], []
    erase = erasure_plan(present, schema, erasure)
    where = f"NOT {erase['condition']}" if erase and erase["drop"] else "true"
    erased = erase["condition"] if erase else None

    if schema is None:
        select = [f"{erase_value(text_value(raw, False), name, erase, True)} AS {quote(name)}"
                  for name, raw in present.items()]
        return {"select": select, "checks": checks, "new_columns": [], "missing_columns": [],
                "where": where, "erased": erased}

    columns = {c["source"]: c for c in schema.get("columns") or []}
    unknown = {c["source"] for c in schema.get("unknown") or []}
    dropped = {c["source"] for c in schema.get("dropped") or []}

    for name, raw in present.items():
        if name in dropped:
            continue
        if name in columns:
            spec = columns[name]
            typed = typed_value(raw, spec)
            select.append(f"{erase_value(typed, name, erase, spec['type'] == 'string')} AS {quote(spec['name'])}")
            if spec["type"] != "string":
                checks[spec["name"]] = (input_value(raw, spec["type"]), typed)
        else:
            select.append(f"{erase_value(text_value(raw, False), name, erase, True)} AS {quote(name)}")
            if name not in unknown:
                new.append(name)

    for source, spec in columns.items():
        if source not in present:
            select.append(f"CAST(NULL AS {duckdb_type(spec['type'])}) AS {quote(spec['name'])}")
            missing.append(source)
    for source in sorted(unknown):
        if source not in present and source not in dropped:
            select.append(f"CAST(NULL AS VARCHAR) AS {quote(source)}")
            missing.append(source)

    return {"select": select, "checks": checks, "new_columns": new, "missing_columns": missing,
            "where": where, "erased": erased}


def connect(tmp_dir: str) -> duckdb.DuckDBPyConnection:
    """DuckDB in memory, spilling to /tmp, never downloading an extension."""
    return duckdb.connect(config={
        "temp_directory": os.path.join(tmp_dir, "duckdb"),
        "home_directory": tmp_dir,
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    })


def read_header(csv_path: str, table: str) -> list[str]:
    """The column names from the file's first line."""
    with open(csv_path, encoding="utf-8", newline="") as f:
        header = next(csv.reader(f), None)
    if not header:
        raise TransformError(f"{table}: the file has no header line")
    names = [name.strip() for name in header]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise TransformError(f"{table}: duplicate columns in the header: {duplicates}")
    return header


def transform_table(conn, table: str, csv_path: str, schema: dict | None, parquet_path: str,
                    erasure: dict | None = None) -> dict:
    """One UTF-8 CSV -> one Parquet file. Returns names and counts only.

    The columns are taken from the header and given to DuckDB (no
    auto-detection): with detection on, DuckDB 1.5.6 returned zero rows, with
    no error, for a file where one row had a value too many. Now any row with
    the wrong number of values fails the table (strict_mode).
    """
    header = read_header(csv_path, table)
    columns = "{" + ", ".join(f"{sql_text(name)}: 'VARCHAR'" for name in header) + "}"
    source = (
        f"read_csv({sql_text(csv_path)}, header = true, auto_detect = false, columns = {columns}, "
        f"delim = ',', quote = '\"', escape = '\"', strict_mode = true, null_padding = false)"
    )
    try:
        plan = plan_table(header, schema, erasure)
    except ErasureListError as error:
        raise TransformError(f"{table}: {error}") from None
    try:
        query = f"SELECT {', '.join(plan['select'])} FROM {source} WHERE {plan['where']}"
        conn.execute(f"COPY ({query}) TO {sql_text(parquet_path)} (FORMAT parquet)")
        rows = conn.execute(f"SELECT count(*) FROM read_parquet({sql_text(parquet_path)})").fetchone()[0]
        failures = {}
        if plan["checks"]:
            counts = ", ".join(
                f"count(*) FILTER (WHERE ({inp}) IS NOT NULL AND ({typed}) IS NULL)"
                for inp, typed in plan["checks"].values()
            )
            values = conn.execute(f"SELECT {counts} FROM {source}").fetchone()
            failures = {name: n for name, n in zip(plan["checks"], values) if n}
        erased_rows = 0
        if plan["erased"]:
            erased_rows = conn.execute(f"SELECT count(*) FILTER (WHERE {plan['erased']}) FROM {source}").fetchone()[0]
    except duckdb.Error as error:
        # The class name only: DuckDB's messages can quote the line it could
        # not read. InvalidInputException = a broken CSV (e.g. a row with the
        # wrong number of values).
        raise TransformError(f"{table}: DuckDB could not transform it ({type(error).__name__})") from None

    return {
        "rows": rows,
        "new_columns": plan["new_columns"],
        "missing_columns": plan["missing_columns"],
        "cast_failures": failures,
        "registry": schema is not None,
        "erased_rows": int(erased_rows),
    }


def table_name(key: str) -> str:
    """'dt=2026-03-02/OBJ520.csv.gz' -> 'OBJ520'."""
    return key.rsplit("/", 1)[-1].removesuffix(".csv.gz")


def stage_key(table: str, date: str) -> str:
    """('OBJ520', '2026-03-02') -> 'obj520/dt=2026-03-02/data.parquet'."""
    return f"{table.lower()}/dt={check_date(date)}/data.parquet"


def raw_keys(s3_client, raw_bucket: str, date: str) -> list[str]:
    """Every <TABLE>.csv.gz archive wrote for that night, sorted."""
    prefix = f"dt={check_date(date)}/"
    keys = []
    for page in s3_client.get_paginator("list_objects_v2").paginate(Bucket=raw_bucket, Prefix=prefix):
        keys += [obj["Key"] for obj in page.get("Contents", []) if obj["Key"].endswith(".csv.gz")]
    return sorted(keys)


def transform_night(s3_client, raw_bucket: str, stage_bucket: str, date: str,
                    registry: dict, tmp_dir: str = "/tmp", erasure: dict | None = None) -> dict:
    """All tables of one night, stopping at the first one that fails.

    erasure = {"ids": [...], "tables": {table: rule}} from the erasure list
    and schemas/erasure/columns.yml; None only in tests that are not about it.
    """
    keys = raw_keys(s3_client, raw_bucket, date)
    if not keys:
        raise TransformError(f"no tables in raw for {date}")

    ids = (erasure or {}).get("ids") or []
    rules = (erasure or {}).get("tables") or {}
    result = {"tables": {}, "rows": 0, "cast_failures": 0, "erased_rows": 0}
    conn = connect(tmp_dir)
    try:
        for key in keys:
            table = table_name(key)
            gz_path = os.path.join(tmp_dir, f"{table}.csv.gz")
            csv_path = os.path.join(tmp_dir, f"{table}.csv")
            parquet_path = os.path.join(tmp_dir, f"{table}.parquet")
            try:
                s3_client.download_file(Bucket=raw_bucket, Key=key, Filename=gz_path)
                decode_gzip_file(gz_path, csv_path, table)
                stats = transform_table(conn, table, csv_path, registry.get(table), parquet_path,
                                        {"ids": ids, "rule": rules.get(table)})
                with open(parquet_path, "rb") as body:
                    s3_client.put_object(Bucket=stage_bucket, Key=stage_key(table, date), Body=body)
            finally:
                for path in (gz_path, csv_path, parquet_path):
                    if os.path.exists(path):
                        os.remove(path)
            stats["file"] = stage_key(table, date)
            result["tables"][table] = stats
            result["rows"] += stats["rows"]
            result["cast_failures"] += sum(stats["cast_failures"].values())
            result["erased_rows"] += stats["erased_rows"]
    finally:
        conn.close()
    # One top-level field the state machine can test without looking into
    # every table: a night with changes still succeeds, but gets one message.
    result["changes"] = changed_tables(result["tables"])
    return result


def changed_tables(tables: dict) -> dict:
    """Only the tables that differ from the registry or had cast failures, and
    only what differs: new or missing columns and failures per column. Names
    and counts only. Empty when the night matched the registry."""
    return {
        t: {k: s[k] for k in ("new_columns", "missing_columns", "cast_failures") if s[k]}
        for t, s in tables.items()
        if s["new_columns"] or s["missing_columns"] or s["cast_failures"]
    }


def summary(date: str, result: dict) -> str:
    """One log line: names and counts only."""
    return (
        f"{date}: tables={len(result['tables'])}, rows={result['rows']}, "
        f"cast_failures={result['cast_failures']}, erased_rows={result.get('erased_rows', 0)}, "
        f"changes={changed_tables(result['tables'])}"
    )


def lambda_handler(event, context):
    """Entry point. Event: {"date": "YYYY-MM-DD"}. Returns the result as JSON,
    or raises, so the state machine stops."""
    import boto3  # here, not at the top, so the tests do not need boto3

    from lakecore.erasure import load_columns, read_list
    from lakecore.registry import load_registry

    date = event["date"]
    s3 = boto3.client("s3")
    # Fail closed (#148): without a readable list the night stops here, before
    # anything is written to stage.
    try:
        ids = read_list(s3, os.environ["ERASURE_LIST_BUCKET"], os.environ["ERASURE_LIST_KEY"])
    except ErasureListError as error:
        raise TransformError(str(error)) from None
    erasure = {"ids": ids, "tables": load_columns()}
    result = transform_night(
        s3, os.environ["RAW_BUCKET"], os.environ["STAGE_BUCKET"], date, load_registry(), erasure=erasure
    )
    print(summary(date, result))
    return result
