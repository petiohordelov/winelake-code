"""Validate Lambda: checks tonight's export.zip before anything else uses it.

See issue #45. Reads the export, never changes it. Logs table names and
counts only -- the real export contains personal data.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import zipfile
from pathlib import Path
from collections.abc import Iterable, Iterator


def check_zip(zip_path: str) -> list[str]:
    """Return failures for a zip that does not open or fails its integrity test.

    testzip() reads every file inside the zip and checks its CRC (a checksum
    stored in the zip). It reads file by file, so memory stays small even
    for a 1 GB export. Empty list = the zip is fine.
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            broken = zf.testzip()
    except (zipfile.BadZipFile, OSError) as error:
        return [f"export.zip does not open: {error}"]

    if broken is not None:
        return [f"export.zip failed its integrity test at {broken}"]
    return []


def expected_columns(schema: dict) -> list[str]:
    """Every source column the registry lists for one table, in file order.

    A column can be in columns, dropped or unknown -- all three mean
    "we expect this column in the export".
    """
    return [
        entry["source"]
        for section in ("columns", "dropped", "unknown")
        for entry in schema.get(section) or []
    ]


def compare_header(header: list[str], schema: dict) -> tuple[list[str], list[str]]:
    """Compare a CSV header with the registry for that table.

    Returns (missing, new):
      missing = the registry expects it, the file does not have it
      new     = the file has it, the registry does not know it
    Neither fails the export; both are reported (issue #45).
    """
    in_file = [name.strip() for name in header]
    expected = expected_columns(schema)

    missing = [name for name in expected if name not in in_file]
    new = [name for name in in_file if name not in expected]
    return missing, new


def count_rows(lines: Iterable[str], table: str, allow_empty: bool = False) -> tuple[int, list[str]]:
    """Count the data rows of one CSV and find a header-only or cut file.

    `lines` is the CSV read line by line (a stream), so a 1 GB export never
    has to fit in memory. Returns (rows, failures). Failure messages name the
    table and row number only -- never the row's content (personal data).

    A file is reported as cut when:
      - a row has a different number of values than the header, or
      - a quoted value never closes (the csv reader raises an error), or
      - the last line has no line break at the end.

    A header-only file fails, unless allow_empty is True: the real export has
    many tables that are only a header every night (unused ERP modules).
    """
    last_line = ""

    def remember_last(source: Iterable[str]) -> Iterator[str]:
        nonlocal last_line
        for line in source:
            last_line = line
            yield line

    # strict=True: a broken quote is an error instead of being guessed around.
    reader = csv.reader(remember_last(lines), strict=True)
    try:
        header = next(reader)
    except StopIteration:
        return 0, [f"{table}: file is empty"]
    except csv.Error:
        return 0, [f"{table}: header cannot be read"]

    rows = 0
    try:
        for row in reader:
            rows += 1
            if len(row) != len(header):
                return rows, [
                    f"{table}: row {rows} has {len(row)} values, the header has "
                    f"{len(header)} (file is truncated or broken)"
                ]
    except csv.Error:
        return rows, [f"{table}: row {rows + 1} cannot be read (file is truncated or broken)"]

    if rows == 0:
        if allow_empty:
            return 0, []
        return 0, [f"{table}: file has only a header, no rows"]
    if not last_line.endswith("\n"):
        return rows, [f"{table}: last line has no line break (file is truncated)"]
    return rows, []


def empty_result(failures: list[str] | None = None) -> dict:
    """The result shape, before anything is found."""
    return {
        "ok": False,
        "rows": {},
        "failures": list(failures or []),
        "new_columns": {},
        "missing_columns": {},
        "new_tables": [],
        "empty_tables": [],
    }


def table_name(file_name: str) -> str:
    """'OBJ520.csv' or 'export/OBJ520.csv' -> 'OBJ520'."""
    return file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def erasure_missing(header: list[str], rule: dict) -> list[str]:
    """The columns an erasure rule (schemas/erasure/columns.yml, #148) needs
    that the header does not have."""
    in_file = {name.strip() for name in header}
    keys = [rule["drop_rows_by"]] if rule.get("drop_rows_by") else list(rule.get("code_columns") or [])
    needed = keys + list(rule.get("empty") or [])
    return [c for c in needed if c not in in_file]


