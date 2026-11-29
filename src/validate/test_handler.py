"""Tests for the validate handler -- no AWS access and no real export needed.

Each test builds a tiny zip in pytest's tmp_path (a temporary folder that
pytest creates and deletes), so the tests never touch tools/sample_data.
"""

import os
import zipfile

import pytest

from handler import (
    check_night,
    check_zip,
    compare_header,
    count_rows,
    export_key,
    inspect_export,
    summary,
)


def make_zip(path, files: dict[str, str], compression=zipfile.ZIP_DEFLATED):
    """Write a zip with the given {file name: text content}."""
    with zipfile.ZipFile(path, "w", compression) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def test_good_zip_has_no_failures(tmp_path):
    path = make_zip(tmp_path / "export.zip", {"OBJ100.csv": "ID,Q02\n1,a\n"})

    assert check_zip(str(path)) == []


def test_file_that_is_not_a_zip_fails(tmp_path):
    path = tmp_path / "export.zip"
    path.write_text("this is not a zip")

    errors = check_zip(str(path))

    assert len(errors) == 1
    assert errors[0].startswith("export.zip does not open")


def test_damaged_file_inside_the_zip_fails_its_integrity_test(tmp_path):
    # Stored (not compressed), so the CSV text is visible in the zip's bytes.
    path = make_zip(
        tmp_path / "export.zip",
        {"OBJ100.csv": "ID,Q02\n1,hello\n"},
        compression=zipfile.ZIP_STORED,
    )
    # Change one byte of the CSV inside the zip, like a broken upload.
    # The zip still opens, but the checksum no longer matches.
    data = path.read_bytes()
    data = data.replace(b"hello", b"jello", 1)
    path.write_bytes(data)

    assert check_zip(str(path)) == ["export.zip failed its integrity test at OBJ100.csv"]


# A small registry entry, the same shape as schemas/*.yml after loading.
SCHEMA = {
    "source_table": "OBJ999",
    "columns": [{"source": "ID"}, {"source": "Q01"}],
    "dropped": [{"source": "Q02"}],
    "unknown": [{"source": "Q03"}],
}


def test_header_that_matches_the_registry_has_no_differences():
    assert compare_header(["ID", "Q01", "Q02", "Q03"], SCHEMA) == ([], [])


def test_missing_and_new_columns_are_listed():
    # Q02 (a dropped column) is gone, Q77 is new.
    missing, new = compare_header(["ID", "Q01", "Q03", "Q77"], SCHEMA)

    assert missing == ["Q02"]
    assert new == ["Q77"]


def test_spaces_around_column_names_are_ignored():
    assert compare_header([" ID", "Q01 ", "Q02", "Q03"], SCHEMA) == ([], [])


# count_rows reads any list of lines, so the tests can use plain lists.
# Values with a comma inside are quoted, like the real export does.


def test_good_file_counts_its_rows():
    lines = ['ID,Q02\r\n', '1,"Ivanov, Petar"\r\n', '2,"Firm Ltd"\r\n']

    assert count_rows(lines, "OBJ100") == (2, [])


def test_header_only_file_fails():
    assert count_rows(["ID,Q02\r\n"], "OBJ521") == (
        0,
        ["OBJ521: file has only a header, no rows"],
    )


def test_empty_file_fails():
    assert count_rows([], "OBJ521") == (0, ["OBJ521: file is empty"])


def test_row_with_too_few_values_fails():
    lines = ["ID,Q01,Q02\r\n", "1,a,b\r\n", "2,a\r\n"]

    assert count_rows(lines, "OBJ520") == (
        2,
        ["OBJ520: row 2 has 2 values, the header has 3 (file is truncated or broken)"],
    )


def test_file_cut_inside_a_quoted_value_fails():
    lines = ["ID,Q02\r\n", '1,"Ivanov, Petar"\r\n', '2,"Iva']

    assert count_rows(lines, "OBJ520") == (
        1,
        ["OBJ520: row 2 cannot be read (file is truncated or broken)"],
    )


def test_last_line_without_line_break_fails():
    # Every row has the right number of values, but the last value was cut.
    lines = ["ID,Q15\r\n", "1,23340.24\r\n", "2,1812"]

    assert count_rows(lines, "OBJ520") == (
        2,
        ["OBJ520: last line has no line break (file is truncated)"],
    )


