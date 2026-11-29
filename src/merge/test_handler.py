"""Tests for the merge. The history SQL runs for real in DuckDB through a small
engine that stands in for Athena (same statements, same order). The Athena
side (DDL, waiting, errors) is tested with fake clients. No AWS."""

import datetime
from pathlib import Path

import duckdb
import pytest

from handler import (
    Athena,
    MergeError,
    check_date,
    column_name,
    merge_table,
    old_table,
    plan,
    read_stage_columns,
    read_stage_rows,
    stage_type,
    summary,
)
from lakecore.registry import load_registry

SCHEMA = {
    "source_table": "OBJ100",
    "curated_table": "contractors",
    "primary_key": ["contractor_id"],
    "columns": [
        {"source": "ID", "name": "contractor_id", "type": "bigint"},
        {"source": "Q02", "name": "contractor_name", "type": "string", "pii": True,
         "pii_unless": {"column": "Q31", "in": [0, 4]}},
        {"source": "Q04", "name": "city", "type": "string"},
        {"source": "Q09", "name": "phone", "type": "string", "pii": True},
        {"source": "Q31", "name": "contractor_type", "type": "int"},
    ],
    "unknown": [{"source": "Q01", "observed": "always 0"}],
}
COLS = [("contractor_id", "BIGINT"), ("contractor_name", "VARCHAR"), ("city", "VARCHAR"),
        ("phone", "VARCHAR"), ("contractor_type", "INTEGER"), ("Q01", "VARCHAR")]

FARMER = (11, "FARMER 01", "Village", "0888 011", 3, "0")
CUSTOMER = (502, "CHAIN BETA AD", "Demograd", "0700 000", 0, "0")
SUPPLIER = (23, "STARTERS AD", "Proben", None, 4, "0")
NIGHT_1 = [FARMER, CUSTOMER, SUPPLIER]
# 502's phone changed, 23 deleted in the ERP, 24 new
NIGHT_2 = [FARMER, (502, "CHAIN BETA AD", "Demograd", "0700 999", 0, "0"), (24, "SALT LTD", "Proben", None, 4, "0")]

DUCK = {"string": "VARCHAR", "int": "INTEGER"}


class DuckEngine:
    """Stands in for Athena: the same calls, DuckDB underneath."""

    def __init__(self):
        self.conn = duckdb.connect()
        for schema in ("curated", "curated_pii", "stage"):
            self.conn.execute(f"CREATE SCHEMA {schema}")
        self.nights = {}       # stage location -> rows
        self.params = {}       # table ref -> Glue parameters
        self.log = []

    def execute(self, sql):
        self.log.append(sql)
        self.conn.execute(sql)

    def row(self, sql):
        return list(self.conn.execute(sql).fetchone())

    def scalar(self, sql):
        return self.row(sql)[0]

    def columns(self, database, name):
        rows = self.conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position", [database, name]).fetchall()
        if not rows:
            return None
        back = {"VARCHAR": "string", "INTEGER": "int"}
        return [(n, back.get(t, t.lower().replace(" ", ""))) for n, t in rows]

    def table_parameters(self, target):
        if self.columns(target.database, target.name) is None:
            return None
        return dict(self.params.get(target.ref, {}))

    def set_table_parameters(self, target, values):
        self.params.setdefault(target.ref, {}).update(values)

    def create(self, target):
        defs = ", ".join(f'"{n}" {DUCK.get(t, t.upper())}' for n, t in target.all_columns)
        self.execute(f"CREATE TABLE {target.ref} ({defs})")

    def add_columns(self, target, missing):
        for n, t in missing:
            self.execute(f'ALTER TABLE {target.ref} ADD COLUMN "{n}" {DUCK.get(t, t.upper())}')

    def create_stage_table(self, name, cols, location, table):
        defs = ", ".join(f'"{column_name(n, table)}" {t}' for n, t in cols)
        self.conn.execute(f'CREATE OR REPLACE TABLE stage."{name}" ({defs})')
        rows = self.nights[location]
        if rows:
            marks = ", ".join("?" for _ in cols)
            self.conn.executemany(f'INSERT INTO stage."{name}" VALUES ({marks})', rows)
        return f'"stage"."{name}"'

    def drop_table(self, target):
        self.log.append(("drop_table", target.ref))
        self.conn.execute(f"DROP TABLE IF EXISTS {target.ref}")
        self.params.pop(target.ref, None)

    def drop_stage_table(self, name):
        self.log.append(("drop", name))
        self.conn.execute(f'DROP TABLE IF EXISTS stage."{name}"')

    def maintain(self, target, optimize):
        self.log.append(("maintain", target.ref, optimize))

    def rows(self, ref, columns="*", where="true"):
        return self.conn.execute(f"SELECT {columns} FROM {ref} WHERE {where} ORDER BY ALL").fetchall()


