"""Tests for the transform handler: small synthetic files with dirty values,
DuckDB for real, a fake S3 client, no AWS."""

import gzip
import os

import duckdb
import pytest

from handler import (
    TransformError,
    connect,
    plan_table,
    stage_key,
    strptime_format,
    summary,
    transform_night,
    transform_table,
)

# A registry entry in the shape of schemas/*.yml.
SHIPMENTS = {
    "source_table": "OBJ520",
    "columns": [
        {"source": "ID", "name": "shipment_id", "type": "bigint"},
        {"source": "Q01", "name": "shipment_date", "type": "date", "format": "dd.MM.yyyy"},
        {"source": "Q08", "name": "chain_order_reference", "type": "string", "transform": "trim"},
        {"source": "Q17", "name": "cost_total", "type": "decimal(18,2)"},
        {"source": "Q98", "name": "created_at", "type": "timestamp", "format": "dd.MM.yyyy HH:mm:ss"},
        {"source": "Q10", "name": "delivery_date", "type": "date", "format": "dd.MM.yyyy"},
        {"source": "Q197", "name": "is_active", "type": "boolean"},
    ],
    "unknown": [{"source": "Q87", "observed": "always 0"}],
    "dropped": [{"source": "Q50", "reason": "never used"}],
}

# Dirty on purpose, like the real export: padded text, zero dates, a blank
# field, a bad date and a bad number, an unknown column (Q87), a new column
# nobody has seen (Q99), a dropped column (Q50), and Q10 missing entirely.
SHIPMENTS_CSV = (
    'ID,Q01,Q08,Q17,Q98,Q197,Q87,Q99,Q50\r\n'
    '"1042","15.03.2026","  CH-77   ","1234.50","15.03.2026 06:30:00","1","0","x","drop me"\r\n'
    '"1043","15.13.2026","","99.90","00.00.0000 00:00:00","0","0","y","drop me"\r\n'
    '"1044","00.00.0000","  LIDL-5  ","12a","16.03.2026 07:00:00","1","0","","drop me"\r\n'
)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return str(path)