def inspect_export(zip_path: str, registry: dict[str, dict], erasure: dict[str, dict] | None = None) -> dict:
    """Check one export.zip against the registry and return the result.

    `registry` is {table: schema}, the same shape as schemas/*.yml after
    loading. The Lambda reads it from registry.json; tests pass a dict in.

    The result has three kinds of findings a person can tell apart:
      failures        -> the export is NOT usable (ok is false)
      new_columns,
      missing_columns,
      new_tables,
      empty_tables    -> reported only, the export is still usable

    `erasure` is {table: rule} from schemas/erasure/columns.yml. A column it
    names that is missing from that table's header is a failure: transform
    could not erase the person there (#148). A table not in the zip at all is
    skipped.
    """
    result = empty_result()

    # 1. A broken zip: nothing inside can be trusted, so stop here.
    result["failures"] = check_zip(zip_path)
    if result["failures"]:
        return result

    with zipfile.ZipFile(zip_path) as zf:
        files = {
            table_name(name): name
            for name in zf.namelist()
            if name.lower().endswith(".csv")
        }

        # 2. Every table the registry knows must be in the zip.
        for table in sorted(registry):
            if table not in files:
                result["failures"].append(f"{table}: file is missing")

        # 3. A CSV without a registry file is new: reported, not a failure.
        result["new_tables"] = sorted(t for t in files if t not in registry)

        # 4. Every CSV: count rows (cut files always fail). Header-only fails
        #    for registry tables; for the others it goes to empty_tables.
        #    Registry tables also get their header compared.
        for table in sorted(files):
            known = table in registry
            with zf.open(files[table]) as raw:
                lines = io.TextIOWrapper(raw, encoding="cp1251", newline="")
                rows, failures = count_rows(lines, table, allow_empty=not known)

            result["rows"][table] = rows
            result["failures"] += failures
            if rows == 0 and not known and not failures:
                result["empty_tables"].append(table)

            rule = (erasure or {}).get(table)
            if table in registry or rule:
                with zf.open(files[table]) as raw:
                    lines = io.TextIOWrapper(raw, encoding="cp1251", newline="")
                    header = next(csv.reader(lines), [])  # first line only
            if table in registry:
                missing, new = compare_header(header, registry[table])
                if missing:
                    result["missing_columns"][table] = missing
                if new:
                    result["new_columns"][table] = new
            if rule:
                gone = erasure_missing(header, rule)
                if gone:
                    result["failures"].append(
                        f"{table}: {gone} on the erasure list (schemas/erasure/columns.yml) "
                        f"is missing from the header")

    # 5. Only failures make the export unusable.
    result["ok"] = not result["failures"]
    return result


DATE_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def export_key(date: str) -> str:
    """'2026-03-04' -> 'incoming/dt=2026-03-04/export.zip' (docs/architecture.md Sec 4).

    The date must look exactly like YYYY-MM-DD, so a strange input can never
    point the Lambda at another object in the bucket.
    """
    if not isinstance(date, str) or not DATE_FORMAT.match(date):
        raise ValueError(f"date must be YYYY-MM-DD, got {date!r}")
    return f"incoming/dt={date}/export.zip"


SCAN_TAG = "GuardDutyMalwareScanStatus"
CLEAN = "NO_THREATS_FOUND"


SUPERSEDED = "superseded"


def scan_gate(s3_client, bucket: str, key: str, scan: dict | None,
              version_id: str | None) -> tuple[list[str], str | None]:
    """Decide from GuardDuty's scan result whether the export may be opened (#120).

    Returns (failures, the version to read), or ([], SUPERSEDED) when a newer
    upload of the same date is already there. Nothing is downloaded here.

    - A run started by the scan result: `scan` is {"status", "reasons"} from
      the event and `version_id` is the version GuardDuty scanned. That
      version, and only that one, is read. If it is no longer the current
      version, a newer upload came in and gets its own scan and its own run:
      this run stops without loading and without a failure mail, so the
      last upload still wins (#71). A bad result is reported even then:
      a threat in an older upload is still news.
    - A run started by hand ({"date"} only): the tag of the current version,
      read together with that version's id, so the version checked is the
      version read. No tag means it was never scanned (uploaded before the
      plan existed): it must be uploaded again, there is no override.

    Failures name the status and GuardDuty's reasons, never a threat's name
    or any content.
    """
    if scan is not None:
        status = scan.get("status")
        reasons = [r for r in scan.get("reasons") or [] if isinstance(r, str)]
        if status != CLEAN:
            why = f" ({', '.join(reasons)})" if reasons else ""
            return [f"malware scan: {status}{why}, export.zip not opened"], None
        if not version_id:
            return ["malware scan: the scan result names no version, export.zip not opened"], None
        # GetObjectTagging answers with the current version's id: tags only, no content.
        current = s3_client.get_object_tagging(Bucket=bucket, Key=key).get("VersionId")
        if current != version_id:
            return [], SUPERSEDED
        return [], version_id

    response = s3_client.get_object_tagging(Bucket=bucket, Key=key)
    status = next((t["Value"] for t in response.get("TagSet", []) if t["Key"] == SCAN_TAG), None)
    if status is None:
        return ["malware scan: the current export.zip has no scan result (uploaded before the scan, "
                "or not scanned yet); upload it again, see docs/rerun-a-night.md"], None
    if status != CLEAN:
        return [f"malware scan: {status}, export.zip not opened"], None
    return [], response.get("VersionId")