def run(engine, date, rows, cols=COLS, schema=SCHEMA, table="OBJ100"):
    location = f"s3://stage/{table.lower()}/dt={date}/"
    engine.nights[location] = rows
    return merge_table(engine, table, date, schema, cols, location, len(rows))


MAIN, PII = '"curated"."contractors"', '"curated_pii"."contractors"'
D1, D2, D3 = datetime.date(2026, 3, 2), datetime.date(2026, 3, 3), datetime.date(2026, 3, 4)


# --- where every column goes ---------------------------------------------------

def test_personal_columns_go_only_to_the_pii_table():
    main, pii = plan("OBJ100", SCHEMA, COLS)
    assert (main.database, main.name, main.prefix) == ("curated", "contractors", "contractors/")
    assert (pii.database, pii.name, pii.prefix) == ("curated_pii", "contractors", "pii/contractors/")
    assert [n for n, _ in main.columns] == ["contractor_id", "contractor_name", "city", "contractor_type", "q01"]
    assert [n for n, _ in pii.columns] == ["contractor_id", "contractor_name", "phone"]
    assert main.source["contractor_name"] == 'CASE WHEN "contractor_type" IN (0, 4) THEN "contractor_name" END'


def test_new_column_goes_to_the_pii_table_when_the_table_has_personal_data():
    main, pii = plan("OBJ100", SCHEMA, COLS + [("Q77", "VARCHAR")])
    assert "q77" in [n for n, _ in pii.columns]
    assert "q77" not in [n for n, _ in main.columns]


def test_new_column_goes_to_the_main_table_when_the_table_has_no_personal_data():
    schema = {**SCHEMA, "columns": [c for c in SCHEMA["columns"] if not c.get("pii")]}
    cols = [c for c in COLS if c[0] not in ("contractor_name", "phone")] + [("Q77", "VARCHAR")]
    targets = plan("OBJ100", schema, cols)
    assert len(targets) == 1
    assert "q77" in [n for n, _ in targets[0].columns]


def test_table_without_registry_file_goes_whole_to_curated_pii():
    (target,) = plan("OBJ411", None, [("ID", "VARCHAR"), ("Q05Var", "VARCHAR")])
    assert (target.database, target.name, target.prefix) == ("curated_pii", "obj411", "pii/obj411/")
    assert target.key == [] and [n for n, _ in target.all_columns] == ["id", "q05var", "night"]


def test_every_registry_file_keeps_its_personal_columns_out_of_the_main_table():
    duck = {"bigint": "BIGINT", "int": "INTEGER", "string": "VARCHAR", "date": "DATE",
            "timestamp": "TIMESTAMP", "boolean": "BOOLEAN"}
    registry = load_registry(Path(__file__).resolve().parents[2] / "schemas")
    for table, schema in registry.items():
        cols = [(c["name"], duck.get(c["type"], c["type"].upper())) for c in schema["columns"]]
        cols += [(u["source"], "VARCHAR") for u in schema.get("unknown") or []]
        targets = plan(table, schema, cols)
        main = targets[0]
        for c in schema["columns"]:
            if c.get("pii") and not c.get("pii_unless"):
                assert c["name"] not in main.source, f"{table}.{c['name']} in the main table"
            if c.get("pii_unless"):
                assert main.source[c["name"]].startswith("CASE WHEN"), table


