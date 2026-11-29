"""Tests for the checks (issue #75): real Parquet files written by DuckDB, a fake
store for S3 and Glue. No AWS."""

import copy
import shutil
from pathlib import Path

import duckdb
import pytest

from handler import (
    AwsStore,
    ChecksError,
    check_night,
    foreign_keys,
    settings_from,
    shrink_percent,
    stage_key,
)
from lakecore.registry import load_registry

REGISTRY = {
    "OBJ100": {
        "source_table": "OBJ100", "curated_table": "contractors", "primary_key": ["contractor_id"],
        "columns": [{"source": "ID", "name": "contractor_id", "type": "bigint"},
                    {"source": "Q02", "name": "contractor_name", "type": "string", "pii": True}],
    },
    "OBJ520": {
        "source_table": "OBJ520", "curated_table": "shipments", "primary_key": ["shipment_id"],
        "columns": [{"source": "ID", "name": "shipment_id", "type": "bigint"},
                    {"source": "Q01", "name": "shipment_date", "type": "date"},
                    {"source": "Q02", "name": "customer_id", "type": "bigint",
                     "foreign_key": "OBJ100.ID", "foreign_key_min_match": 99},
                    {"source": "Q03", "name": "store_id", "type": "bigint",
                     "foreign_key": "OBJ110.ID", "foreign_key_pending": True}],
    },
}
SETTINGS = {"max_shrink_percent": 20, "min_rows_for_shrink": 10, "date_min": "2005-01-01",
            "date_max": "2030-01-01"}
D1, D2 = "2026-03-02", "2026-03-03"


def contractors(n):
    return f"SELECT range AS contractor_id, 'X' AS contractor_name FROM range(1, {n + 1})"


def shipments(n, customer_of=lambda i: "1 + i % 10", date="DATE '2026-03-02'"):
    return (f"SELECT i AS shipment_id, {date} AS shipment_date, {customer_of(0)} AS customer_id, "
            f"NULL::BIGINT AS store_id FROM (SELECT range AS i FROM range(1, {n + 1}))")


class FakeStore:
    """Stage files on disk under keys, merged_night per curated table."""

    def __init__(self, root: Path):
        self.root, self.nights = root, {}

    def put(self, table, date, sql):
        path = self.root / stage_key(table, date)
        path.parent.mkdir(parents=True, exist_ok=True)
        duckdb.sql(f"COPY ({sql}) TO '{path}' (FORMAT PARQUET)")

    def download(self, key, path):
        source = self.root / key
        if not source.exists():
            return False
        shutil.copy(source, path)
        return True

    def last_merge(self, curated_table):
        """nights holds a night ("2026-03-02": marked before merged_rows) or {"night", "rows"}."""
        mark = self.nights.get(curated_table)
        if mark is None or isinstance(mark, dict):
            return mark
        return {"night": mark, "rows": None}


@pytest.fixture
def store(tmp_path):
    return FakeStore(tmp_path / "stage")


def tonight(store, date, contractors_sql=None, shipments_sql=None):
    store.put("OBJ100", date, contractors_sql or contractors(20))
    store.put("OBJ520", date, shipments_sql or shipments(50))
    return {t: {"rows": 0, "file": stage_key(t, date)} for t in ("OBJ100", "OBJ520")}


def run(store, date, tables, tmp_path, settings=SETTINGS, registry=REGISTRY):
    return check_night(store, date, tables, registry, dict(settings, tmp_dir=str(tmp_path)))


def with_zero_means_none():
    """REGISTRY with OBJ520.customer_id marked zero_means_none."""
    registry = copy.deepcopy(REGISTRY)
    registry["OBJ520"]["columns"][2]["zero_means_none"] = True
    return registry


# --- a good night ----------------------------------------------------------------

def test_a_good_first_night_has_no_warnings(store, tmp_path):
    result = run(store, D1, tonight(store, D1), tmp_path)
    assert result == {"date": D1, "checked": 2, "warnings": [], "date_warnings": []}


# --- fails -----------------------------------------------------------------------

