"""Merge (issue #74): one night of one table, from stage into curated.

The state machine runs this once per table of the night, from a Map state ten
at a time, after transform. It reads tonight's stage file
<table>/dt=<date>/data.parquet and writes Iceberg tables in curated with SQL
that Athena runs in the pipeline workgroup.

A table with a registry file (schemas/<TABLE>.yml) keeps its history. Every
version of a row is its own row with four more columns: valid_from (the night
it appeared), valid_to (the night it was replaced; null while it is current),
is_current and is_deleted. For one night D:

  1. A table that already has a night newer than D is skipped. Every export is
     a full dump, so an older night has nothing to add (#74 review). The last
     merged night is a Glue parameter on the table (merged_night), written
     after every merge, also of a night with no changes, which leaves no rows
     to find it by. It is checked before anything is created or added.
     A table that already exists but has no merged_night (a write through
     Athena replaced its parameters, #155, or a merge died between its commit
     and the marks) is merged as a first night: no skip of an older night, no
     shrink check. It is not an error, since the rerun that repairs it has to
     pass, but it is listed (unmarked) for a warning in the loaded mail (#148).
  2. Whatever an earlier run of D wrote is undone first: its rows deleted, the
     rows it closed reopened. A rerun gives the same table, and a run that died
     halfway is repaired by its rerun.
  3. A key that disappeared tonight (deleted in the ERP) gets a current row
     marked is_deleted, and its old row is closed.
  4. A key whose values changed, or that is back after a deletion, has its
     current row closed.
  5. Every key without a current row now (new, changed, back) gets one.
  Rows are compared column by column (IS DISTINCT FROM), so a column added
  later, empty for the old rows, does not make every row look changed.

Personal data (docs/architecture.md 5.2): a pii column goes to the table
curated_pii.<name> under pii/, with the same key and the same history, never to
the main table. A pii_unless column is in both: in the main table only on the
rows its condition allows (a customer's name, not a supplier's), NULL on
the others. In a table with any pii column, a column the registry does not know
yet goes to the pii table: it could be personal too.

A table with no registry file has no key, so it has no history here: it goes to
curated_pii.<table> (nobody knows yet what is in it), all text, replaced every
night; its history is in raw. A newer night already in it is skipped the same
way.

Every merge of a table that has a registry file checks for that old
curated_pii.<table> (#112) and drops it, after the new targets are merged and
marked. It only finds one on the first night after the table got its registry
file; every night after that the check finds nothing and does nothing. Only
when its source_table mark is this table, never in curated, never a name that
is one of tonight's targets, and IF EXISTS, so a rerun does nothing. Athena
treats Iceberg tables as managed, so DROP TABLE removes the data under pii/
too; the bucket keeps the replaced objects as old versions for 7 days.

After the writes each table gets VACUUM (snapshots older than 7 days, set on
the table when it is created), and on Sundays OPTIMIZE.

Names: anything outside [a-z0-9_] becomes _ in the curated table and column
names (the export has IBExpert's IBE$SCRIPTS, with $ in the names). Two names
that become the same fail the table; so does a second source table that would
land on a curated table another source table already fills (the Glue parameter
source_table).

Logs and errors carry table and column names and counts only. Athena's own
error messages can quote a value, so only its error category and type are
passed on.
"""

from __future__ import annotations

import datetime
import os
import re
import tempfile
import time
from dataclasses import dataclass, field

DATE_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
SNAPSHOT_AGE_SECONDS = 7 * 24 * 3600   # Athena's default is 5 days (#81 review)
HISTORY = [("valid_from", "date"), ("valid_to", "date"), ("is_current", "boolean"), ("is_deleted", "boolean")]
NIGHT = [("night", "date")]
# The fields of GetTable's answer that UpdateTable takes back (TableInput).
TABLE_INPUT_FIELDS = ("Name", "Description", "Owner", "LastAccessTime", "LastAnalyzedTime", "Retention",
                      "StorageDescriptor", "PartitionKeys", "TableType", "Parameters", "TargetTable")
TYPES = re.compile(r"^(bigint|int|smallint|boolean|date|timestamp|double|string|decimal\(\d+,\d+\))$")


class MergeError(Exception):
    """A night that cannot be merged. Names and counts only, never values."""