# --- history -------------------------------------------------------------------

def test_first_night_inserts_every_row_as_current():
    engine = DuckEngine()
    result = run(engine, "2026-03-02", NIGHT_1)
    assert result["targets"] == {"curated.contractors": {"new": 3, "changed": 0, "deleted": 0},
                                 "curated_pii.contractors": {"new": 3, "changed": 0, "deleted": 0}}
    assert engine.rows(MAIN, "contractor_id, valid_from, valid_to, is_current, is_deleted") == [
        (11, D1, None, True, False), (23, D1, None, True, False), (502, D1, None, True, False)]


def test_a_farmers_name_is_only_in_the_pii_table_a_customers_in_both():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    assert engine.rows(MAIN, "contractor_id, contractor_name") == [
        (11, None), (23, "STARTERS AD"), (502, "CHAIN BETA AD")]
    assert engine.rows(PII, "contractor_id, contractor_name, phone") == [
        (11, "FARMER 01", "0888 011"), (23, "STARTERS AD", None), (502, "CHAIN BETA AD", "0700 000")]
    assert engine.rows(MAIN, "count(*)", "contractor_name = 'FARMER 01'") == [(0,)]


def test_changed_deleted_and_new_rows_keep_their_history():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    result = run(engine, "2026-03-03", NIGHT_2)

    # The phone is only in the pii table, so only there is 502 changed.
    assert result["targets"]["curated.contractors"] == {"new": 1, "changed": 0, "deleted": 1}
    assert result["targets"]["curated_pii.contractors"] == {"new": 1, "changed": 1, "deleted": 1}
    assert engine.rows(PII, "contractor_id, phone, valid_from, valid_to, is_current, is_deleted") == [
        (11, "0888 011", D1, None, True, False),
        (23, None, D1, D2, False, False),           # closed ...
        (23, None, D2, None, True, True),           # ... and marked deleted
        (24, None, D2, None, True, False),          # new
        (502, "0700 000", D1, D2, False, False),    # old phone closed
        (502, "0700 999", D2, None, True, False),   # new phone current
    ]
    # Current state = is_current AND NOT is_deleted
    assert engine.rows(MAIN, "contractor_id", "is_current AND NOT is_deleted") == [(11,), (24,), (502,)]


def test_a_rerun_of_the_same_night_gives_the_same_table():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_2)
    before = (engine.rows(MAIN), engine.rows(PII))
    again = run(engine, "2026-03-03", NIGHT_2)
    assert (engine.rows(MAIN), engine.rows(PII)) == before
    assert again["targets"]["curated_pii.contractors"] == {"new": 1, "changed": 1, "deleted": 1}


def test_a_corrected_upload_of_the_same_night_replaces_that_nights_versions():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_2)
    corrected = [FARMER, (502, "CHAIN BETA AD", "Demograd", "0700 555", 4, "0"), SUPPLIER]
    run(engine, "2026-03-03", corrected)
    assert engine.rows(PII, "contractor_id, phone, valid_from, valid_to, is_deleted") == [
        (11, "0888 011", D1, None, False),
        (23, None, D1, None, False),                # not deleted any more
        (502, "0700 000", D1, D2, False),
        (502, "0700 555", D2, None, False),         # 0700 999 is gone
    ]


def test_an_older_night_after_a_newer_one_is_skipped_and_changes_nothing():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_2)
    before = (engine.rows(MAIN), engine.rows(PII))
    result = run(engine, "2026-03-02", NIGHT_1)
    assert result["skipped"] is True and result["newer_night"] == "2026-03-03"
    assert (engine.rows(MAIN), engine.rows(PII)) == before
    assert "skipped, curated already has 2026-03-03" in summary(result)


