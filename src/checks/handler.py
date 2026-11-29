"""Checks (issue #75): data-quality checks on one night, after transform and
before the merge, so a night that fails a hard check never reaches curated.

The state machine runs this once per night, with transform's output. It looks
only at the tables the registry knows (schemas/*.yml), reading tonight's stage
files with DuckDB:

  fails the night (ChecksError):
    1. a registry table is not in tonight's export;
    2. a table shrank more than CHECKS_MAX_SHRINK_PERCENT against the last
       night that reached curated: the rows the merge marked on the curated
       table (merged_rows, next to merged_night). A rerun of that same night
       is checked against it too: the merge undoes the night first, so a half
       re-upload would otherwise mark half the keys deleted. Tables marked
       before merged_rows existed compare with that night's stage file. Not
       checked on a table's first night, below CHECKS_MIN_ROWS_FOR_SHRINK rows,
       for a night older than curated's (the merge skips it), or when the
       stage file is gone (stage keeps 90 days): those last two warn;
    3. the primary key has duplicates or empty values.

  warns (the night goes on, the daily 'loaded' mail lists it):
    4. a foreign key matches less than its registry `foreign_key_min_match`
       (percent, from the real match rate; docs/erp/caveats.md 14). Only
       non-empty values count, and only keys whose target table is in the
       registry (not foreign_key_pending);
    5. dates outside CHECKS_DATE_MIN..CHECKS_DATE_MAX (docs/erp/caveats.md 8:
       the real export has a few typo years, so they never fail a night).
       They are returned apart (date_warnings): the same every night, so the
       mail lists them but its subject does not count them (#89 review).

Errors and warnings carry table and column names and counts only, never a value.
"""

from __future__ import annotations

import datetime
import os
import re
import tempfile

from lakecore.erasure import ERASED_ID

DATE_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_LISTED = 10   # problems listed in one error; the rest are counted

# The table whose rows erasing drops (schemas/erasure/columns.yml, #148): a
# foreign key to it counts the -1 left behind as found.
ERASURE_TARGET = "GROWERS"


class ChecksError(Exception):
    """A night that fails a hard check. Names and counts only, never values."""


# --- small parts ---------------------------------------------------------------

def check_date(date: str) -> str:
    if not isinstance(date, str) or not DATE_FORMAT.match(date):
        raise ChecksError("date must look like YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        raise ChecksError("date must be a real day") from None
    return date


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def stage_key(table: str, date: str) -> str:
    """The same key transform writes: <table lower>/dt=<date>/data.parquet."""
    return f"{table.lower()}/dt={check_date(date)}/data.parquet"


def shrink_percent(before: int, now: int) -> float:
    return 0.0 if before <= 0 or now >= before else (before - now) * 100.0 / before


def sources_to_names(schema: dict) -> dict[str, str]:
    return {c["source"]: c["name"] for c in schema.get("columns") or []}


def foreign_keys(registry: dict) -> list[dict]:
    """Every active foreign key: from a registry column to a registry table.
    [{table, column, target, target_column, min_match, zero_means_none}], names
    as in stage. zero_means_none: the ERP writes 0 for "no link" in this
    column, so a 0 is not counted. Set per column, never by default: some
    tables have a real row with ID 0 (OBJ08, OBJ12, OBJ209)."""
    keys = []
    for table, schema in sorted(registry.items()):
        for column in schema.get("columns") or []:
            target = column.get("foreign_key")
            if not target or column.get("foreign_key_pending") is True:
                continue
            target_table, _, target_source = str(target).partition(".")
            if target_table not in registry:
                continue
            target_column = sources_to_names(registry[target_table]).get(target_source)
            if target_column is None:
                continue
            keys.append({"table": table, "column": column["name"], "target": target_table,
                         "target_column": target_column,
                         "min_match": float(column.get("foreign_key_min_match", 100)),
                         "zero_means_none": column.get("zero_means_none") is True})
    return keys


def date_columns(schema: dict) -> list[str]:
    return [c["name"] for c in schema.get("columns") or [] if c.get("type") == "date"]


def listed(problems: list[str]) -> str:
    shown = problems[:MAX_LISTED]
    more = len(problems) - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more else "")


# --- the checks, on DuckDB views named after the tables --------------------------