def test_rows_are_never_quoted_in_messages():
    # Personal data must not reach the logs: the message has no row content.
    lines = ["ID,Q02\r\n", "1,Secret Name,extra\r\n"]

    rows, failures = count_rows(lines, "OBJ100")

    assert "Secret Name" not in failures[0]


# inspect_export: a tiny registry with two tables, and zips built per test.
REGISTRY = {
    "OBJ100": {"columns": [{"source": "ID"}, {"source": "Q02"}]},
    "OBJ520": {"columns": [{"source": "ID"}, {"source": "Q15"}]},
}
GOOD_FILES = {
    "OBJ100.csv": "ID,Q02\r\n1,Firm Ltd\r\n",
    "OBJ520.csv": "ID,Q15\r\n1,100.50\r\n2,200.00\r\n",
}


def test_good_export_is_ok(tmp_path):
    path = make_zip(tmp_path / "export.zip", GOOD_FILES)

    assert inspect_export(str(path), REGISTRY) == {
        "ok": True,
        "rows": {"OBJ100": 1, "OBJ520": 2},
        "failures": [],
        "new_columns": {},
        "missing_columns": {},
        "new_tables": [],
        "empty_tables": [],
    }


def test_broken_zip_stops_at_once(tmp_path):
    path = tmp_path / "export.zip"
    path.write_text("not a zip")

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is False
    assert result["rows"] == {}
    assert result["failures"][0].startswith("export.zip does not open")


def test_missing_table_fails(tmp_path):
    path = make_zip(tmp_path / "export.zip", {"OBJ100.csv": GOOD_FILES["OBJ100.csv"]})

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is False
    assert result["failures"] == ["OBJ520: file is missing"]


def test_header_only_and_cut_files_fail(tmp_path):
    files = {
        "OBJ100.csv": "ID,Q02\r\n",
        "OBJ520.csv": 'ID,Q15\r\n1,100.50\r\n2,"20',
    }
    path = make_zip(tmp_path / "export.zip", files)

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is False
    assert result["failures"] == [
        "OBJ100: file has only a header, no rows",
        "OBJ520: row 2 cannot be read (file is truncated or broken)",
    ]


def test_new_and_missing_columns_and_new_tables_do_not_fail(tmp_path):
    files = {
        "OBJ100.csv": "ID,Q02,Q77\r\n1,Firm Ltd,x\r\n",  # Q77 is new
        "OBJ520.csv": "ID\r\n1\r\n",  # Q15 is missing
        "OBJ09.csv": "ID,Q01\r\n501,501\r\n",  # no registry file
    }
    path = make_zip(tmp_path / "export.zip", files)

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is True
    assert result["failures"] == []
    assert result["new_columns"] == {"OBJ100": ["Q77"]}
    assert result["missing_columns"] == {"OBJ520": ["Q15"]}
    assert result["new_tables"] == ["OBJ09"]
    assert result["rows"] == {"OBJ09": 1, "OBJ100": 1, "OBJ520": 1}


# check_night: a fake S3 client instead of boto3, like the watchdog tests.


class FakeS3Client:
    """`objects` maps "bucket/key" -> the bytes of the object.

    list_objects_v2 answers like the real API (no Contents when nothing
    matches). download_file records what was downloaded, so a test can check
    that a missing export is never downloaded.
    """

    def __init__(self, objects: dict[str, bytes], scan: str | None = "NO_THREATS_FOUND"):
        self.objects = objects
        self.scan = scan            # the current version's GuardDuty tag, None = no tag
        self.downloaded = []
        self.versions = []          # the VersionId of each download, None = current

    def get_object_tagging(self, Bucket: str, Key: str):
        tags = [{"Key": "GuardDutyMalwareScanStatus", "Value": self.scan}] if self.scan else []
        return {"VersionId": "v-current", "TagSet": tags}

    def list_objects_v2(self, Bucket: str, Prefix: str):
        matches = [
            {"Key": key, "Size": len(data)}
            for full_key, data in self.objects.items()
            for bucket, _, key in [full_key.partition("/")]
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": matches} if matches else {}

    def download_file(self, Bucket: str, Key: str, Filename: str, ExtraArgs=None):
        self.downloaded.append(Key)
        self.versions.append((ExtraArgs or {}).get("VersionId"))
        with open(Filename, "wb") as f:
            f.write(self.objects[f"{Bucket}/{Key}"])


def test_export_key_uses_the_date():
    assert export_key("2026-03-04") == "incoming/dt=2026-03-04/export.zip"


def test_strange_date_is_rejected():
    with pytest.raises(ValueError):
        export_key("../secret")


def test_check_night_downloads_checks_and_deletes(tmp_path):
    zip_bytes = make_zip(tmp_path / "source.zip", GOOD_FILES).read_bytes()
    s3 = FakeS3Client({"landing/incoming/dt=2026-03-02/export.zip": zip_bytes})
    work = tmp_path / "work"
    work.mkdir()

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(work))

    assert result["ok"] is True
    assert os.listdir(work) == []  # the zip was deleted