def test_a_key_back_after_its_deletion_gets_a_new_current_row():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_2)
    result = run(engine, "2026-03-04", NIGHT_2 + [SUPPLIER])
    assert result["targets"]["curated.contractors"]["changed"] == 1
    assert engine.rows(MAIN, "contractor_id, valid_from, valid_to, is_deleted", "contractor_id = 23") == [
        (23, D1, D2, False), (23, D2, D3, True), (23, D3, None, False)]


def test_a_new_empty_column_does_not_make_every_row_changed():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    rows = [r + (None,) for r in NIGHT_1]
    result = run(engine, "2026-03-03", rows, COLS + [("Q77", "VARCHAR")])
    assert result["added_columns"] == {"curated_pii.contractors": ["q77"]}
    assert result["targets"]["curated_pii.contractors"] == {"new": 0, "changed": 0, "deleted": 0}


def test_a_new_column_with_values_is_a_change_in_the_pii_table():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    rows = [r + ("x",) if r[0] == 11 else r + (None,) for r in NIGHT_1]
    result = run(engine, "2026-03-03", rows, COLS + [("Q77", "VARCHAR")])
    assert result["targets"]["curated_pii.contractors"]["changed"] == 1
    assert result["targets"]["curated.contractors"]["changed"] == 0


def test_duplicate_keys_stop_the_table_without_their_values():
    engine = DuckEngine()
    with pytest.raises(MergeError) as error:
        run(engine, "2026-03-02", NIGHT_1 + [CUSTOMER])
    assert str(error.value) == "OBJ100: 1 duplicate and 0 empty keys in stage"


def test_a_changed_column_type_stops_the_table():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    cols = [(n, "VARCHAR") if n == "contractor_type" else (n, t) for n, t in COLS]
    with pytest.raises(MergeError, match=r"^OBJ100: column contractor_type is int in curated.contractors but string"):
        run(engine, "2026-03-03", [r[:4] + (str(r[4]),) + r[5:] for r in NIGHT_1], cols)


def test_the_stage_table_is_dropped_even_when_the_merge_fails():
    engine = DuckEngine()
    with pytest.raises(MergeError):
        run(engine, "2026-03-02", NIGHT_1 + [CUSTOMER])
    assert ("drop", "merge_tmp_obj100_20260302") in engine.log


def test_optimize_only_on_sundays_vacuum_every_night():
    engine = DuckEngine()
    run(engine, "2026-03-01", NIGHT_1)              # a Sunday
    run(engine, "2026-03-02", NIGHT_1)              # a Monday
    maintained = [e for e in engine.log if isinstance(e, tuple) and e[0] == "maintain"]
    assert maintained == [("maintain", MAIN, True), ("maintain", PII, True),
                          ("maintain", MAIN, False), ("maintain", PII, False)]


# --- a table with no registry file ---------------------------------------------

def test_a_table_without_registry_file_is_replaced_every_night():
    engine = DuckEngine()
    cols = [("ID", "VARCHAR"), ("Q05Var", "VARCHAR")]
    run(engine, "2026-03-02", [("1", "a"), ("2", "b")], cols, None, "OBJ411")
    result = run(engine, "2026-03-03", [("1", "c")], cols, None, "OBJ411")
    assert result["targets"] == {"curated_pii.obj411": {"rows": 1}}
    assert engine.rows('"curated_pii"."obj411"') == [("1", "c", D2)]
    older = run(engine, "2026-03-02", [("1", "a")], cols, None, "OBJ411")
    assert older["skipped"] is True
    assert engine.rows('"curated_pii"."obj411"') == [("1", "c", D2)]


# --- names outside [a-z0-9_] (#85 review) -------------------------------------

IBE_COLS = [("RDB$SCRIPT_NAME", "VARCHAR"), ("RDB$SCRIPT", "VARCHAR"), ("BAD NAME", "VARCHAR")]