def key_problems(conn, view: str, key: list[str]) -> tuple[int, int]:
    """(duplicate keys, rows with an empty key part)."""
    cols = ", ".join(quote(k) for k in key)
    empty = " OR ".join(f"{quote(k)} IS NULL" for k in key)
    # Duplicates only among complete keys, so an empty key is not counted twice.
    dupes, nulls = conn.execute(
        f"SELECT count_if(NOT ({empty})) - count(DISTINCT CASE WHEN NOT ({empty}) THEN ({cols}) END), "
        f"count_if({empty}) FROM {view}").fetchone()
    return int(dupes or 0), int(nulls or 0)


def match_rate(conn, view: str, column: str, target_view: str, target_column: str,
               zero_means_none: bool = False, erased_is_match: bool = False) -> tuple[int, int]:
    """(non-empty values, values found in the target). Empty values don't count,
    and neither does 0 when the column's 0 means "no link". With
    erased_is_match, -1 counts as found: transform writes it for a person on
    the erasure list, whose row is no longer in the target (#148)."""
    no_zero = f" AND s.{quote(column)} <> 0" if zero_means_none else ""
    found_sql = (f"count(CASE WHEN t.k IS NOT NULL OR s.{quote(column)} = {ERASED_ID} THEN 1 END)"
                 if erased_is_match else "count(t.k)")
    total, found = conn.execute(
        f"SELECT count(*), {found_sql} FROM {view} s "
        f"LEFT JOIN (SELECT DISTINCT {quote(target_column)} AS k FROM {target_view}) t "
        f"ON s.{quote(column)} = t.k WHERE s.{quote(column)} IS NOT NULL{no_zero}").fetchone()
    return int(total or 0), int(found or 0)


def bad_dates(conn, view: str, columns: list[str], low: str, high: str) -> dict[str, int]:
    """Values before `low` or after `high`, per column; only columns that have some."""
    bad = {}
    for col in columns:
        count = conn.execute(
            f"SELECT count(*) FROM {view} WHERE {quote(col)} < CAST(? AS DATE) "
            f"OR {quote(col)} > CAST(? AS DATE)", [low, high]).fetchone()[0]
        if count:
            bad[col] = int(count)
    return bad


def row_count(conn, path: str) -> int:
    return int(conn.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0])


# --- one night -------------------------------------------------------------------

def check_night(store, date: str, tables: dict, registry: dict, settings: dict) -> dict:
    """Run every check. `tables` is transform's output ({table: {"rows", "file"}}).
    `store` fetches files and Glue parameters (S3 and Glue in the Lambda, a fake
    in the tests). Returns {"date", "checked", "warnings"} or raises ChecksError."""
    import duckdb

    check_date(date)
    # warnings: what changes from night to night (counted in the mail subject);
    # date_warnings: the same typo years every night (in the body only, #89 review).
    failures, warnings, date_warnings = [], [], []
    present = [t for t in sorted(registry) if t in tables]
    for table in sorted(registry):
        if table not in tables:
            failures.append(f"{table}: not in tonight's export")

    with tempfile.TemporaryDirectory(dir=settings.get("tmp_dir", "/tmp")) as work:
        conn = duckdb.connect(config={"home_directory": work, "temp_directory": work,
                                      "autoinstall_known_extensions": False,
                                      "autoload_known_extensions": False})
        try:
            views = {}
            for table in present:
                path = os.path.join(work, f"{table.lower()}.parquet")
                if not store.download(tables[table].get("file") or stage_key(table, date), path):
                    failures.append(f"{table}: tonight's stage file is missing")
                    continue
                views[table] = f"v_{len(views)}"
                conn.execute(f"CREATE VIEW {views[table]} AS SELECT * FROM read_parquet('{path}')")

            for table in present:
                if table not in views:
                    continue
                schema, view = registry[table], views[table]
                rows = row_count(conn, os.path.join(work, f"{table.lower()}.parquet"))

                # 2. shrink against the last night in curated. The merge marks the
                # table with the night and its row count (merged_rows); a rerun of
                # that night is compared with that count too, since the merge undoes
                # the night before writing it again (#89 review). Tables marked
                # before merged_rows existed fall back to that night's stage file.
                last = store.last_merge(schema["curated_table"])
                before = None
                if last is None:
                    pass   # first night: nothing to compare with
                elif last["night"] > date:
                    warnings.append(f"{table}: older than curated's night {last['night']}, shrink not "
                                    "checked (the merge skips it)")
                elif last.get("rows") is not None:
                    before = last["rows"]
                elif last["night"] == date:
                    warnings.append(f"{table}: a rerun of {date} and no merged_rows yet, shrink not checked")
                else:
                    before_path = os.path.join(work, f"{table.lower()}.before.parquet")
                    if store.download(stage_key(table, last["night"]), before_path):
                        before = row_count(conn, before_path)
                        os.remove(before_path)
                    else:
                        warnings.append(f"{table}: the stage file of the last merged night {last['night']} "
                                        "is gone, shrink not checked")
                if before is not None:
                    lost = shrink_percent(before, rows)
                    if before >= settings["min_rows_for_shrink"] and lost > settings["max_shrink_percent"]:
                        failures.append(f"{table}: {rows} rows, {before} on {last['night']} "
                                        f"(-{lost:.1f}%, more than {settings['max_shrink_percent']:g}%)")

                # 3. primary key
                key = schema.get("primary_key") or []
                if key:
                    dupes, nulls = key_problems(conn, view, key)
                    if dupes or nulls:
                        failures.append(f"{table}: {dupes} duplicate and {nulls} empty keys")

                # 5. dates
                for col, count in bad_dates(conn, view, date_columns(schema),
                                            settings["date_min"], settings["date_max"]).items():
                    date_warnings.append(f"{table}.{col}: {count} dates outside "
                                    f"{settings['date_min']}..{settings['date_max']}")

            # 4. foreign keys between tonight's registry tables
            for fk in foreign_keys(registry):
                if fk["table"] not in views or fk["target"] not in views:
                    continue
                total, found = match_rate(conn, views[fk["table"]], fk["column"],
                                          views[fk["target"]], fk["target_column"],
                                          fk["zero_means_none"], fk["target"] == ERASURE_TARGET)
                if total and found * 100.0 / total < fk["min_match"]:
                    warnings.append(f"{fk['table']}.{fk['column']} -> {fk['target']}: "
                                    f"{found * 100.0 / total:.1f}% match ({total - found} of {total} "
                                    f"not found, expected at least {fk['min_match']:g}%)")
        finally:
            conn.close()

    if failures:
        raise ChecksError(listed(failures))
    return {"date": date, "checked": len(views), "warnings": warnings, "date_warnings": date_warnings}


