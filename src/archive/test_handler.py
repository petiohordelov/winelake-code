"""Tests for the archive handler -- no AWS and no real export needed.

The USERS1 test data looks like the real file: every value quoted, lines end
in CRLF. Every password is a known marker, so a test can prove it is gone.
"""

import gzip
import io
import os
import zipfile

import pytest

from handler import (
    ArchiveError,
    archive_night,
    columns_to_strip,
    raw_key,
    summary,
    records,
    split_fields,
    strip_columns,
    write_gzip,
)

MARKER = b"PASSWORD-MARKER-7f3a"


def lines_of(data: bytes) -> list[bytes]:
    """Split bytes into lines the way a binary file read does (endings kept)."""
    return list(io.BytesIO(data))


def run_strip(data: bytes, names: set[str]) -> tuple[list[str], bytes]:
    removed, out = strip_columns(lines_of(data), names)
    return removed, b"".join(out)


# --- the registry --------------------------------------------------------------


def test_columns_to_strip_reads_the_registry():
    schema = {
        "dropped": [
            {"source": "Q02", "reason": "password", "strip_from_raw": True},
            {"source": "Q81", "reason": "always blank"},
        ]
    }

    assert columns_to_strip(schema) == {"Q02"}


# --- splitting on bytes ----------------------------------------------------------


def test_comma_inside_quotes_does_not_split():
    assert split_fields(b'"1","Ivanov, Ivan","x"') == [b'"1"', b'"Ivanov, Ivan"', b'"x"']


def test_doubled_quote_stays_inside_the_value():
    # "He said ""hi""" is one value: He said "hi"
    assert split_fields(b'"1","He said ""hi""","x"') == [b'"1"', b'"He said ""hi"""', b'"x"']


def test_line_break_inside_quotes_stays_one_record():
    data = b'"1","line one\r\nline two","x"\r\n"2","b","y"\r\n'

    assert list(records(lines_of(data))) == [
        b'"1","line one\r\nline two","x"\r\n',
        b'"2","b","y"\r\n',
    ]


# --- removing the password -------------------------------------------------------

USERS1 = (
    b'"ID","Q01","Q02","Q04"\r\n'
    b'"101","ivan","' + MARKER + b'","Ivan Ivanov"\r\n'
    b'"102","maria","' + MARKER + b'","Petrova, Maria"\r\n'
    b'"105","george","' + MARKER + b'","He said ""hi"""\r\n'
)


def test_password_column_is_removed_and_everything_else_is_byte_for_byte():
    removed, out = run_strip(USERS1, {"Q02"})

    assert removed == ["Q02"]
    assert out == (
        b'"ID","Q01","Q04"\r\n'
        b'"101","ivan","Ivan Ivanov"\r\n'
        b'"102","maria","Petrova, Maria"\r\n'
        b'"105","george","He said ""hi"""\r\n'
    )


def test_password_marker_appears_nowhere_in_what_is_written(tmp_path):
    # The check the issue asks for: strip, gzip like the Lambda does, then
    # look for the marker in the gzip file itself and in its unzipped content.
    removed, out = strip_columns(lines_of(USERS1), {"Q02"})
    path = tmp_path / "USERS1.csv.gz"
    write_gzip(out, str(path))

    written = path.read_bytes()
    assert MARKER not in written
    assert MARKER not in gzip.decompress(written)
    assert MARKER not in repr(removed).encode()


def test_password_with_quotes_and_commas_inside_is_removed_whole():
    data = (
        b'"ID","Q01","Q02","Q04"\r\n'
        b'"101","ivan","pa""ss,' + MARKER + b'","Ivan"\r\n'
    )

    _, out = run_strip(data, {"Q02"})

    assert out == b'"ID","Q01","Q04"\r\n"101","ivan","Ivan"\r\n'


def test_position_comes_from_the_header_not_a_fixed_index():
    # The ERP moved Q02 to the last column.
    data = b'"ID","Q01","Q04","Q02"\r\n"101","ivan","Ivan","' + MARKER + b'"\r\n'

    _, out = run_strip(data, {"Q02"})

    assert out == b'"ID","Q01","Q04"\r\n"101","ivan","Ivan"\r\n'


def test_unquoted_header_like_the_sample_export():
    data = b'ID,Q01,Q02,Q04\r\n"101","ivan","' + MARKER + b'","Ivan"\r\n'

    removed, out = run_strip(data, {"Q02"})

    assert removed == ["Q02"]
    assert out == b'ID,Q01,Q04\r\n"101","ivan","Ivan"\r\n'


def test_table_without_columns_to_strip_is_copied_byte_for_byte():
    data = b'ID,Q15\r\n1,23340.24\r\n2,"a, b"\r\n'

    removed, out = run_strip(data, set())

    assert removed == []
    assert out == data