def test_a_table_with_dollar_names_merges_under_clean_names():
    engine = DuckEngine()
    result = run(engine, "2026-03-02", [], IBE_COLS, None, "IBE$SCRIPTS")   # header only, like the real one
    assert result["targets"] == {"curated_pii.ibe_scripts": {"rows": 0}}
    assert engine.columns("curated_pii", "ibe_scripts") == [
        ("rdb_script_name", "string"), ("rdb_script", "string"), ("bad_name", "string"), ("night", "date")]
    assert ("drop", "merge_tmp_ibe_scripts_20260302") in engine.log
    assert run(engine, "2026-03-03", [("a", "b", "c")], IBE_COLS, None, "IBE$SCRIPTS")["targets"] == {
        "curated_pii.ibe_scripts": {"rows": 1}}


def test_two_columns_that_end_up_with_the_same_name_fail():
    with pytest.raises(MergeError, match=r"two columns end up with the same name \(a_b\)"):
        plan("IBE$SCRIPTS", None, [("A$B", "VARCHAR"), ("A_B", "VARCHAR")])


def test_two_source_tables_that_end_up_with_the_same_name_fail():
    engine = DuckEngine()
    run(engine, "2026-03-02", [("a", "b", "c")], IBE_COLS, None, "IBE$SCRIPTS")
    with pytest.raises(MergeError, match=r"curated_pii.ibe_scripts is already filled from IBE\$SCRIPTS"):
        run(engine, "2026-03-03", [("a", "b", "c")], IBE_COLS, None, "IBE_SCRIPTS")
    assert engine.rows('"curated_pii"."ibe_scripts"') == [("a", "b", "c", D1)]


# --- the last merged night is kept on the table (#85 review) -------------------

def test_every_merged_night_is_marked_on_its_tables_even_without_changes():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_1)                       # nothing changed
    for ref in (MAIN, PII):
        assert engine.params[ref] == {"merged_night": "2026-03-03", "source_table": "OBJ100", "merged_rows": "3"}


def test_a_table_that_lost_its_merged_night_is_merged_as_a_first_night_and_listed():
    """#148/#155: a write through Athena (the erasure one-off) replaces the Glue
    parameters. The next night merges it as a first night and lists it for the
    warning; it does not fail, so a rerun can still repair a half-marked night."""
    engine = DuckEngine()
    first = run(engine, "2026-03-02", NIGHT_1)
    assert first["unmarked"] == []                                 # new tables: nothing to warn about
    assert run(engine, "2026-03-03", NIGHT_1)["unmarked"] == []    # marked: nothing either
    engine.params.pop(MAIN)                                        # the mark is gone from the main table
    result = run(engine, "2026-03-04", NIGHT_1)
    assert result["skipped"] is False
    assert result["unmarked"] == ["curated.contractors"]
    assert engine.params[MAIN]["merged_night"] == "2026-03-04"     # and marked again after the merge
    assert run(engine, "2026-03-05", NIGHT_1)["unmarked"] == []


def test_an_older_night_after_an_unchanged_newer_one_is_skipped():
    """The review's case: 09-14, an unchanged 09-15, then 09-14 again."""
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_1)
    before = (engine.rows(MAIN), engine.rows(PII))
    result = run(engine, "2026-03-02", NIGHT_1)
    assert result["skipped"] is True and result["newer_night"] == "2026-03-03"
    assert (engine.rows(MAIN), engine.rows(PII)) == before


def test_a_late_missed_night_does_not_bring_back_old_values():
    """502 changes on 03-03 and back on 03-04; 03-03 arrives only after 03-04."""
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-04", NIGHT_1)
    before = engine.rows(PII)
    assert run(engine, "2026-03-03", NIGHT_2)["skipped"] is True
    assert engine.rows(PII) == before


def test_a_skipped_night_adds_no_columns_and_creates_no_stage_table():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-03", NIGHT_1)
    engine.log.clear()
    cols = COLS + [("Q77", "VARCHAR")]
    result = run(engine, "2026-03-02", [r + ("x",) for r in NIGHT_1], cols)
    assert result["skipped"] is True and result["added_columns"] == {}
    assert "q77" not in [n for n, _ in engine.columns("curated_pii", "contractors")]
    assert engine.log == []