# --- the plan: what goes where -------------------------------------------------

def db(name: str) -> str:
    """The Glue database a logical zone name lives in. DB_PREFIX lets winelake
    share an account with another lake (winelake_curated next to curated)."""
    return os.environ.get("DB_PREFIX", "") + name


@dataclass
class Target:
    database: str                     # curated or curated_pii
    name: str                         # table name
    prefix: str                       # folder in the curated bucket
    key: list[str]                    # [] = no key: replaced every night
    columns: list[tuple[str, str]]    # (name, type) without the history columns
    source: dict[str, str] = field(default_factory=dict)   # column -> SQL over the stage table

    @property
    def ref(self) -> str:
        return f'"{self.database}"."{self.name}"'

    @property
    def extra(self) -> list[tuple[str, str]]:
        return HISTORY if self.key else NIGHT

    @property
    def all_columns(self) -> list[tuple[str, str]]:
        return self.columns + self.extra


def check_date(date: str) -> str:
    if not isinstance(date, str) or not DATE_FORMAT.match(date):
        raise MergeError("date must be YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        raise MergeError("date must be a real day") from None
    return date


def column_name(name: str, table: str) -> str:
    """Glue keeps names lower case. Anything outside [a-z0-9_] becomes _
    (IBE$SCRIPTS -> ibe_scripts), so the name is safe in SQL."""
    clean = re.sub(r"[^a-z0-9_]", "_", name.lower())
    if not NAME.match(clean):
        raise MergeError(f"{table}: name {name!r} is not a plain name")
    return clean


def stage_type(duckdb_type: str, table: str, column: str) -> str:
    """The Parquet type transform wrote, as an Athena DDL type."""
    t = duckdb_type.strip().upper()
    simple = {"BIGINT": "bigint", "INTEGER": "int", "SMALLINT": "smallint", "BOOLEAN": "boolean",
              "DATE": "date", "TIMESTAMP": "timestamp", "DOUBLE": "double", "VARCHAR": "string"}
    if t in simple:
        return simple[t]
    m = re.match(r"^DECIMAL\((\d+),\s*(\d+)\)$", t)
    if m:
        return f"decimal({m.group(1)},{m.group(2)})"
    raise MergeError(f"{table}: column {column} has a type the merge does not handle ({duckdb_type})")


def sql_type(ddl_type: str) -> str:
    """DDL type -> the same type in Athena SQL (string is varchar there)."""
    return "varchar" if ddl_type == "string" else ddl_type


def literal(value) -> str:
    if isinstance(value, bool) or value is None:
        raise MergeError("pii_unless values must be numbers or text")
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def plan(table: str, schema: dict | None, stage_cols: list[tuple[str, str]]) -> list[Target]:
    """Which curated tables this stage table feeds, with which columns."""
    cols = [(column_name(n, table), stage_type(t, table, n)) for n, t in stage_cols]
    names = [n for n, _ in cols]
    if len(set(names)) != len(names):
        twice = sorted({n for n in names if names.count(n) > 1})
        raise MergeError(f"{table}: two columns end up with the same name ({', '.join(twice)})")
    types = dict(cols)

    if schema is None:
        name = column_name(table, table)
        return [Target(db("curated_pii"), name, f"pii/{name}/", [], cols,
                       {n: f'"{n}"' for n in names})]

    curated_name = column_name(schema["curated_table"], table)
    registry = schema.get("columns") or []
    readable = {c["source"]: c["name"] for c in registry}
    key = [column_name(k, table) for k in schema["primary_key"]]
    for k in key:
        if k not in types:
            raise MergeError(f"{table}: key column {k} is not in stage")

    known = {column_name(c["name"], table) for c in registry}
    known |= {column_name(u["source"], table) for u in schema.get("unknown") or []}
    pii = {column_name(c["name"], table): c for c in registry if c.get("pii")}
    new = [n for n in names if n not in known]
    pii_table_gets_new = bool(pii)

    main_cols, main_src = [], {}
    pii_cols, pii_src = [], {}
    for name, kind in cols:
        if name in key:
            main_cols.append((name, kind)); main_src[name] = f'"{name}"'
            pii_cols.append((name, kind)); pii_src[name] = f'"{name}"'
        elif name in pii:
            pii_cols.append((name, kind)); pii_src[name] = f'"{name}"'
            rule = pii[name].get("pii_unless")
            if rule:
                cond = column_name(readable.get(rule["column"], rule["column"]), table)
                if cond not in types:
                    raise MergeError(f"{table}: pii_unless column {cond} is not in stage")
                values = ", ".join(literal(v) for v in rule["in"])
                main_cols.append((name, kind))
                main_src[name] = f'CASE WHEN "{cond}" IN ({values}) THEN "{name}" END'
        elif name in new and pii_table_gets_new:
            pii_cols.append((name, kind)); pii_src[name] = f'"{name}"'
        else:
            main_cols.append((name, kind)); main_src[name] = f'"{name}"'

    targets = [Target(db("curated"), curated_name, f"{curated_name}/", key, main_cols, main_src)]
    if len(pii_cols) > len(key):
        targets.append(Target(db("curated_pii"), curated_name, f"pii/{curated_name}/", key, pii_cols, pii_src))
    return targets


# --- the SQL (Athena; the DML also runs in DuckDB for the tests) --------------

def d(date: str) -> str:
    return f"DATE '{check_date(date)}'"


def source_sql(target: Target, stage_ref: str, existing: list[tuple[str, str]]) -> str:
    """Tonight's rows as the target's columns. A column the target has but stage
    no longer has is NULL; one stage has but the target not yet has been added
    by ALTER TABLE before this runs."""
    exprs = []
    for name, kind in existing:
        if name in target.source:
            exprs.append(f"CAST({target.source[name]} AS {sql_type(kind)}) AS \"{name}\"")
        else:
            exprs.append(f"CAST(NULL AS {sql_type(kind)}) AS \"{name}\"")
    return f"SELECT {', '.join(exprs)} FROM {stage_ref}"


def on_key(target: Target, left: str, right: str) -> str:
    return " AND ".join(f'{left}."{k}" = {right}."{k}"' for k in target.key)


def differs(target: Target, existing: list[tuple[str, str]], left: str, right: str) -> str:
    cols = [n for n, _ in existing if n not in target.key]
    if not cols:
        return "false"
    return "(" + " OR ".join(f'{left}."{n}" IS DISTINCT FROM {right}."{n}"' for n in cols) + ")"


def key_problems_sql(target: Target, stage_ref: str) -> str:
    keys = ", ".join(f'"{k}"' for k in target.key)
    nulls = " OR ".join(f'"{k}" IS NULL' for k in target.key)
    distinct = f"ROW({keys})" if len(target.key) > 1 else keys
    return f"SELECT count(*) - count(DISTINCT {distinct}), count_if({nulls}) FROM {stage_ref}"


def counts_sql(target: Target, stage_ref: str, existing: list[tuple[str, str]]) -> str:
    """New, changed (or back) and deleted keys tonight, against the current rows."""
    src = source_sql(target, stage_ref, existing)
    k0 = target.key[0]
    return (
        f"WITH s AS ({src}), t AS (SELECT * FROM {target.ref} WHERE is_current) "
        f"SELECT "
        f"(SELECT count(*) FROM s LEFT JOIN t ON {on_key(target, 't', 's')} WHERE t.\"{k0}\" IS NULL), "
        f"(SELECT count(*) FROM s JOIN t ON {on_key(target, 't', 's')} "
        f"WHERE t.is_deleted OR {differs(target, existing, 't', 's')}), "
        f"(SELECT count(*) FROM t LEFT JOIN s ON {on_key(target, 't', 's')} "
        f"WHERE s.\"{k0}\" IS NULL AND NOT t.is_deleted)"
    )


def history_sql(target: Target, stage_ref: str, existing: list[tuple[str, str]], date: str) -> list[str]:
    """Steps 2 to 5 of the module docstring, in order. Each statement commits on
    its own; a run that stops between two of them is repaired by its rerun."""
    D = d(date)
    src = source_sql(target, stage_ref, existing)
    cols = [n for n, _ in existing]
    col_list = ", ".join(f'"{n}"' for n in cols)
    hist = '"valid_from", "valid_to", "is_current", "is_deleted"'
    k0 = target.key[0]
    current_gone = (
        f"SELECT t.* FROM {target.ref} t LEFT JOIN ({src}) s ON {on_key(target, 't', 's')} "
        f"WHERE t.is_current AND NOT t.is_deleted AND t.valid_from < {D} AND s.\"{k0}\" IS NULL"
    )
    return [
        # 2. undo an earlier run of D
        f"DELETE FROM {target.ref} WHERE valid_from = {D}",
        f"UPDATE {target.ref} SET valid_to = NULL, is_current = true WHERE valid_to = {D}",
        # 3a. a key gone tonight: a current row marked deleted ...
        f"INSERT INTO {target.ref} ({col_list}, {hist}) "
        f"SELECT {', '.join('g.' + chr(34) + n + chr(34) for n in cols)}, {D}, NULL, true, true "
        f"FROM ({current_gone}) g",
        # 3b. ... and its old row closed
        f"MERGE INTO {target.ref} t USING ({current_gone}) g "
        f"ON {on_key(target, 't', 'g')} AND t.is_current AND NOT t.is_deleted AND t.valid_from < {D} "
        f"WHEN MATCHED THEN UPDATE SET valid_to = {D}, is_current = false",
        # 4. a changed key, or one back after a deletion: close its current row
        f"MERGE INTO {target.ref} t USING ({src}) s "
        f"ON {on_key(target, 't', 's')} AND t.is_current "
        f"WHEN MATCHED AND (t.is_deleted OR {differs(target, existing, 't', 's')}) "
        f"THEN UPDATE SET valid_to = {D}, is_current = false",
        # 5. every key without a current row gets one
        f"INSERT INTO {target.ref} ({col_list}, {hist}) "
        f"SELECT {', '.join('s.' + chr(34) + n + chr(34) for n in cols)}, {D}, NULL, true, false "
        f"FROM ({src}) s LEFT JOIN (SELECT * FROM {target.ref} WHERE is_current) t "
        f"ON {on_key(target, 't', 's')} WHERE t.\"{k0}\" IS NULL",
    ]


def replace_sql(target: Target, stage_ref: str, existing: list[tuple[str, str]], date: str) -> list[str]:
    src = source_sql(target, stage_ref, existing)
    cols = ", ".join(f'"{n}"' for n, _ in existing)
    return [
        f"DELETE FROM {target.ref}",
        f"INSERT INTO {target.ref} ({cols}, \"night\") SELECT s.*, {d(date)} FROM ({src}) s",
    ]


def ensure_table(engine, target: Target, added: dict, table: str) -> list[tuple[str, str]]:
    """Create the curated table the first time; add the columns stage brought
    since (a new column never fails the night, rule 09.10). A column whose type
    changed is an error: that needs a migration, not a guess. Returns the
    table's data columns in table order, without the history columns."""
    existing = engine.columns(target.database, target.name)
    if existing is None:
        engine.create(target)
        return list(target.columns)
    have = dict(existing)
    for name, kind in target.columns:
        if name in have and have[name] != kind:
            raise MergeError(f"{table}: column {name} is {have[name]} in "
                             f"{target.database}.{target.name} but {kind} in stage")
    missing = [(n, t) for n, t in target.columns if n not in have]
    if missing:
        engine.add_columns(target, missing)
        added[f"{target.database}.{target.name}"] = [n for n, _ in missing]
    extra = {n for n, _ in target.extra}
    return [(n, t) for n, t in existing if n not in extra] + missing


def stage_ref_name(table: str, date: str) -> str:
    return f"merge_tmp_{column_name(table, table)}_{check_date(date).replace('-', '')}"


# --- one table, one night -----------------------------------------------------

def old_table(table: str, schema: dict | None, targets: list[Target]) -> Target | None:
    """The all-text curated_pii.<table> this table filled while it had no
    registry file (#112), to drop now that it has one. None for a table without
    a registry file, and when that name is one of tonight's targets: never
    drop what the night writes."""
    if schema is None:
        return None
    name = column_name(table, table)
    old = Target(db("curated_pii"), name, f"pii/{name}/", [], [])
    if any(t.ref == old.ref for t in targets):
        return None
    return old


def merge_table(engine, table: str, date: str, schema: dict | None,
                stage_cols: list[tuple[str, str]], stage_location: str,
                stage_rows: int | None = None) -> dict:
    """Merge one night of one table. `engine` runs the SQL: Athena in the
    Lambda, DuckDB in the tests. Returns names and counts only."""
    check_date(date)
    targets = plan(table, schema, stage_cols)
    result = {"table": table, "date": date, "skipped": False, "targets": {}, "added_columns": {},
              "dropped": [], "unmarked": []}

    # Before anything is created or added: whose table it is, and its last night.
    nights = []
    for target in targets:
        found = engine.table_parameters(target)   # None: the table does not exist
        params = found or {}
        owner = params.get("source_table")
        if owner and owner != table:
            raise MergeError(f"{table}: {target.database}.{target.name} is already filled from {owner}")
        if params.get("merged_night"):
            nights.append(params["merged_night"])
        elif found is not None:
            # It exists, but its mark is gone: merged as a first night (#148).
            result["unmarked"].append(f"{target.database}.{target.name}")
    last = max(nights, default=None)
    if last is not None and last > date:
        result["skipped"] = True
        result["newer_night"] = last
        return result

    stage_name = stage_ref_name(table, date)
    stage_ref = engine.create_stage_table(stage_name, stage_cols, stage_location, table)
    try:
        existing = {}
        for target in targets:
            existing[target.ref] = ensure_table(engine, target, result["added_columns"], table)

        for target in targets:
            cols = existing[target.ref]
            if target.key:
                dupes, nulls = (int(v or 0) for v in engine.row(key_problems_sql(target, stage_ref)))
                if dupes or nulls:
                    raise MergeError(f"{table}: {dupes} duplicate and {nulls} empty keys in stage")
                for statement in history_sql(target, stage_ref, cols, date)[:2]:
                    engine.execute(statement)
                new, changed, deleted = engine.row(counts_sql(target, stage_ref, cols))
                for statement in history_sql(target, stage_ref, cols, date)[2:]:
                    engine.execute(statement)
                result["targets"][f"{target.database}.{target.name}"] = {
                    "new": int(new), "changed": int(changed), "deleted": int(deleted)}
            else:
                for statement in replace_sql(target, stage_ref, cols, date):
                    engine.execute(statement)
                rows = engine.scalar(f"SELECT count(*) FROM {target.ref}")
                result["targets"][f"{target.database}.{target.name}"] = {"rows": int(rows)}

        sunday = datetime.date.fromisoformat(date).weekday() == 6
        for target in targets:
            engine.maintain(target, optimize=sunday)
        # Last, once the night is in: a night that dies halfway is not marked,
        # and its rerun undoes and redoes it.
        for target in targets:
            marks = {"merged_night": date, "source_table": table}
            if stage_rows is not None:
                # The rows merged that night: the checks (#75, #89 review) compare a
                # rerun of the same night with this, since the merge undoes the night first.
                marks["merged_rows"] = str(stage_rows)
            engine.set_table_parameters(target, marks)
        # Then the old all-text copy (#112), only if it is ours: the merge marks
        # every table it fills with source_table, and checks the same mark
        # before writing. A table without the mark is not ours to drop.
        old = old_table(table, schema, targets)
        if old is not None:
            if old.database != db("curated_pii"):
                raise MergeError(f"{table}: refusing to drop {old.database}.{old.name}")
            params = engine.table_parameters(old)
            if params is not None and params.get("source_table") == table:
                engine.drop_table(old)
                result["dropped"].append(f"{old.database}.{old.name}")
        return result
    finally:
        engine.drop_stage_table(stage_name)


# --- Athena -------------------------------------------------------------------

class Athena:
    """Runs one statement at a time in the pipeline workgroup and waits for it.
    The workgroup sets where results go and the per-query limit."""

    def __init__(self, athena_client, glue_client, workgroup: str, curated_bucket: str, table: str):
        self.athena, self.glue = athena_client, glue_client
        self.workgroup, self.bucket, self.table = workgroup, curated_bucket, table

    def _run(self, sql: str) -> str:
        try:
            qid = self.athena.start_query_execution(QueryString=sql, WorkGroup=self.workgroup)["QueryExecutionId"]
        except Exception as error:
            code = (getattr(error, "response", None) or {}).get("Error", {}).get("Code") or type(error).__name__
            raise MergeError(f"{self.table}: Athena rejected {sql.split(None, 1)[0].upper()} ({code})") from None
        delay = 0.5
        while True:
            status = self.athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
            state = status["State"]
            if state == "SUCCEEDED":
                return qid
            if state in ("FAILED", "CANCELLED"):
                error = status.get("AthenaError") or {}
                kind = sql.split(None, 1)[0].upper()
                raise MergeError(f"{self.table}: Athena {kind} {state.lower()} "
                                 f"(category {error.get('ErrorCategory', '?')}, type {error.get('ErrorType', '?')})")
            time.sleep(delay)
            delay = min(delay * 2, 4)

    def execute(self, sql: str) -> None:
        self._run(sql)

    def row(self, sql: str) -> list:
        qid = self._run(sql)
        rows = self.athena.get_query_results(QueryExecutionId=qid)["ResultSet"]["Rows"]
        data = rows[1]["Data"] if len(rows) > 1 else rows[0]["Data"]
        return [None if "VarCharValue" not in c else c["VarCharValue"] for c in data]

    def scalar(self, sql: str):
        return self.row(sql)[0]

    def columns(self, database: str, name: str) -> list[tuple[str, str]] | None:
        try:
            t = self.glue.get_table(DatabaseName=database, Name=name)["Table"]
        except self.glue.exceptions.EntityNotFoundException:
            return None
        return [(c["Name"], c["Type"]) for c in t["StorageDescriptor"]["Columns"]]

    def table_parameters(self, target: Target) -> dict | None:
        try:
            t = self.glue.get_table(DatabaseName=target.database, Name=target.name)["Table"]
        except self.glue.exceptions.EntityNotFoundException:
            return None
        return dict(t.get("Parameters") or {})

    def set_table_parameters(self, target: Target, values: dict) -> None:
        """Adds our parameters and keeps every other field as Glue has it (the
        Iceberg metadata_location too). VersionId makes Glue refuse the write if
        the table changed after we read it, instead of overwriting the change."""
        t = self.glue.get_table(DatabaseName=target.database, Name=target.name)["Table"]
        table_input = {k: t[k] for k in TABLE_INPUT_FIELDS if k in t}
        table_input["Parameters"] = dict(t.get("Parameters") or {}, **values)
        # SkipArchive: no old copy of the table in Glue for each mark (an account
        # keeps at most a million table versions; #85 review).
        args = {"DatabaseName": target.database, "TableInput": table_input, "SkipArchive": True}
        if t.get("VersionId"):
            args["VersionId"] = t["VersionId"]
        try:
            self.glue.update_table(**args)
        except Exception as error:
            raise MergeError(f"{self.table}: could not mark {target.database}.{target.name} "
                             f"as merged ({type(error).__name__})") from None

    def create(self, target: Target) -> None:
        defs = ", ".join(f"`{n}` {t}" for n, t in target.all_columns)
        self.execute(
            f"CREATE TABLE IF NOT EXISTS `{target.database}`.`{target.name}` ({defs}) "
            f"LOCATION 's3://{self.bucket}/{target.prefix}' "
            f"TBLPROPERTIES ('table_type'='ICEBERG', 'format'='parquet', "
            f"'write_compression'='zstd', 'vacuum_max_snapshot_age_seconds'='{SNAPSHOT_AGE_SECONDS}')")

    def add_columns(self, target: Target, missing: list[tuple[str, str]]) -> None:
        defs = ", ".join(f"`{n}` {t}" for n, t in missing)
        self.execute(f"ALTER TABLE `{target.database}`.`{target.name}` ADD COLUMNS ({defs})")

    def create_stage_table(self, name: str, cols, location: str, table: str) -> str:
        defs = ", ".join(f"`{column_name(n, table)}` {stage_type(t, table, n)}" for n, t in cols)
        self.execute(f"DROP TABLE IF EXISTS `{db('stage')}`.`{name}`")
        # By position, not by name: the Parquet names keep their case (Q05Var).
        self.execute(f"CREATE EXTERNAL TABLE `{db('stage')}`.`{name}` ({defs}) STORED AS PARQUET "
                     f"LOCATION '{location}' TBLPROPERTIES ('parquet.column.index.access'='true')")
        return f'"{db("stage")}"."{name}"'

    def drop_table(self, target: Target) -> None:
        # Only ever an old curated_pii table (merge_table checks it). Iceberg
        # tables are managed in Athena: DROP TABLE removes their data too.
        self.execute(f"DROP TABLE IF EXISTS `{target.database}`.`{target.name}`")

    def drop_stage_table(self, name: str) -> None:
        try:
            self.execute(f"DROP TABLE IF EXISTS `{db('stage')}`.`{name}`")
        except MergeError:
            pass   # the next run's DROP IF EXISTS cleans it up

    def maintain(self, target: Target, optimize: bool) -> None:
        # Plain names, not target.ref: Athena rejects VACUUM and OPTIMIZE with
        # quoted names (MALFORMED_QUERY, found in the #85 dev run). Our names
        # are always [a-z0-9_], so they are safe unquoted.
        name = f"{target.database}.{target.name}"
        if optimize:
            self.execute(f"OPTIMIZE {name} REWRITE DATA USING BIN_PACK")
        self.execute(f"VACUUM {name}")


# --- the Lambda ---------------------------------------------------------------

def stage_key(table: str, date: str) -> str:
    return f"{table.lower()}/dt={check_date(date)}/data.parquet"


def read_stage_columns(path: str) -> list[tuple[str, str]]:
    import duckdb
    tmp = os.path.dirname(path)
    conn = duckdb.connect(config={"home_directory": tmp, "autoinstall_known_extensions": False,
                                  "autoload_known_extensions": False})
    try:
        return [(r[0], r[1]) for r in conn.execute("DESCRIBE SELECT * FROM read_parquet(?)", [path]).fetchall()]
    finally:
        conn.close()


def read_stage_rows(path: str) -> int:
    """Rows in tonight's stage file, from the Parquet footer."""
    import duckdb
    tmp = os.path.dirname(path)
    conn = duckdb.connect(config={"home_directory": tmp, "autoinstall_known_extensions": False,
                                  "autoload_known_extensions": False})
    try:
        return int(conn.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0])
    finally:
        conn.close()


