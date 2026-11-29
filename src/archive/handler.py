"""Archive Lambda: copies one night's CSVs from the zip in landing to raw.

See the archive issue. Every file is copied byte for byte and gzipped, except
the columns the registry marks `strip_from_raw: true` (the USERS1 password),
which are cut out while reading, before anything is written anywhere.
Logs table names and counts only -- never contents.
"""

from __future__ import annotations

import gzip
import itertools
import json
import os
import re
import shutil
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

# Level 6, not the default 9: on the real export it takes about half the
# time for about 7% bigger files (PR review).
GZIP_LEVEL = 6

QUOTE = ord('"')
COMMA = ord(",")


def columns_to_strip(schema: dict) -> set[str]:
    """The source columns of one table that must never reach raw."""
    return {
        entry["source"]
        for entry in schema.get("dropped") or []
        if entry.get("strip_from_raw") is True
    }


def records(lines: Iterable[bytes]) -> Iterator[bytes]:
    """Join raw lines into CSV records, each with its own line ending.

    A quoted value may contain a line break, so one record can span several
    lines. A record is complete when it has an even number of quote bytes:
    an escaped quote ("") adds two, so it never changes the count's parity.
    """
    pending = b""
    for line in lines:
        pending += line
        if pending.count(b'"') % 2 == 0:
            yield pending
            pending = b""
    if pending:
        yield pending  # a cut last record; validate rejects such files first


def split_ending(record: bytes) -> tuple[bytes, bytes]:
    """b'a,b\\r\\n' -> (b'a,b', b'\\r\\n'). The ending is kept exactly."""
    if record.endswith(b"\r\n"):
        return record[:-2], b"\r\n"
    if record.endswith(b"\n"):
        return record[:-1], b"\n"
    return record, b""


def split_fields(body: bytes) -> list[bytes]:
    """Split one record (without its line ending) into fields, on bytes.

    Each field is returned exactly as written, quotes included, so joining
    them with commas gives back the same bytes. A comma inside quotes does not
    split. A doubled quote ("") inside a quoted value flips the quote state
    twice, so the value goes on.
    """
    fields = []
    start = 0
    in_quotes = False
    for i, byte in enumerate(body):
        if byte == QUOTE:
            in_quotes = not in_quotes
        elif byte == COMMA and not in_quotes:
            fields.append(body[start:i])
            start = i + 1
    fields.append(body[start:])
    return fields


def header_name(field: bytes) -> str:
    """b'"Q02"' or b'Q02' -> 'Q02' (cp1251 is ASCII for column names)."""
    return field.strip().strip(b'"').decode("cp1251")


def strip_columns(lines: Iterable[bytes], names: set[str]) -> tuple[list[str], Iterator[bytes]]:
    """Remove the named columns from a CSV, keeping every other byte as it was.

    The positions come from the header row of THIS file, so a column that
    moves in the export is still found. Returns (removed column names, the
    new records). The removed values are dropped here, while reading, so they
    are never written anywhere.
    """
    source = records(lines)
    header = next(source, None)
    if header is None:
        return [], iter(())

    body, ending = split_ending(header)
    header_fields = split_fields(body)
    positions = [i for i, f in enumerate(header_fields) if header_name(f) in names]
    removed = [header_name(header_fields[i]) for i in positions]

    if not positions:
        # Nothing to strip here: hand the records on one by one. (A list
        # would hold the whole table in memory.)
        return [], itertools.chain([header], source)

    def keep(fields: list[bytes]) -> list[bytes]:
        return [f for i, f in enumerate(fields) if i not in positions]

    def rewritten() -> Iterator[bytes]:
        yield b",".join(keep(header_fields)) + ending
        for number, record in enumerate(source, start=1):
            body, ending_ = split_ending(record)
            fields = split_fields(body)
            if len(fields) != len(header_fields):
                # Never guess which field is the password: stop instead.
                raise ValueError(
                    f"row {number} has {len(fields)} values, the header has {len(header_fields)}"
                )
            yield b",".join(keep(fields)) + ending_

    return removed, rewritten()


def open_gzip(raw_file):
    """A gzip writer that gives the same bytes for the same input:
    mtime=0 and filename="" keep the time and the temp file's name out of
    the gzip header."""
    return gzip.GzipFile(filename="", mode="wb", fileobj=raw_file, mtime=0, compresslevel=GZIP_LEVEL)


def write_gzip(chunks: Iterable[bytes], path: str) -> int:
    """Gzip the chunks into `path` and return how many bytes went in.
    Used for tables with a column to strip (USERS1)."""
    size = 0
    with open(path, "wb") as raw_file, open_gzip(raw_file) as gz:
        for chunk in chunks:
            gz.write(chunk)
            size += len(chunk)
    return size


def copy_gzip(source, path: str) -> None:
    """Gzip a file object into `path` as it is, a block at a time, without
    looking at the CSV at all. Used for every table with nothing to strip."""
    with open(path, "wb") as raw_file, open_gzip(raw_file) as gz:
        shutil.copyfileobj(source, gz, 1024 * 1024)


# --- one night: zip in landing -> gzipped CSVs in raw ----------------------------

DATE_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def check_date(date: str) -> str:
    """The date must look exactly like YYYY-MM-DD, so a strange input can never
    point the Lambda at another object (same rule as validate)."""
    if not isinstance(date, str) or not DATE_FORMAT.match(date):
        raise ValueError(f"date must be YYYY-MM-DD, got {date!r}")
    return date


def export_key(date: str) -> str:
    """'2026-03-04' -> 'incoming/dt=2026-03-04/export.zip' in landing."""
    return f"incoming/dt={check_date(date)}/export.zip"