def test_a_night_that_fails_is_not_marked():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    with pytest.raises(MergeError):
        run(engine, "2026-03-03", NIGHT_1 + [CUSTOMER])
    assert engine.params[MAIN]["merged_night"] == "2026-03-02"


# --- Athena -------------------------------------------------------------------

class FakeAthena:
    def __init__(self, fail_on=None, rows=None):
        self.sql, self.fail_on, self.rows = [], fail_on, rows or [["x"], ["7"]]

    def start_query_execution(self, QueryString, WorkGroup):
        assert WorkGroup == "pipeline"
        self.sql.append(QueryString)
        return {"QueryExecutionId": str(len(self.sql))}

    def get_query_execution(self, QueryExecutionId):
        sql = self.sql[int(QueryExecutionId) - 1]
        if self.fail_on and self.fail_on in sql:
            return {"QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": "value 'FARMER 01' broke it",
                                                  "AthenaError": {"ErrorCategory": 2, "ErrorType": 1306}}}}
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}

    def get_query_results(self, QueryExecutionId):
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": v} for v in r]} for r in self.rows]}}


class FakeGlue:
    class exceptions:
        class EntityNotFoundException(Exception):
            pass

    def __init__(self, tables=None, parameters=None):
        self.tables = tables or {}
        self.parameters = parameters or {}
        self.updates = []

    def get_table(self, DatabaseName, Name):
        if (DatabaseName, Name) not in self.tables:
            raise self.exceptions.EntityNotFoundException()
        return {"Table": {
            "Name": Name, "DatabaseName": DatabaseName, "CreateTime": "2026-03-02", "VersionId": "7",
            "CatalogId": "<your-dev-account-id>", "TableType": "EXTERNAL_TABLE",
            "Parameters": dict(self.parameters.get((DatabaseName, Name), {})),
            "StorageDescriptor": {"Columns": [{"Name": n, "Type": t} for n, t in self.tables[(DatabaseName, Name)]]}}}

    def update_table(self, **args):
        self.updates.append(args)


def test_a_new_curated_table_is_iceberg_with_a_7_day_snapshot_age_in_its_folder():
    athena = FakeAthena()
    engine = Athena(athena, FakeGlue(), "pipeline", "lake-curated", "OBJ100")
    main, pii = plan("OBJ100", SCHEMA, COLS)
    engine.create(main)
    engine.create(pii)
    assert "LOCATION 's3://lake-curated/contractors/'" in athena.sql[0]
    assert "LOCATION 's3://lake-curated/pii/contractors/'" in athena.sql[1]
    for sql in athena.sql:
        assert "'table_type'='ICEBERG'" in sql and "'vacuum_max_snapshot_age_seconds'='604800'" in sql
        assert "`valid_from` date, `valid_to` date, `is_current` boolean, `is_deleted` boolean" in sql


def test_the_stage_table_reads_by_position_and_is_dropped_first():
    athena = FakeAthena()
    engine = Athena(athena, FakeGlue(), "pipeline", "lake-curated", "OBJ100")
    ref = engine.create_stage_table("merge_tmp_obj100_20260302", [("Q05Var", "VARCHAR"), ("amount", "DECIMAL(18,3)")],
                                    "s3://stage/obj100/dt=2026-03-02/", "OBJ100")
    assert ref == '"stage"."merge_tmp_obj100_20260302"'
    assert athena.sql[0] == "DROP TABLE IF EXISTS `stage`.`merge_tmp_obj100_20260302`"
    assert "(`q05var` string, `amount` decimal(18,3)) STORED AS PARQUET" in athena.sql[1]
    assert "'parquet.column.index.access'='true'" in athena.sql[1]