# --- the Lambda ------------------------------------------------------------------

class AwsStore:
    """Stage files from S3, the merge's marks (merged_night, merged_rows) from Glue."""

    def __init__(self, s3_client, glue_client, stage_bucket: str):
        self.s3, self.glue, self.bucket = s3_client, glue_client, stage_bucket

    def download(self, key: str, path: str) -> bool:
        try:
            self.s3.download_file(Bucket=self.bucket, Key=key, Filename=path)
            return True
        except Exception as error:
            code = str((getattr(error, "response", None) or {}).get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise ChecksError(f"stage file {key} could not be read ({code or type(error).__name__})") from None

    def last_merge(self, curated_table: str) -> dict | None:
        """{"night", "rows"} from the merge's Glue parameters, or None before the
        first merge. rows is None on a table marked before merged_rows existed."""
        try:
            table = self.glue.get_table(DatabaseName=os.environ.get("DB_PREFIX", "") + "curated", Name=curated_table)["Table"]
        except self.glue.exceptions.EntityNotFoundException:
            return None
        params = table.get("Parameters") or {}
        if not params.get("merged_night"):
            return None
        rows = params.get("merged_rows")
        return {"night": params["merged_night"], "rows": int(rows) if rows not in (None, "") else None}


def settings_from(env) -> dict:
    return {
        "max_shrink_percent": float(env["CHECKS_MAX_SHRINK_PERCENT"]),
        "min_rows_for_shrink": int(env["CHECKS_MIN_ROWS_FOR_SHRINK"]),
        "date_min": env["CHECKS_DATE_MIN"],
        "date_max": env["CHECKS_DATE_MAX"],
    }


def summary(result: dict) -> str:
    return (f"{result['date']}: checked {result['checked']} tables, {len(result['warnings'])} warnings, "
            f"{len(result['date_warnings'])} date warnings")


def lambda_handler(event, context):
    """Event: {"date": "YYYY-MM-DD", "tables": transform's tables}. Returns
    {"date", "checked", "warnings"}, or raises ChecksError so the night stops."""
    import boto3

    from lakecore.registry import load_registry

    store = AwsStore(boto3.client("s3"), boto3.client("glue"), os.environ["STAGE_BUCKET"])
    result = check_night(store, event["date"], event.get("tables") or {}, load_registry(),
                         settings_from(os.environ))
    print(summary(result))
    for warning in result["warnings"] + result["date_warnings"]:
        print("warning:", warning)
    return result
