"""Erasing a person (#148, docs/erase-a-person.md): the list and the columns.

Two inputs, kept apart on purpose:

  the list     control/erased-contractors.json in the curated bucket, written
               by an admin: {"erased": [{"id": 123, "added": "2026-11-20"}]}.
               Real codes, so it never goes into the repo, an issue or dev.
  the columns  schemas/erasure/columns.yml in the repo: where a contractor's
               code sits in each table. Column names only.

The list fails closed: anything other than a well-formed list stops the
night, because a night without it would bring an erased person back. Error
messages never quote the file's content.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

import yaml

# What an erased person's code becomes in every other table.
ERASED_ID = -1

DEFAULT_COLUMNS = Path(os.environ.get("LAMBDA_TASK_ROOT", "/var/task")) / "schemas" / "erasure" / "columns.yml"


class ErasureListError(Exception):
    """The erasure list cannot be used. Never quotes its content."""


def parse_list(body: bytes) -> list[int]:
    """The ids on the list, sorted. Raises ErasureListError for anything else.

    An empty list has to be written as {"erased": []}: an empty file, a
    missing key or a wrong shape is an error, not "nobody is erased".
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ErasureListError("the erasure list is not valid JSON") from None
    if not isinstance(data, dict) or set(data) != {"erased"} or not isinstance(data["erased"], list):
        raise ErasureListError('the erasure list must be {"erased": [...]} and nothing else')

    ids = []
    for number, entry in enumerate(data["erased"], start=1):
        if not isinstance(entry, dict) or set(entry) != {"id", "added"}:
            raise ErasureListError(f'entry {number} must have exactly "id" and "added"')
        code, added = entry["id"], entry["added"]
        # bool is an int in Python: true would quietly mean 1.
        if isinstance(code, bool) or not isinstance(code, int) or code <= 0:
            raise ErasureListError(f'entry {number}: "id" must be a positive whole number')
        try:
            datetime.date.fromisoformat(added)
        except (TypeError, ValueError):
            raise ErasureListError(f'entry {number}: "added" must be a date, YYYY-MM-DD') from None
        if len(added) != 10:
            raise ErasureListError(f'entry {number}: "added" must be a date, YYYY-MM-DD')
        ids.append(code)

    if len(set(ids)) != len(ids):
        raise ErasureListError(f"the erasure list has {len(ids) - len(set(ids))} repeated id(s)")
    return sorted(ids)


def read_list(s3_client, bucket: str, key: str) -> list[int]:
    """Read and parse the list. Any failure to get it stops the night."""
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as error:  # noqa: BLE001 - fail closed, name the type only
        raise ErasureListError(f"the erasure list cannot be read ({type(error).__name__})") from None
    return parse_list(body)


def load_columns(path: str | Path = DEFAULT_COLUMNS) -> dict[str, dict]:
    """schemas/erasure/columns.yml as {table: rule}. The schema validator checks
    the file in CI; here only what the code needs to run safely."""
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    tables = (data or {}).get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValueError(f"{Path(path).name}: no tables")
    for table, rule in tables.items():
        if not isinstance(rule, dict) or len({"drop_rows_by", "code_columns"} & set(rule)) != 1:
            raise ValueError(f"{Path(path).name}: {table} needs exactly one of drop_rows_by, code_columns")
        if "code_columns" in rule and (not isinstance(rule["code_columns"], list) or not rule["code_columns"]):
            raise ValueError(f"{Path(path).name}: {table}: code_columns must be a list of columns")
    return tables


def listed_columns(rule: dict) -> list[str]:
    """Every source column a rule needs in the table's header."""
    keys = [rule["drop_rows_by"]] if rule.get("drop_rows_by") else list(rule.get("code_columns") or [])
    return keys + list(rule.get("empty") or [])