def test_a_registry_table_missing_from_the_export_fails(store, tmp_path):
    tables = tonight(store, D1)
    del tables["OBJ520"]
    with pytest.raises(ChecksError, match="OBJ520: not in tonight's export"):
        run(store, D1, tables, tmp_path)


def test_a_table_that_shrank_more_than_the_limit_fails(store, tmp_path):
    tonight(store, D1)
    store.nights = {"contractors": D1, "shipments": D1}
    tables = tonight(store, D2, shipments_sql=shipments(25))        # 50 -> 25 rows
    with pytest.raises(ChecksError) as error:
        run(store, D2, tables, tmp_path)
    assert str(error.value) == f"OBJ520: 25 rows, 50 on {D1} (-50.0%, more than 20%)"


def test_shrinking_within_the_limit_passes(store, tmp_path):
    tonight(store, D1)
    store.nights = {"contractors": D1, "shipments": D1}
    assert run(store, D2, tonight(store, D2, shipments_sql=shipments(45)), tmp_path)["warnings"] == []


def test_a_small_table_is_not_shrink_checked(store, tmp_path):
    tonight(store, D1, contractors_sql=contractors(8), shipments_sql=shipments(50, lambda _: "1"))
    store.nights = {"contractors": D1, "shipments": D1}
    # 8 -> 4 contractors is -50%, but 8 is below the minimum of 10 rows
    tables = tonight(store, D2, contractors_sql=contractors(4), shipments_sql=shipments(50, lambda _: "1"))
    assert run(store, D2, tables, tmp_path)["warnings"] == []


def test_shrink_compares_with_the_last_merged_night_not_yesterday(store, tmp_path):
    store.put("OBJ520", "2026-03-01", shipments(50))
    store.put("OBJ100", "2026-03-01", contractors(20))
    store.nights = {"contractors": "2026-03-01", "shipments": "2026-03-01"}
    # 03-02 failed and never reached curated: 03-03 is compared with 03-01
    with pytest.raises(ChecksError, match="50 on 2026-03-01"):
        run(store, D2, tonight(store, D2, shipments_sql=shipments(30)), tmp_path)


def test_duplicate_and_empty_keys_fail_without_values(store, tmp_path):
    dupes = shipments(50) + " UNION ALL SELECT 7, DATE '2026-03-02', 1, NULL UNION ALL SELECT NULL, DATE '2026-03-02', 1, NULL"
    with pytest.raises(ChecksError) as error:
        run(store, D1, tonight(store, D1, shipments_sql=dupes), tmp_path)
    assert str(error.value) == "OBJ520: 1 duplicate and 1 empty keys"


def test_every_failure_is_listed_in_one_error(store, tmp_path):
    tables = tonight(store, D1, contractors_sql=contractors(20) + " UNION ALL SELECT 3, 'X'")
    del tables["OBJ520"]
    with pytest.raises(ChecksError) as error:
        run(store, D1, tables, tmp_path)
    assert str(error.value) == "OBJ520: not in tonight's export; OBJ100: 1 duplicate and 0 empty keys"


def test_a_missing_stage_file_tonight_fails(store, tmp_path):
    tables = tonight(store, D1)
    tables["OBJ520"]["file"] = "obj520/dt=2026-03-02/gone.parquet"
    with pytest.raises(ChecksError, match="OBJ520: tonight's stage file is missing"):
        run(store, D1, tables, tmp_path)


# --- warns -----------------------------------------------------------------------

def test_a_foreign_key_below_its_rate_warns(store, tmp_path):
    # every 10th shipment points to contractor 99, who does not exist: 90% match
    sql = shipments(50, customer_of=lambda _: "CASE WHEN i % 10 = 0 THEN 99 ELSE 1 + i % 10 END")
    result = run(store, D1, tonight(store, D1, shipments_sql=sql), tmp_path)
    assert result["warnings"] == [
        "OBJ520.customer_id -> OBJ100: 90.0% match (5 of 50 not found, expected at least 99%)"]