def merge_night_table(s3_client, athena_client, glue_client, env: dict, table: str, date: str,
                      registry: dict, tmp_dir: str = "/tmp") -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_$]+", table or ""):
        raise MergeError("table must be a plain name")
    key = stage_key(table, date)
    with tempfile.TemporaryDirectory(dir=tmp_dir) as work:
        path = os.path.join(work, "data.parquet")
        try:
            s3_client.download_file(Bucket=env["STAGE_BUCKET"], Key=key, Filename=path)
        except Exception as error:
            raise MergeError(f"{table}: no stage file for {date} ({type(error).__name__})") from None
        stage_cols = read_stage_columns(path)
        stage_rows = read_stage_rows(path)
    location = f"s3://{env['STAGE_BUCKET']}/{table.lower()}/dt={date}/"
    engine = Athena(athena_client, glue_client, env["ATHENA_WORKGROUP"], env["CURATED_BUCKET"], table)
    return merge_table(engine, table, date, registry.get(table), stage_cols, location, stage_rows)


def summary(result: dict) -> str:
    """One log line: names and counts only."""
    if result["skipped"]:
        return f"{result['date']} {result['table']}: skipped, curated already has {result['newer_night']}"
    return (f"{result['date']} {result['table']}: {result['targets']}, added_columns={result['added_columns']}"
            f", dropped={result.get('dropped', [])}, unmarked={result.get('unmarked', [])}")


def lambda_handler(event, context):
    """Event: {"date": "YYYY-MM-DD", "table": "OBJ100"}. Returns the result, or
    raises MergeError so the night stops."""
    import boto3
    from botocore.config import Config

    from lakecore.registry import load_registry

    retries = Config(retries={"mode": "adaptive", "max_attempts": 10})
    result = merge_night_table(
        boto3.client("s3"), boto3.client("athena", config=retries), boto3.client("glue", config=retries),
        os.environ, event["table"], event["date"], load_registry())
    print(summary(result))
    return result