def test_missing_export_is_a_normal_not_ok_result(tmp_path):
    s3 = FakeS3Client({})

    result = check_night(s3, "landing", "2026-03-05", REGISTRY, tmp_dir=str(tmp_path))

    assert result["ok"] is False
    assert result["failures"] == ["export.zip not found for 2026-03-05"]
    assert s3.downloaded == []  # never tried to download


def test_a_different_file_with_the_same_start_is_not_the_export(tmp_path):
    # A half-uploaded "export.zip.part" must not count as the export.
    s3 = FakeS3Client({"landing/incoming/dt=2026-03-05/export.zip.part": b"x"})

    result = check_night(s3, "landing", "2026-03-05", REGISTRY, tmp_dir=str(tmp_path))

    assert result["failures"] == ["export.zip not found for 2026-03-05"]
    assert s3.downloaded == []


def test_zip_is_deleted_even_when_the_check_crashes(tmp_path):
    zip_bytes = make_zip(tmp_path / "source.zip", GOOD_FILES).read_bytes()
    s3 = FakeS3Client({"landing/incoming/dt=2026-03-02/export.zip": zip_bytes})
    work = tmp_path / "work"
    work.mkdir()

    with pytest.raises(TypeError):
        check_night(s3, "landing", "2026-03-02", None, tmp_dir=str(work))  # broken registry

    assert os.listdir(work) == []


def test_summary_has_names_and_counts_only():
    result = {
        "ok": False,
        "rows": {"OBJ520": 399},
        "failures": ["OBJ520: row 400 cannot be read (file is truncated or broken)"],
        "new_columns": {},
        "missing_columns": {},
        "new_tables": ["OBJ09"],
        "empty_tables": ["OBJ02"],
    }

    assert summary("2026-03-04", result) == (
        "2026-03-04: ok=False, tables=1, "
        "failures=['OBJ520: row 400 cannot be read (file is truncated or broken)'], "
        "new_columns={}, missing_columns={}, new_tables=1, empty_tables=1"
    )


def test_header_only_is_allowed_when_asked():
    assert count_rows(["ID,Q02\r\n"], "OBJ02", allow_empty=True) == (0, [])


def test_header_only_table_without_registry_file_is_only_listed(tmp_path):
    files = dict(GOOD_FILES)
    files["OBJ02.csv"] = "ID,Q01\r\n"  # unused ERP table, empty every night
    path = make_zip(tmp_path / "export.zip", files)

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is True
    assert result["failures"] == []
    assert result["empty_tables"] == ["OBJ02"]
    assert result["new_tables"] == ["OBJ02"]


def test_cut_file_without_registry_file_still_fails(tmp_path):
    files = dict(GOOD_FILES)
    files["OBJ02.csv"] = 'ID,Q01\r\n1,"cut'
    path = make_zip(tmp_path / "export.zip", files)

    result = inspect_export(str(path), REGISTRY)

    assert result["ok"] is False
    assert result["failures"] == ["OBJ02: row 1 cannot be read (file is truncated or broken)"]



# --- the erasure columns (#148) -------------------------------------------------

ERASURE = {
    "OBJ100": {"drop_rows_by": "ID"},
    "OBJ3301": {"code_columns": ["Q02"], "empty": ["Q50"]},   # no registry file
    "OBJ999": {"code_columns": ["Q01"]},                      # not in this export
}


def test_erasure_columns_that_are_there_pass(tmp_path):
    files = dict(GOOD_FILES, **{"OBJ3301.csv": "ID,Q02,Q50\r\n1,13,x\r\n"})
    result = inspect_export(str(make_zip(tmp_path / "export.zip", files)), REGISTRY, ERASURE)

    assert result["ok"] is True
    assert result["failures"] == []