def test_an_athena_failure_names_the_statement_but_never_its_values():
    engine = Athena(FakeAthena(fail_on="MERGE"), FakeGlue(), "pipeline", "lake-curated", "OBJ100")
    with pytest.raises(MergeError) as error:
        engine.execute("MERGE INTO x USING y ON true WHEN MATCHED THEN DELETE")
    assert str(error.value) == "OBJ100: Athena MERGE failed (category 2, type 1306)"
    assert "FARMER" not in str(error.value)


def test_athena_results_skip_the_header_row():
    engine = Athena(FakeAthena(rows=[["_col0", "_col1"], ["3", None]]), FakeGlue(), "pipeline", "b", "OBJ100")
    engine.athena.rows = [["_col0", "_col1"], ["3", "x"]]
    assert engine.row("SELECT 1") == ["3", "x"]


def test_glue_columns_or_none():
    engine = Athena(FakeAthena(), FakeGlue({("curated", "contractors"): [("contractor_id", "bigint")]}),
                    "pipeline", "b", "OBJ100")
    assert engine.columns("curated", "contractors") == [("contractor_id", "bigint")]
    assert engine.columns("curated", "invoices") is None


def test_marking_a_table_keeps_its_iceberg_parameters_and_uses_the_version():
    glue = FakeGlue({("curated", "contractors"): [("contractor_id", "bigint")]},
                    {("curated", "contractors"): {"table_type": "ICEBERG", "metadata_location": "s3://m/1.json"}})
    engine = Athena(FakeAthena(), glue, "pipeline", "b", "OBJ100")
    main, _ = plan("OBJ100", SCHEMA, COLS)
    assert engine.table_parameters(main) == {"table_type": "ICEBERG", "metadata_location": "s3://m/1.json"}
    engine.set_table_parameters(main, {"merged_night": "2026-03-03", "source_table": "OBJ100"})
    [update] = glue.updates
    assert update["DatabaseName"] == "curated" and update["VersionId"] == "7"
    assert update["SkipArchive"] is True
    assert set(update["TableInput"]) == {"Name", "TableType", "Parameters", "StorageDescriptor"}
    assert update["TableInput"]["Parameters"] == {"table_type": "ICEBERG", "metadata_location": "s3://m/1.json",
                                                  "merged_night": "2026-03-03", "source_table": "OBJ100"}
    assert engine.table_parameters(plan("OBJ411", None, [("ID", "VARCHAR")])[0]) is None


def test_vacuum_and_optimize_use_plain_names():
    athena = FakeAthena()
    engine = Athena(athena, FakeGlue(), "pipeline", "b", "OBJ100")
    main, pii = plan("OBJ100", SCHEMA, COLS)
    engine.maintain(main, optimize=True)
    engine.maintain(pii, optimize=False)
    assert athena.sql == ["OPTIMIZE curated.contractors REWRITE DATA USING BIN_PACK",
                          "VACUUM curated.contractors", "VACUUM curated_pii.contractors"]


def test_a_query_athena_refuses_to_start_is_a_merge_error_without_its_message():
    class Rejected(Exception):
        response = {"Error": {"Code": "InvalidRequestException", "Message": "line 1:1: 'FARMER 01'"}}

    class Refusing(FakeAthena):
        def start_query_execution(self, QueryString, WorkGroup):
            raise Rejected("line 1:1: 'FARMER 01'")

    engine = Athena(Refusing(), FakeGlue(), "pipeline", "b", "OBJ100")
    with pytest.raises(MergeError) as error:
        engine.execute("VACUUM curated.contractors")
    assert str(error.value) == "OBJ100: Athena rejected VACUUM (InvalidRequestException)"


# --- small parts ---------------------------------------------------------------

def test_stage_types_become_athena_types():
    assert stage_type("BIGINT", "T", "c") == "bigint"
    assert stage_type("VARCHAR", "T", "c") == "string"
    assert stage_type("DECIMAL(18,3)", "T", "c") == "decimal(18,3)"
    with pytest.raises(MergeError, match="column c has a type the merge does not handle"):
        stage_type("BLOB", "T", "c")