def test_row_with_wrong_number_of_values_stops_instead_of_guessing():
    data = b'"ID","Q01","Q02"\r\n"101","' + MARKER + b'"\r\n'
    _, out = strip_columns(lines_of(data), {"Q02"})

    try:
        b"".join(out)
        raised = None
    except ValueError as error:
        raised = str(error)

    assert raised == "row 1 has 2 values, the header has 3"
    assert MARKER.decode() not in raised


def test_nothing_to_strip_does_not_read_the_table_ahead():
    # Regression (PR review): the whole table used to be read into a list.
    # Only the header may be read before the caller asks for more.
    def source():
        yield b"ID,Q01\r\n"
        raise AssertionError("read past the header too early")

    removed, out = strip_columns(source(), {"Q02"})

    assert removed == []
    assert next(out) == b"ID,Q01\r\n"


# --- gzip ------------------------------------------------------------------------


def test_gzip_is_the_same_every_time_and_has_no_file_name(tmp_path):
    first = tmp_path / "tmpABC123-USERS1.csv"
    second = tmp_path / "other-name.csv"

    size = write_gzip([b"ID,Q01\r\n", b"1,a\r\n"], str(first))
    write_gzip([b"ID,Q01\r\n", b"1,a\r\n"], str(second))

    assert size == len(b"ID,Q01\r\n1,a\r\n")
    assert first.read_bytes() == second.read_bytes()  # same input, same bytes
    assert b"tmpABC123" not in first.read_bytes()  # no temp name in the header
    assert gzip.decompress(first.read_bytes()) == b"ID,Q01\r\n1,a\r\n"


# --- one night: landing -> raw, with a fake S3 client ------------------------------

REGISTRY = {
    "USERS1": {"dropped": [{"source": "Q02", "reason": "password", "strip_from_raw": True}]},
    "OBJ520": {"columns": []},
}
OBJ520 = b"ID,Q01\r\n1,a\r\n2,b\r\n"
EXPORT_KEY = "landing/incoming/dt=2026-03-02/export.zip"


class FakeS3Client:
    """`objects` maps "bucket/key" -> bytes. put_object stores what it gets,
    so a test can read back exactly what would land in raw. `fail_on` makes
    put_object raise for keys that contain that text."""

    def __init__(self, objects: dict[str, bytes], fail_on: str | None = None):
        self.objects = objects
        self.fail_on = fail_on
        self.downloaded = []

    def list_objects_v2(self, Bucket: str, Prefix: str):
        matches = [
            {"Key": key}
            for full_key in self.objects
            for bucket, _, key in [full_key.partition("/")]
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": matches} if matches else {}

    def download_file(self, Bucket: str, Key: str, Filename: str, ExtraArgs=None):
        self.downloaded.append(Key)
        self.versions = getattr(self, "versions", []) + [(ExtraArgs or {}).get("VersionId")]
        with open(Filename, "wb") as f:
            f.write(self.objects[f"{Bucket}/{Key}"])

    def put_object(self, Bucket: str, Key: str, Body):
        if self.fail_on and self.fail_on in Key:
            raise ConnectionError("upload failed")
        self.objects[f"{Bucket}/{Key}"] = Body.read()


def zip_bytes(tmp_path, files: dict[str, bytes]) -> bytes:
    path = tmp_path / "source.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path.read_bytes()


def run_night(tmp_path, s3, registry=REGISTRY):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    result = archive_night(s3, "landing", "raw", "2026-03-02", registry, tmp_dir=str(work))
    return result, work


def test_raw_key_uses_the_date_and_table():
    assert raw_key("2026-03-02", "USERS1") == "dt=2026-03-02/USERS1.csv.gz"


def test_strange_date_is_rejected():
    with pytest.raises(ValueError):
        raw_key("../secret", "USERS1")


def test_night_writes_every_csv_and_strips_the_password(tmp_path):
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": USERS1, "OBJ520.csv": OBJ520})})

    result, work = run_night(tmp_path, s3)

    assert sorted(result["written"]) == ["OBJ520", "USERS1"]
    assert result["stripped"] == {"USERS1": ["Q02"]}
    users = gzip.decompress(s3.objects["raw/dt=2026-03-02/USERS1.csv.gz"])
    assert MARKER not in users
    assert gzip.decompress(s3.objects["raw/dt=2026-03-02/OBJ520.csv.gz"]) == OBJ520
    assert os.listdir(work) == []  # zip and temp files are gone


def test_table_with_nothing_to_strip_is_copied_byte_for_byte(tmp_path):
    # Not even parsed: an unbalanced quote or odd line endings stay as they are.
    odd = b'ID,Q01\r\n1,"open quote\n2,b\r\n'
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"OBJ2603.csv": odd})})

    result, _ = run_night(tmp_path, s3)

    assert gzip.decompress(s3.objects["raw/dt=2026-03-02/OBJ2603.csv.gz"]) == odd
    assert result["written"]["OBJ2603"] == len(odd)