def test_a_missing_erasure_column_fails_the_export(tmp_path):
    # Q02 renamed in the ERP: the person could no longer be erased there.
    files = dict(GOOD_FILES, **{"OBJ3301.csv": "ID,Q02X,Q50\r\n1,13,x\r\n"})
    result = inspect_export(str(make_zip(tmp_path / "export.zip", files)), REGISTRY, ERASURE)

    assert result["ok"] is False
    assert result["failures"] == [
        "OBJ3301: ['Q02'] on the erasure list (schemas/erasure/columns.yml) is missing from the header"
    ]



# --- the malware scan (#120) ------------------------------------------------------

def _night(tmp_path, scan_tag="NO_THREATS_FOUND"):
    zip_bytes = make_zip(tmp_path / "source.zip", GOOD_FILES).read_bytes()
    return FakeS3Client({"landing/incoming/dt=2026-03-02/export.zip": zip_bytes}, scan=scan_tag)


def test_a_clean_scan_result_reads_exactly_the_scanned_version(tmp_path):
    s3 = _night(tmp_path, scan_tag=None)   # the tag's value is not looked at on a scan-started run

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path),
                         scan={"status": "NO_THREATS_FOUND", "reasons": None}, version_id="v-current")

    assert result["ok"] is True
    assert s3.versions == ["v-current"]       # downloaded by VersionId, not "whatever is current"
    assert result["version_id"] == "v-current"
    assert "superseded" not in result


def test_a_scanned_version_that_is_no_longer_current_stops_quietly(tmp_path):
    # #71: the last upload wins. A newer upload of the date gets its own scan
    # and its own run; this one must not load the older zip, and must not
    # send a failure mail (no failures).
    s3 = _night(tmp_path)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path),
                         scan={"status": "NO_THREATS_FOUND", "reasons": None}, version_id="v-older")

    assert result["ok"] is False
    assert result["superseded"] is True
    assert result["failures"] == []
    assert s3.downloaded == []
    assert summary("2026-03-02", result) == "2026-03-02: superseded by a newer upload, stopped without loading"


def test_a_threat_in_an_older_upload_still_fails_with_its_status(tmp_path):
    # Superseded or not, a threat is reported.
    s3 = _night(tmp_path)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path),
                         scan={"status": "THREATS_FOUND", "reasons": None}, version_id="v-older")

    assert result["failures"] == ["malware scan: THREATS_FOUND, export.zip not opened"]
    assert "superseded" not in result


@pytest.mark.parametrize("status, reasons, expected", [
    ("THREATS_FOUND", None, "malware scan: THREATS_FOUND, export.zip not opened"),
    ("UNSUPPORTED", ["PASSWORD_PROTECTED"], "malware scan: UNSUPPORTED (PASSWORD_PROTECTED), export.zip not opened"),
    ("ACCESS_DENIED", ["SSE_C_ENCRYPTED_OBJECT"], "malware scan: ACCESS_DENIED (SSE_C_ENCRYPTED_OBJECT), export.zip not opened"),
    ("FAILED", None, "malware scan: FAILED, export.zip not opened"),
])
def test_any_other_scan_result_fails_without_opening_the_zip(tmp_path, status, reasons, expected):
    s3 = _night(tmp_path)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path),
                         scan={"status": status, "reasons": reasons}, version_id="v1")

    assert result["ok"] is False
    assert result["failures"] == [expected]
    assert s3.downloaded == []


def test_a_clean_result_without_a_version_is_not_trusted(tmp_path):
    s3 = _night(tmp_path)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path),
                         scan={"status": "NO_THREATS_FOUND"}, version_id=None)

    assert result["ok"] is False
    assert s3.downloaded == []


def test_a_run_by_hand_reads_the_tagged_current_version(tmp_path):
    s3 = _night(tmp_path)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path))

    assert result["ok"] is True
    assert s3.versions == ["v-current"]
    assert result["version_id"] == "v-current"


@pytest.mark.parametrize("tag", [None, "THREATS_FOUND", "UNSUPPORTED"])
def test_a_run_by_hand_without_a_clean_tag_fails_without_opening_the_zip(tmp_path, tag):
    s3 = _night(tmp_path, scan_tag=tag)

    result = check_night(s3, "landing", "2026-03-02", REGISTRY, tmp_dir=str(tmp_path))

    assert result["ok"] is False
    assert result["failures"][0].startswith("malware scan: ")
    assert s3.downloaded == []
    if tag is None:
        assert "upload it again" in result["failures"][0]