def test_empty_foreign_key_values_do_not_count(store, tmp_path):
    sql = shipments(50, customer_of=lambda _: "CASE WHEN i % 2 = 0 THEN NULL ELSE 1 + i % 10 END")
    assert run(store, D1, tonight(store, D1, shipments_sql=sql), tmp_path)["warnings"] == []


# every 5th shipment has customer 0, which the target has no row for: 80% match
ZEROS = shipments(50, customer_of=lambda _: "CASE WHEN i % 5 = 0 THEN 0 ELSE 1 + i % 10 END")


def test_a_zero_is_left_out_when_the_column_says_zero_means_none(store, tmp_path):
    result = run(store, D1, tonight(store, D1, shipments_sql=ZEROS), tmp_path, registry=with_zero_means_none())
    assert result["warnings"] == []


def test_a_zero_still_counts_without_the_flag(store, tmp_path):
    """0 is a real ID in some tables (OBJ08, OBJ12, OBJ209): without the flag a 0
    that finds no row is a broken link and must still warn."""
    result = run(store, D1, tonight(store, D1, shipments_sql=ZEROS), tmp_path)
    assert result["warnings"] == [
        "OBJ520.customer_id -> OBJ100: 80.0% match (10 of 50 not found, expected at least 99%)"]


def test_zero_means_none_still_catches_a_real_broken_link(store, tmp_path):
    """Zeros left out, but a non-zero value with no row still counts: 9 of the
    40 non-zero values point to contractor 99."""
    sql = shipments(50, customer_of=lambda _: (
        "CASE WHEN i % 5 = 0 THEN 0 WHEN i % 5 = 1 AND i < 45 THEN 99 ELSE 1 + i % 10 END"))
    result = run(store, D1, tonight(store, D1, shipments_sql=sql), tmp_path, registry=with_zero_means_none())
    assert result["warnings"] == [
        "OBJ520.customer_id -> OBJ100: 77.5% match (9 of 40 not found, expected at least 99%)"]



# every 5th shipment belongs to an erased contractor: -1, no row in OBJ100 (#148)
ERASED_SHIPMENTS = shipments(50, customer_of=lambda _: "CASE WHEN i % 5 = 0 THEN -1 ELSE 1 + i % 10 END")


def test_strange_dates_warn_with_counts_only(store, tmp_path):
    sql = shipments(50, date="CASE WHEN i = 1 THEN DATE '0116-04-17' WHEN i = 2 THEN DATE '2772-01-05' "
                             "ELSE DATE '2026-03-02' END")
    result = run(store, D1, tonight(store, D1, shipments_sql=sql), tmp_path)
    assert result["date_warnings"] == ["OBJ520.shipment_date: 2 dates outside 2005-01-01..2030-01-01"]
    assert result["warnings"] == []     # the subject counts only these


def test_an_expired_stage_file_of_the_last_night_warns(store, tmp_path):
    store.nights = {"contractors": "2025-11-01", "shipments": "2025-11-01"}   # stage keeps 90 days
    result = run(store, D1, tonight(store, D1), tmp_path)
    assert result["warnings"] == [
        "OBJ100: the stage file of the last merged night 2025-11-01 is gone, shrink not checked",
        "OBJ520: the stage file of the last merged night 2025-11-01 is gone, shrink not checked"]


def test_an_older_night_than_curated_warns_and_is_not_shrink_checked(store, tmp_path):
    store.nights = {"contractors": D2, "shipments": D2}
    result = run(store, D1, tonight(store, D1, shipments_sql=shipments(5)), tmp_path)
    assert result["warnings"][1] == f"OBJ520: older than curated's night {D2}, shrink not checked (the merge skips it)"


def test_a_rerun_of_the_same_night_passes(store, tmp_path):
    tables = tonight(store, D1)
    store.nights = {"contractors": {"night": D1, "rows": 20}, "shipments": {"night": D1, "rows": 50}}
    assert run(store, D1, tables, tmp_path)["warnings"] == []