def test_strange_dates_and_names_are_rejected():
    with pytest.raises(MergeError):
        check_date("2026-3-2")
    with pytest.raises(MergeError):
        check_date("2026-02-30")
    with pytest.raises(MergeError, match="is not a plain name"):
        plan("OBJ100", None, [("1st", "VARCHAR")])


def test_read_stage_columns_from_a_real_parquet_file(tmp_path):
    path = str(tmp_path / "data.parquet")
    duckdb.sql(f"COPY (SELECT 1::BIGINT AS id, 'a' AS \"Q05Var\", 1.5::DECIMAL(18,3) AS amount) TO '{path}' (FORMAT PARQUET)")
    assert read_stage_columns(path) == [("id", "BIGINT"), ("Q05Var", "VARCHAR"), ("amount", "DECIMAL(18,3)")]
    assert read_stage_rows(path) == 1


def test_a_rerun_with_fewer_rows_marks_the_new_row_count():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1)
    run(engine, "2026-03-02", NIGHT_1[:2])                 # the same night again, one row fewer
    assert engine.params[MAIN]["merged_rows"] == "2"


# --- the old all-text copy (#112) ------------------------------------------------

OLD = '"curated_pii"."obj100"'


def exists(engine, ref):
    database, name = (part.strip('"') for part in ref.split("."))
    return engine.columns(database, name) is not None


def test_a_table_that_gets_a_registry_file_drops_its_old_all_text_copy():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1, schema=None)            # no registry file yet
    assert exists(engine, OLD) and engine.params[OLD]["source_table"] == "OBJ100"
    result = run(engine, "2026-03-03", NIGHT_1)                # registered now
    assert result["dropped"] == ["curated_pii.obj100"]
    assert not exists(engine, OLD) and OLD not in engine.params
    assert exists(engine, MAIN) and exists(engine, PII)      # the new tables are in
    assert engine.log.count(("drop_table", OLD)) == 1
    assert engine.params[MAIN]["merged_night"] == "2026-03-03"


def test_an_old_table_with_another_tables_mark_is_not_dropped():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1, schema=None)
    engine.params[OLD]["source_table"] = "OBJ999"            # not ours
    result = run(engine, "2026-03-03", NIGHT_1)
    assert result["dropped"] == [] and exists(engine, OLD)


def test_an_old_table_without_a_mark_is_not_dropped():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1, schema=None)
    engine.params[OLD] = {}
    assert run(engine, "2026-03-03", NIGHT_1)["dropped"] == [] and exists(engine, OLD)


def test_a_rerun_of_the_night_drops_nothing_and_does_not_fail():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1, schema=None)
    run(engine, "2026-03-03", NIGHT_1)
    again = run(engine, "2026-03-03", NIGHT_1)
    assert again["dropped"] == [] and exists(engine, MAIN)


def test_a_table_registered_from_the_start_drops_nothing():
    engine = DuckEngine()
    assert run(engine, "2026-03-02", NIGHT_1)["dropped"] == []
    assert not any(isinstance(e, tuple) and e[0] == "drop_table" for e in engine.log)


def test_a_table_without_a_registry_file_never_drops_itself():
    engine = DuckEngine()
    run(engine, "2026-03-02", NIGHT_1, schema=None)
    result = run(engine, "2026-03-03", NIGHT_1, schema=None)
    assert result["dropped"] == [] and exists(engine, OLD)


def test_the_old_name_is_never_one_of_tonights_targets():
    # A registry file whose curated table has the raw name: curated_pii.obj100
    # is then tonight's pii target, not an old copy.
    schema = dict(SCHEMA, curated_table="obj100")
    targets = plan("OBJ100", schema, COLS)
    assert '"curated_pii"."obj100"' in [t.ref for t in targets]
    assert old_table("OBJ100", schema, targets) is None
    assert old_table("OBJ100", None, plan("OBJ100", None, COLS)) is None