def run_table(tmp_path, csv_text, schema, table="OBJ520"):
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    stats = transform_table(conn, table, write(tmp_path, "in.csv", csv_text), schema, out)
    rows = conn.execute(f"SELECT * FROM read_parquet('{out}') ORDER BY 1").fetchall()
    types = dict(conn.execute(f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM read_parquet('{out}'))").fetchall())
    return stats, rows, types


# --- small pieces ----------------------------------------------------------------


def test_java_date_formats_become_strptime_formats():
    assert strptime_format("dd.MM.yyyy") == "%d.%m.%Y"
    assert strptime_format("dd.MM.yyyy HH:mm:ss") == "%d.%m.%Y %H:%M:%S"


def test_stage_key_is_the_lowercase_table_and_the_date():
    assert stage_key("OBJ520", "2026-03-02") == "obj520/dt=2026-03-02/data.parquet"


def test_strange_date_is_rejected():
    with pytest.raises(ValueError):
        stage_key("OBJ520", "../secret")


def test_unknown_registry_type_is_an_error():
    with pytest.raises(ValueError, match="unknown type"):
        plan_table(["ID"], {"columns": [{"source": "ID", "name": "id", "type": "money"}]})


def test_plan_lists_new_and_missing_columns():
    plan = plan_table(["ID", "Q01", "Q08", "Q17", "Q98", "Q197", "Q87", "Q99", "Q50"], SHIPMENTS)

    assert plan["new_columns"] == ["Q99"]
    assert plan["missing_columns"] == ["Q10"]


# --- one table, DuckDB for real ---------------------------------------------------


def test_names_and_types_come_from_the_registry(tmp_path):
    _, _, types = run_table(tmp_path, SHIPMENTS_CSV, SHIPMENTS)

    assert types == {
        "shipment_id": "BIGINT",
        "shipment_date": "DATE",
        "chain_order_reference": "VARCHAR",
        "cost_total": "DECIMAL(18,2)",
        "created_at": "TIMESTAMP",
        "is_active": "BOOLEAN",
        "Q87": "VARCHAR",
        "Q99": "VARCHAR",
        "delivery_date": "DATE",
    }


def test_dirty_values_are_cleaned(tmp_path):
    _, rows, _ = run_table(tmp_path, SHIPMENTS_CSV, SHIPMENTS)
    first, second, third = rows

    assert str(first[1]) == "2026-03-15"           # dd.mm.yyyy -> a real date
    assert first[2] == "CH-77"                      # padded text is trimmed
    assert str(first[3]) == "1234.50"               # text -> decimal
    assert str(first[4]) == "2026-03-15 06:30:00"   # timestamp
    assert first[5] is True                         # "1" -> true
    assert second[1] is None                        # month 13 -> null
    assert second[5] is False                       # boolean "0" -> false, not null
    assert second[2] is None                        # blank -> null
    assert second[4] is None                        # zero timestamp -> null
    assert third[1] is None                         # zero date -> null
    assert third[3] is None                         # "12a" -> null
    assert third[7] is None                         # blank unknown column -> null


def test_only_real_cast_failures_are_counted(tmp_path):
    stats, _, _ = run_table(tmp_path, SHIPMENTS_CSV, SHIPMENTS)

    # month 13 and "12a"; the zero date, the zero timestamp and the blank are
    # expected nulls, not failures.
    assert stats["cast_failures"] == {"shipment_date": 1, "cost_total": 1}
    assert stats["rows"] == 3


ZEROS = {
    "columns": [
        {"source": "ID", "name": "id", "type": "bigint"},
        {"source": "Q01", "name": "document_type", "type": "int"},
        {"source": "Q02", "name": "net_amount", "type": "decimal(18,4)"},
        {"source": "Q03", "name": "unit_price", "type": "decimal(18,5)"},
        {"source": "Q04", "name": "is_active", "type": "boolean"},
        {"source": "Q05", "name": "paid_on", "type": "date", "format": "dd.MM.yyyy"},
    ],
}


def test_zeros_in_numbers_and_booleans_are_real_values(tmp_path):
    # Regression (PR review): the zero-date rule turned these into nulls.
    stats, rows, _ = run_table(
        tmp_path, 'ID,Q01,Q02,Q03,Q04,Q05\r\n"1","0","0.00","0.00000","0","00.00.0000"\r\n', ZEROS
    )

    assert rows == [(1, 0, 0, 0, False, None)]
    assert str(rows[0][2]) == "0.0000"
    assert stats["cast_failures"] == {}             # the zero date is expected, not a failure


def test_zero_date_rule_is_only_the_exact_pattern(tmp_path):
    # "0" or "0.0" in a date column is not the ERP's zero date: it is a value
    # that cannot be read as a date, so it is counted.
    stats, rows, _ = run_table(
        tmp_path, 'ID,Q05\r\n"1","0"\r\n"2","00.00.0000 00:00:00"\r\n"3","0.0"\r\n', ZEROS
    )

    assert [row[5] for row in rows] == [None, None, None]
    assert stats["cast_failures"] == {"paid_on": 2}


DATES = {
    "columns": [
        {"source": "ID", "name": "id", "type": "bigint"},
        {"source": "Q01", "name": "best_before_date", "type": "date", "format": "dd.MM.yyyy"},
        {"source": "Q02", "name": "created_at", "type": "timestamp", "format": "dd.MM.yyyy HH:mm:ss"},
    ],
}


def test_delphi_zero_date_is_empty(tmp_path):
    # Issue #91: Delphi counts days from 30.12.1899, so an empty date in the
    # ERP comes out as that day. Like 00.00.0000 it means "no date".
    stats, rows, _ = run_table(
        tmp_path, 'ID,Q01,Q02\r\n"1","30.12.1899","30.12.1899 00:00:00"\r\n', DATES
    )

    assert rows == [(1, None, None)]
    assert stats["cast_failures"] == {}             # expected empties, not failures


def test_days_next_to_the_delphi_zero_date_stay_dates(tmp_path):
    # Only that exact day is empty. A neighbour is a real (wrong) date, and
    # the checks keep warning about it.
    stats, rows, _ = run_table(
        tmp_path,
        'ID,Q01,Q02\r\n'
        '"1","31.12.1899","30.12.1899 06:00:00"\r\n'
        '"2","30.12.1898","29.12.1899 00:00:00"\r\n',
        DATES,
    )

    assert [str(row[1]) for row in rows] == ["1899-12-31", "1898-12-30"]
    assert [str(row[2]) for row in rows] == ["1899-12-30 06:00:00", "1899-12-29 00:00:00"]
    assert stats["cast_failures"] == {}


def test_whole_number_columns_do_not_round(tmp_path):
    # TRY_CAST('12.50' AS INTEGER) is 13 in DuckDB; here it is null and counted.
    stats, rows, _ = run_table(
        tmp_path, 'ID,Q01\r\n"1","12.50"\r\n"2","-7"\r\n"3","+4"\r\n"4.0","1"\r\n', ZEROS
    )

    assert [(row[0], row[1]) for row in rows] == [(1, None), (2, -7), (3, 4), (None, 1)]
    assert stats["cast_failures"] == {"document_type": 1, "id": 1}


def test_decimals_do_not_round_or_accept_scientific_notation(tmp_path):
    # TRY_CAST('12.555' AS DECIMAL(18,2)) is 12.56 in DuckDB, and '1e2' is
    # 100.00; here both are null and counted. Fewer places than the scale is fine.
    schema = {"columns": [{"source": "ID", "name": "id", "type": "bigint"},
                          {"source": "Q01", "name": "amount", "type": "decimal(18,2)"},
                          {"source": "Q02", "name": "units", "type": "decimal(5,0)"}]}
    csv_text = ('ID,Q01,Q02\r\n"1","12.50","7"\r\n"2","12.555","7.0"\r\n'
                '"3","1e2","-3"\r\n"4","-0.5","123456"\r\n"5","7","0"\r\n')

    stats, rows, _ = run_table(tmp_path, csv_text, schema)

    assert [(r[0], None if r[1] is None else str(r[1]), r[2]) for r in rows] == [
        (1, "12.50", 7), (2, None, None), (3, None, -3), (4, "-0.50", None), (5, "7.00", 0),
    ]
    # 12.555 and 1e2 in amount; 7.0 (decimal places on a scale of 0) and
    # 123456 (too big for 5 digits) in units.
    assert stats["cast_failures"] == {"amount": 2, "units": 2}


def test_dropped_column_is_left_out_and_missing_column_is_empty(tmp_path):
    stats, rows, types = run_table(tmp_path, SHIPMENTS_CSV, SHIPMENTS)

    assert "Q50" not in types and "drop me" not in str(rows)
    assert all(row[-1] is None for row in rows)     # delivery_date, written empty
    assert stats["missing_columns"] == ["Q10"]
    assert stats["new_columns"] == ["Q99"]


def test_table_without_a_registry_file_is_carried_all_text(tmp_path):
    stats, rows, types = run_table(tmp_path, 'ID,Q01\r\n"7","  a "\r\n"8",""\r\n', None, "OBJ98")

    assert types == {"ID": "VARCHAR", "Q01": "VARCHAR"}
    assert rows == [("7", "  a "), ("8", None)]     # not trimmed, blank -> null
    assert stats["registry"] is False


def test_quoted_commas_quotes_and_line_breaks_survive(tmp_path):
    csv_text = 'ID,Q08\r\n"1","Petrov, Ivan"\r\n"2","say ""hi"""\r\n"3","line one\nline two"\r\n'
    schema = {"columns": [{"source": "ID", "name": "id", "type": "bigint"},
                          {"source": "Q08", "name": "note", "type": "string"}]}

    _, rows, _ = run_table(tmp_path, csv_text, schema)

    assert rows == [(1, "Petrov, Ivan"), (2, 'say "hi"'), (3, "line one\nline two")]


def test_row_with_the_wrong_number_of_values_fails_the_table_without_its_content(tmp_path):
    csv_text = 'ID,Q01\r\n"1","15.03.2026"\r\n"2","secret-value","extra"\r\n'

    with pytest.raises(TransformError) as raised:
        run_table(tmp_path, csv_text, SHIPMENTS)

    assert str(raised.value).startswith("OBJ520: DuckDB could not transform it (")
    assert "secret-value" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_header_only_table_gives_an_empty_parquet(tmp_path):
    stats, rows, types = run_table(tmp_path, "ID,Q01\r\n", SHIPMENTS)

    assert rows == [] and stats["rows"] == 0
    assert types["shipment_id"] == "BIGINT"


# --- one night, with a fake S3 ----------------------------------------------------


class FakePaginator:
    def __init__(self, objects):
        self.objects = objects

    def paginate(self, Bucket, Prefix):
        keys = [k.partition("/")[2] for k in self.objects if k.startswith(f"{Bucket}/{Prefix}")]
        yield {"Contents": [{"Key": k} for k in keys]} if keys else {}


class FakeS3Client:
    """`objects` maps "bucket/key" -> bytes. put_object stores what it gets."""

    def __init__(self, objects):
        self.objects = objects

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return FakePaginator(self.objects)

    def download_file(self, Bucket, Key, Filename):
        with open(Filename, "wb") as f:
            f.write(self.objects[f"{Bucket}/{Key}"])

    def put_object(self, Bucket, Key, Body):
        self.objects[f"{Bucket}/{Key}"] = Body.read()


def raw_object(text):
    return gzip.compress(text.encode("cp1251"))


def test_night_writes_one_parquet_per_table_and_cleans_up(tmp_path):
    s3 = FakeS3Client({
        "raw/dt=2026-03-02/OBJ520.csv.gz": raw_object(SHIPMENTS_CSV),
        "raw/dt=2026-03-02/OBJ98.csv.gz": raw_object("ID,Q01\r\n\"1\",\"ПРИЕМЧИК\"\r\n"),
        "raw/dt=2026-03-03/OBJ520.csv.gz": raw_object(SHIPMENTS_CSV),
    })
    work = tmp_path / "work"
    work.mkdir()

    result = transform_night(s3, "raw", "stage", "2026-03-02", {"OBJ520": SHIPMENTS}, str(work))

    assert sorted(result["tables"]) == ["OBJ520", "OBJ98"]
    assert result["rows"] == 4
    assert result["cast_failures"] == 2
    assert result["tables"]["OBJ520"]["file"] == "obj520/dt=2026-03-02/data.parquet"
    # The top-level field the state machine checks: only the changed table.
    assert result["changes"] == {
        "OBJ520": {"new_columns": ["Q99"], "missing_columns": ["Q10"],
                   "cast_failures": {"shipment_date": 1, "cost_total": 1}},
    }
    assert "stage/obj98/dt=2026-03-02/data.parquet" in s3.objects
    assert not any(k.startswith("stage/") and "2026-03-03" in k for k in s3.objects)
    assert [f for f in os.listdir(work) if f != "duckdb"] == []   # no temp files left

    parquet = tmp_path / "check.parquet"
    parquet.write_bytes(s3.objects["stage/obj98/dt=2026-03-02/data.parquet"])
    assert duckdb.sql(f"SELECT Q01 FROM read_parquet('{parquet}')").fetchone()[0] == "ПРИЕМЧИК"


def test_night_without_raw_files_stops(tmp_path):
    with pytest.raises(TransformError, match="no tables in raw for 2026-03-05"):
        transform_night(FakeS3Client({}), "raw", "stage", "2026-03-05", {}, str(tmp_path))


def test_bad_cp1251_byte_stops_the_night_naming_table_and_line(tmp_path):
    s3 = FakeS3Client({"raw/dt=2026-03-02/OBJ521.csv.gz": gzip.compress(b"ID,Q01\r\n1,a\x98b\r\n")})

    with pytest.raises(Exception, match=r"^OBJ521: line 2 has a byte that is not valid cp1251"):
        transform_night(s3, "raw", "stage", "2026-03-02", {}, str(tmp_path))

    assert not any(k.startswith("stage/") for k in s3.objects)


def test_a_night_that_matches_the_registry_has_no_changes(tmp_path):
    clean = {"source_table": "OBJ98", "columns": [{"source": "ID", "name": "id", "type": "bigint"}]}
    s3 = FakeS3Client({"raw/dt=2026-03-02/OBJ98.csv.gz": raw_object('ID\r\n"1"\r\n')})

    result = transform_night(s3, "raw", "stage", "2026-03-02", {"OBJ98": clean}, str(tmp_path))

    assert result["changes"] == {}


def test_summary_has_names_and_counts_only():
    result = {"tables": {"OBJ520": {"rows": 3, "new_columns": ["Q99"], "missing_columns": [],
                                    "cast_failures": {"cost_total": 1}}},
              "rows": 3, "cast_failures": 1}

    assert summary("2026-03-02", result) == (
        "2026-03-02: tables=1, rows=3, cast_failures=1, erased_rows=0, "
        "changes={'OBJ520': {'new_columns': ['Q99'], 'cast_failures': {'cost_total': 1}}}"
    )


def test_row_with_too_few_values_fails_the_table(tmp_path):
    with pytest.raises(TransformError, match=r"^OBJ520: DuckDB could not transform it"):
        run_table(tmp_path, 'ID,Q01\r\n"1","15.03.2026"\r\n"2"\r\n', SHIPMENTS)


def test_empty_file_fails_the_table(tmp_path):
    with pytest.raises(TransformError, match="OBJ520: the file has no header line"):
        run_table(tmp_path, "", SHIPMENTS)


def test_duplicate_header_names_fail_the_table(tmp_path):
    with pytest.raises(TransformError, match=r"OBJ520: duplicate columns in the header: \['Q01'\]"):
        run_table(tmp_path, 'ID,Q01,Q01\r\n"1","a","b"\r\n', SHIPMENTS)


# --- erasing a person (#148) ------------------------------------------------------
# Synthetic codes only. Contractor 11 and 12 are erased, 13 is not.

CONTRACTORS = {
    "source_table": "OBJ100",
    "columns": [
        {"source": "ID", "name": "contractor_id", "type": "bigint"},
        {"source": "Q02", "name": "name", "type": "string", "pii": True},
    ],
}
CONTRACTORS_CSV = 'ID,Q02\r\n"11","Farmer A"\r\n"12","Farmer B"\r\n"13","Farmer C"\r\n'

ORDERS = {
    "source_table": "OBJ410",
    "columns": [
        {"source": "ID", "name": "order_id", "type": "bigint"},
        {"source": "Q04", "name": "customer_id", "type": "bigint"},
        {"source": "Q05", "name": "contact_phone", "type": "string", "pii": True},
        {"source": "Q06", "name": "amount", "type": "decimal(18,2)"},
    ],
}
ORDERS_CSV = (
    'ID,Q04,Q05,Q06\r\n'
    '"1"," 11 ","0888","10.00"\r\n'
    '"2","13","0899","20.00"\r\n'
    '"3","","","30.00"\r\n'
    '"4","12","0877","40.00"\r\n'
)

# A table with no registry file: carried as text, columns emptied by name.
SETTLEMENT_CSV = 'ID,Q02,Q09,Q50\r\n"7","11","5.00","note A"\r\n"8","13","6.00","note C"\r\n'

ERASED = [11, 12]


def test_contractor_rows_on_the_list_are_left_out(tmp_path):
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    stats = transform_table(conn, "OBJ100", write(tmp_path, "in.csv", CONTRACTORS_CSV), CONTRACTORS, out,
                            {"ids": ERASED, "rule": {"drop_rows_by": "ID"}})
    rows = conn.execute(f"SELECT * FROM read_parquet('{out}')").fetchall()

    assert rows == [(13, "Farmer C")]
    assert stats["rows"] == 1
    assert stats["erased_rows"] == 2


def test_code_becomes_minus_one_and_pii_is_emptied_but_amounts_stay(tmp_path):
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    stats = transform_table(conn, "OBJ410", write(tmp_path, "in.csv", ORDERS_CSV), ORDERS, out,
                            {"ids": ERASED, "rule": {"code_columns": ["Q04"]}})
    rows = conn.execute(f"SELECT order_id, customer_id, contact_phone, CAST(amount AS VARCHAR) "
                        f"FROM read_parquet('{out}') ORDER BY 1").fetchall()

    assert rows == [
        (1, -1, None, "10.00"),     # erased: the padded " 11 " matches too
        (2, 13, "0899", "20.00"),   # not on the list: untouched
        (3, None, None, "30.00"),   # no code: kept as it is
        (4, -1, None, "40.00"),
    ]
    assert stats["erased_rows"] == 2
    # -1 is not a cast failure, and neither is the emptied phone.
    assert stats["cast_failures"] == {}


def test_table_without_a_registry_file_empties_the_listed_columns(tmp_path):
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    transform_table(conn, "OBJ3301", write(tmp_path, "in.csv", SETTLEMENT_CSV), None, out,
                    {"ids": ERASED, "rule": {"code_columns": ["Q02"], "empty": ["Q50"]}})
    rows = conn.execute(f"SELECT * FROM read_parquet('{out}') ORDER BY 1").fetchall()

    assert rows == [("7", "-1", "5.00", None), ("8", "13", "6.00", "note C")]


def test_an_empty_list_changes_nothing(tmp_path):
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    stats = transform_table(conn, "OBJ410", write(tmp_path, "in.csv", ORDERS_CSV), ORDERS, out,
                            {"ids": [], "rule": {"code_columns": ["Q04"]}})
    codes = [r[0] for r in conn.execute(f"SELECT customer_id FROM read_parquet('{out}') ORDER BY order_id").fetchall()]

    assert codes == [11, 13, None, 12]
    assert stats["erased_rows"] == 0


def test_a_listed_column_missing_from_the_header_fails_the_table(tmp_path):
    conn = connect(str(tmp_path))
    with pytest.raises(TransformError, match=r"OBJ410: a column on the erasure list is missing from the header: \['Q99'\]"):
        transform_table(conn, "OBJ410", write(tmp_path, "in.csv", ORDERS_CSV), ORDERS,
                        str(tmp_path / "out.parquet"), {"ids": ERASED, "rule": {"code_columns": ["Q99"]}})


def test_night_counts_erased_rows_and_never_names_the_ids(tmp_path):
    s3 = FakeS3Client({
        "raw/dt=2026-03-02/OBJ100.csv.gz": raw_object(CONTRACTORS_CSV),
        "raw/dt=2026-03-02/OBJ410.csv.gz": raw_object(ORDERS_CSV),
    })
    work = tmp_path / "work"
    work.mkdir()
    erasure = {"ids": ERASED, "tables": {"OBJ100": {"drop_rows_by": "ID"}, "OBJ410": {"code_columns": ["Q04"]}}}

    result = transform_night(s3, "raw", "stage", "2026-03-02",
                             {"OBJ100": CONTRACTORS, "OBJ410": ORDERS}, str(work), erasure=erasure)
    line = summary("2026-03-02", result)

    assert result["erased_rows"] == 4
    assert "erased_rows=4" in line
    assert "11" not in line and "12" not in line



def test_two_code_columns_are_erased_each_on_its_own(tmp_path):
    """OBJ1003 carries two contractors per row: only the erased one becomes -1,
    and `empty` is emptied when either was."""
    csv_text = ('ID,Q02,Q10,Q50\r\n'
                '"1","11","13","x"\r\n'     # Q02 erased
                '"2","13","12","y"\r\n'     # Q10 erased
                '"3","13","13","z"\r\n')    # neither
    conn = connect(str(tmp_path))
    out = str(tmp_path / "out.parquet")
    stats = transform_table(conn, "OBJ1003", write(tmp_path, "in.csv", csv_text), None, out,
                            {"ids": ERASED, "rule": {"code_columns": ["Q02", "Q10"], "empty": ["Q50"]}})
    rows = conn.execute(f"SELECT * FROM read_parquet('{out}') ORDER BY 1").fetchall()

    assert rows == [("1", "-1", "13", None), ("2", "13", "-1", None), ("3", "13", "13", "z")]
    assert stats["erased_rows"] == 2