def test_table_without_a_schema_is_still_archived(tmp_path):
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"Q98.csv": OBJ520})})

    run_night(tmp_path, s3)

    assert gzip.decompress(s3.objects["raw/dt=2026-03-02/Q98.csv.gz"]) == OBJ520


def test_failed_upload_stops_the_night_and_cleans_up(tmp_path):
    s3 = FakeS3Client(
        {EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": USERS1, "OBJ520.csv": OBJ520, "OBJ521.csv": OBJ520})},
        fail_on="OBJ520",
    )
    work = tmp_path / "work"
    work.mkdir()

    with pytest.raises(ArchiveError, match=r"^OBJ520: not written \(ConnectionError\)$"):
        archive_night(s3, "landing", "raw", "2026-03-02", REGISTRY, tmp_dir=str(work))

    assert "raw/dt=2026-03-02/USERS1.csv.gz" in s3.objects  # before the failure
    assert "raw/dt=2026-03-02/OBJ521.csv.gz" not in s3.objects  # after it: never tried
    assert os.listdir(work) == []


def test_aws_error_shows_its_code_but_not_its_message(tmp_path):
    class AccessDenied(Exception):
        response = {"Error": {"Code": "AccessDenied", "Message": "secret detail"}}

    class DeniedS3(FakeS3Client):
        def put_object(self, Bucket, Key, Body):
            raise AccessDenied("secret detail")

    s3 = DeniedS3({EXPORT_KEY: zip_bytes(tmp_path, {"OBJ520.csv": OBJ520})})

    with pytest.raises(ArchiveError) as raised:
        run_night(tmp_path, s3)

    assert str(raised.value) == "OBJ520: not written (AccessDenied AccessDenied)"
    assert "secret detail" not in str(raised.value)
    assert raised.value.__cause__ is None  # the original error is not attached


def test_bad_users1_row_stops_without_the_password_anywhere(tmp_path):
    bad = USERS1 + b'"106","x","' + MARKER + b'"\r\n'  # one value too few
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": bad})})

    with pytest.raises(ArchiveError) as raised:
        run_night(tmp_path, s3)

    assert str(raised.value) == "USERS1: not written (ValueError)"
    assert "raw/dt=2026-03-02/USERS1.csv.gz" not in s3.objects
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None or MARKER.decode() not in str(raised.value.__context__)


def test_password_column_missing_from_the_header_stops(tmp_path):
    renamed = USERS1.replace(b'"Q02"', b'"Q02X"', 1)
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": renamed})})

    with pytest.raises(ArchiveError, match="^USERS1: column to strip not found in the header$"):
        run_night(tmp_path, s3)

    assert "raw/dt=2026-03-02/USERS1.csv.gz" not in s3.objects  # nothing written


def test_registry_without_any_strip_mark_refuses_to_run(tmp_path):
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": USERS1})})

    with pytest.raises(ArchiveError, match="refusing to run"):
        run_night(tmp_path, s3, registry={"USERS1": {"dropped": []}})

    assert not any(key.startswith("raw/") for key in s3.objects)


def test_damaged_zip_writes_nothing(tmp_path):
    s3 = FakeS3Client({EXPORT_KEY: b"this is not a zip"})
    work = tmp_path / "work"
    work.mkdir()

    with pytest.raises(ArchiveError, match="not a valid zip"):
        archive_night(s3, "landing", "raw", "2026-03-02", REGISTRY, tmp_dir=str(work))

    assert not any(key.startswith("raw/") for key in s3.objects)
    assert os.listdir(work) == []


def test_missing_export_stops_without_downloading(tmp_path):
    s3 = FakeS3Client({})

    with pytest.raises(ArchiveError, match="export.zip not found for 2026-03-02"):
        run_night(tmp_path, s3)

    assert s3.downloaded == []


def test_running_twice_gives_the_same_bytes(tmp_path):
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": USERS1})})

    run_night(tmp_path, s3)
    first = s3.objects["raw/dt=2026-03-02/USERS1.csv.gz"]
    run_night(tmp_path, s3)

    assert s3.objects["raw/dt=2026-03-02/USERS1.csv.gz"] == first


def test_summary_has_names_and_counts_only():
    line = summary("2026-03-02", {"written": {"USERS1": 10}, "bytes": 10, "stripped": {"USERS1": ["Q02"]}})

    assert line == "2026-03-02: written=1, bytes=10, stripped={'USERS1': ['Q02']}"


def test_archive_reads_the_version_validate_checked(tmp_path):
    # #120: a newer upload of the same date may already be the current one;
    # archive must read the version that was scanned and validated.
    s3 = FakeS3Client({EXPORT_KEY: zip_bytes(tmp_path, {"USERS1.csv": USERS1, "OBJ520.csv": OBJ520})})
    work = tmp_path / "work"
    work.mkdir()

    archive_night(s3, "landing", "raw", "2026-03-02", REGISTRY, tmp_dir=str(work), version_id="v-checked")

    assert s3.versions == ["v-checked"]