def raw_key(date: str, table: str) -> str:
    """('2026-03-04', 'USERS1') -> 'dt=2026-03-04/USERS1.csv.gz' in raw."""
    return f"dt={check_date(date)}/{table}.csv.gz"


def table_name(file_name: str) -> str:
    """'OBJ520.csv' or 'export/OBJ520.csv' -> 'OBJ520'."""
    return file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]


class ArchiveError(Exception):
    """The night cannot be archived. The Lambda crashes on purpose, so the
    state machine stops (and may retry) without having to read a result.
    Messages hold table names and error names only, never data."""


def error_name(error: Exception) -> str:
    """ConnectionError -> 'ConnectionError'; an AWS error -> its code too,
    e.g. 'ClientError AccessDenied'. Never the message: it could quote data."""
    code = getattr(error, "response", {}).get("Error", {}).get("Code")
    return f"{type(error).__name__} {code}" if code else type(error).__name__


def archive_table(zf: zipfile.ZipFile, name: str, strip: set[str], s3_client,
                  raw_bucket: str, date: str, tmp_dir: str) -> tuple[int, list[str]]:
    """Strip, gzip and upload one CSV. Returns (bytes in, removed column names).

    The gzip goes to a temp file first, then ONE put_object call (not a
    multipart upload, which would need kms:Decrypt on raw). put_object is all
    or nothing, so a failure never leaves half a file in raw. The temp file
    is always deleted.
    """
    table = table_name(name)
    gz_path = os.path.join(tmp_dir, f"{table}.csv.gz")
    try:
        with zf.open(name) as csv_file:
            if not strip:
                # Nothing to strip: copy the bytes straight, no CSV parsing.
                copy_gzip(csv_file, gz_path)
                size, removed = zf.getinfo(name).file_size, []
            else:
                removed, chunks = strip_columns(csv_file, strip)
                if not removed:
                    # The header has no column to strip: it may have a new
                    # name, and then the password would be copied. Stop
                    # before writing.
                    raise ArchiveError(f"{table}: column to strip not found in the header")
                size = write_gzip(chunks, gz_path)
        with open(gz_path, "rb") as body:
            s3_client.put_object(Bucket=raw_bucket, Key=raw_key(date, table), Body=body)
        return size, removed
    finally:
        if os.path.exists(gz_path):
            os.remove(gz_path)


def archive_export(zip_path: str, registry: dict[str, dict], s3_client,
                   raw_bucket: str, date: str, tmp_dir: str = "/tmp") -> dict:
    """Copy every CSV in the zip to raw, and stop at the first table that fails.

    Tables written before the failure stay in raw; a rerun overwrites them
    with the same bytes, so running the night again is always safe.
    """
    if not any(columns_to_strip(schema) for schema in registry.values()):
        # Without this mark the password would be copied as is.
        raise ArchiveError("registry marks no column strip_from_raw, refusing to run")

    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise ArchiveError("export.zip is not a valid zip file") from None

    with zf:
        broken = zf.testzip()
        if broken is not None:
            raise ArchiveError(f"{table_name(broken)}: damaged inside the zip")

        result = {"written": {}, "bytes": 0, "stripped": {}}
        for name in [n for n in zf.namelist() if n.lower().endswith(".csv")]:
            table = table_name(name)
            strip = columns_to_strip(registry.get(table, {}))
            try:
                size, removed = archive_table(zf, name, strip, s3_client, raw_bucket, date, tmp_dir)
            except ArchiveError:
                raise
            except Exception as error:
                # "from None": the original error is not attached, because
                # its message could quote a row of the CSV.
                raise ArchiveError(f"{table}: not written ({error_name(error)})") from None
            result["written"][table] = size
            result["bytes"] += size
            if removed:
                result["stripped"][table] = removed
        return result


def archive_night(s3_client, landing_bucket: str, raw_bucket: str, date: str,
                  registry: dict, tmp_dir: str = "/tmp", version_id: str | None = None) -> dict:
    """Download one night's export.zip, archive it, and always delete it again.

    `version_id` is the version validate checked (after the malware scan,
    #120); archive reads that one, never a newer upload of the same date.
    """
    key = export_key(date)
    zip_path = os.path.join(tmp_dir, f"export-{date}.zip")

    # List first, like validate: downloading a missing object gives 403, not 404.
    response = s3_client.list_objects_v2(Bucket=landing_bucket, Prefix=key)
    if not any(obj["Key"] == key for obj in response.get("Contents", [])):
        # Archive runs only after validate found the export, so this is an error.
        raise ArchiveError(f"export.zip not found for {date}")

    try:
        extra = {"VersionId": version_id} if version_id else None
        s3_client.download_file(Bucket=landing_bucket, Key=key, Filename=zip_path, ExtraArgs=extra)
        return archive_export(zip_path, registry, s3_client, raw_bucket, date, tmp_dir)
    finally:
        if os.path.exists(zip_path):
            os.remove(zip_path)


def summary(date: str, result: dict) -> str:
    """One log line: table names and counts only, never file contents."""
    return (
        f"{date}: written={len(result['written'])}, "
        f"bytes={result['bytes']}, stripped={result['stripped']}"
    )


def lambda_handler(event, context):
    """Entry point. Event: {"date": "YYYY-MM-DD", "version_id": "..."} (the
    version validate checked). Returns the result as JSON, or raises
    ArchiveError so the state machine stops."""
    import boto3  # here, not at the top, so the tests do not need boto3

    date = event["date"]
    with open(Path(__file__).parent / "registry.json", encoding="utf-8") as f:
        registry = json.load(f)

    result = archive_night(
        boto3.client("s3"), os.environ["LANDING_BUCKET"], os.environ["RAW_BUCKET"], date, registry,
        version_id=event.get("version_id"),
    )
    print(summary(date, result))
    return result