def test_a_rerun_with_half_the_rows_fails_against_merged_rows(store, tmp_path):
    """The #89 review case: the same night uploaded again with half of OBJ520."""
    store.nights = {"contractors": {"night": D1, "rows": 20}, "shipments": {"night": D1, "rows": 50}}
    with pytest.raises(ChecksError) as error:
        run(store, D1, tonight(store, D1, shipments_sql=shipments(25)), tmp_path)
    assert str(error.value) == f"OBJ520: 25 rows, 50 on {D1} (-50.0%, more than 20%)"


def test_merged_rows_is_used_before_the_stage_file(store, tmp_path):
    # no stage file of D1 at all: merged_rows is enough
    store.nights = {"contractors": {"night": D1, "rows": 20}, "shipments": {"night": D1, "rows": 50}}
    with pytest.raises(ChecksError, match="OBJ520: 25 rows, 50 on"):
        run(store, D2, tonight(store, D2, shipments_sql=shipments(25)), tmp_path)


def test_a_rerun_of_a_table_marked_before_merged_rows_warns(store, tmp_path):
    store.nights = {"contractors": {"night": D1, "rows": 20}, "shipments": D1}
    result = run(store, D1, tonight(store, D1), tmp_path)
    assert result["warnings"] == [f"OBJ520: a rerun of {D1} and no merged_rows yet, shrink not checked"]


# --- the registry ----------------------------------------------------------------

def test_foreign_keys_skip_pending_and_unknown_targets():
    assert foreign_keys(REGISTRY) == [{"table": "OBJ520", "column": "customer_id", "target": "OBJ100",
                                       "target_column": "contractor_id", "min_match": 99.0,
                                       "zero_means_none": False}]


def test_shrink_percent():
    assert shrink_percent(100, 80) == 20.0
    assert shrink_percent(100, 120) == 0.0
    assert shrink_percent(0, 5) == 0.0


def test_bad_dates_and_names_are_rejected(store, tmp_path):
    with pytest.raises(ChecksError, match="date must"):
        run(store, "2026-02-30", {}, tmp_path)


def test_settings_from_the_environment():
    env = {"CHECKS_MAX_SHRINK_PERCENT": "20", "CHECKS_MIN_ROWS_FOR_SHRINK": "1000",
           "CHECKS_DATE_MIN": "2005-01-01", "CHECKS_DATE_MAX": "2030-01-01"}
    assert settings_from(env) == {"max_shrink_percent": 20.0, "min_rows_for_shrink": 1000,
                                  "date_min": "2005-01-01", "date_max": "2030-01-01"}


class Missing(Exception):
    response = {"Error": {"Code": "404"}}


class Denied(Exception):
    response = {"Error": {"Code": "AccessDenied", "Message": "contractor 'FARMER 01'"}}


class FakeS3:
    def __init__(self, error=None):
        self.error = error

    def download_file(self, Bucket, Key, Filename):
        if self.error:
            raise self.error
        Path(Filename).write_bytes(b"x")


class FakeGlue:
    class exceptions:
        class EntityNotFoundException(Exception):
            pass

    def __init__(self, tables):
        self.tables = tables

    def get_table(self, DatabaseName, Name):
        assert DatabaseName == "curated"
        if Name not in self.tables:
            raise self.exceptions.EntityNotFoundException()
        return {"Table": {"Parameters": self.tables[Name]}}


def test_aws_store(tmp_path):
    glue = FakeGlue({"contractors": {"merged_night": D1, "merged_rows": "20", "metadata_location": "s3://m"},
                     "articles": {"merged_night": D1}, "shipments": {}})
    store = AwsStore(FakeS3(), glue, "stage")
    assert store.download("k", str(tmp_path / "f")) is True
    assert store.last_merge("contractors") == {"night": D1, "rows": 20}
    assert store.last_merge("articles") == {"night": D1, "rows": None}
    assert store.last_merge("shipments") is None
    assert store.last_merge("invoices") is None
    assert AwsStore(FakeS3(Missing()), glue, "stage").download("k", str(tmp_path / "g")) is False
    with pytest.raises(ChecksError) as error:
        AwsStore(FakeS3(Denied()), glue, "stage").download("k", str(tmp_path / "h"))
    assert str(error.value) == "stage file k could not be read (AccessDenied)"