def check_night(s3_client, bucket: str, date: str, registry: dict, tmp_dir: str = "/tmp",
                erasure: dict | None = None, scan: dict | None = None,
                version_id: str | None = None) -> dict:
    """Check the scan result, download that night's export.zip, inspect it, and
    always delete it again.

    `s3_client` is passed in (like the watchdog), so tests use a fake one and
    never talk to AWS. A missing export is a normal "not ok" result, not a crash.
    `scan` and `version_id` come from the scan result event; both are None on
    a run started by hand (see scan_gate). The result carries `version_id`,
    the version that was checked, so archive reads exactly the same one, or
    `superseded: true` when a newer upload of the date is already there.
    """
    key = export_key(date)
    zip_path = os.path.join(tmp_dir, f"export-{date}.zip")

    # List first, like the watchdog. Downloading a missing object would give
    # 403, not 404: the role's ListBucket is limited by s3:prefix, and a
    # download request carries no prefix. A list call with the exact key as
    # the prefix does, so "not there" is a normal answer, not an error.
    response = s3_client.list_objects_v2(Bucket=bucket, Prefix=key)
    if not any(obj["Key"] == key for obj in response.get("Contents", [])):
        return empty_result([f"export.zip not found for {date}"])

    failures, version = scan_gate(s3_client, bucket, key, scan, version_id)
    if failures:
        return empty_result(failures)
    if version == SUPERSEDED:
        # Not ok and no failures: the state machine ends the run quietly (#71).
        result = empty_result()
        result["superseded"] = True
        return result

    try:
        extra = {"VersionId": version} if version else None
        s3_client.download_file(Bucket=bucket, Key=key, Filename=zip_path, ExtraArgs=extra)
        result = inspect_export(zip_path, registry, erasure)
        result["version_id"] = version
        return result
    finally:
        # Always, even after a crash: /tmp survives between warm runs, and the
        # zip holds personal data.
        if os.path.exists(zip_path):
            os.remove(zip_path)


def summary(date: str, result: dict) -> str:
    """One log line: table names and counts only, never file contents."""
    if result.get("superseded"):
        return f"{date}: superseded by a newer upload, stopped without loading"
    return (
        f"{date}: ok={result['ok']}, tables={len(result['rows'])}, "
        f"failures={result['failures']}, "
        f"new_columns={result['new_columns']}, missing_columns={result['missing_columns']}, "
        f"new_tables={len(result['new_tables'])}, empty_tables={len(result['empty_tables'])}"
    )


def lambda_handler(event, context):
    """Entry point. Event: {"date": "YYYY-MM-DD", "scan": {...} or null,
    "version_id": "..." or null} (scan and version_id from the scan result
    event, null on a run by hand). Returns the result as JSON."""
    import boto3  # here, not at the top, so the tests do not need boto3

    date = event["date"]
    bucket = os.environ["LANDING_BUCKET"]
    # registry.json is put next to this file by Terraform (issue #45).
    with open(Path(__file__).parent / "registry.json", encoding="utf-8") as f:
        registry = json.load(f)
    # erasure.json: schemas/erasure/columns.yml, put here by Terraform too (#148).
    with open(Path(__file__).parent / "erasure.json", encoding="utf-8") as f:
        erasure = json.load(f)["tables"]

    result = check_night(boto3.client("s3"), bucket, date, registry, erasure=erasure,
                         scan=event.get("scan"), version_id=event.get("version_id"))
    print(summary(date, result))
    return result

