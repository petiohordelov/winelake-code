"""Run one query in Athena as the user's role and read back at most
max_rows rows. The workgroup sets where results go and the 1 GiB scan
limit (terraform/services/catalog), so nothing here can lift them."""

import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal

PAGE = 1000  # the most GetQueryResults returns at once
DONE = {"SUCCEEDED", "FAILED", "CANCELLED"}


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list]
    truncated: bool  # there were more rows than max_rows
    bytes_scanned: int


class QueryFailed(Exception):
    """Athena refused or failed the query; the message is Athena's reason,
    which goes back to the model so it can correct the SQL."""


def _convert(value: str | None, athena_type: str):
    if value is None:
        return None
    t = athena_type.lower()
    if t in ("tinyint", "smallint", "integer", "int", "bigint"):
        return int(value)
    if t in ("double", "float", "real"):
        return float(value)
    if t == "decimal":
        return Decimal(value)
    if t == "boolean":
        return value.lower() == "true"
    return value


DB_PREFIX = os.environ.get("DB_PREFIX", "")
_DB_REF = re.compile(r'(?<![\w."`])(["`]?)(marts|curated_pii|curated)(["`]?)\.', re.IGNORECASE)


def physical_db(name: str) -> str:
    """The Glue database behind a logical name. winelake can share an account
    with another lake, so its databases may carry a prefix (winelake_marts).
    The model and the SQL guard only ever see the logical names."""
    return DB_PREFIX + name


def with_prefix(sql: str, prefix: str | None = None) -> str:
    prefix = DB_PREFIX if prefix is None else prefix
    if not prefix:
        return sql
    return _DB_REF.sub(lambda m: f"{m[1]}{prefix}{m[2].lower()}{m[3]}.", sql)


def run_query(
    session,
    sql: str,
    workgroup: str,
    max_rows: int = 200,
    *,
    timeout: float = 120,
    poll_seconds: float = 0.5,
    sleep=time.sleep,
    clock=time.monotonic,
) -> QueryResult:
    athena = session.client("athena")
    qid = athena.start_query_execution(QueryString=with_prefix(sql), WorkGroup=workgroup)["QueryExecutionId"]

    started = clock()
    while True:
        execution = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
        state = execution["Status"]["State"]
        if state in DONE:
            break
        if clock() - started > timeout:
            athena.stop_query_execution(QueryExecutionId=qid)
            raise QueryFailed(f"Заявката изтече след {int(timeout)} s и е спряна (timed out).")
        sleep(poll_seconds)

    if state != "SUCCEEDED":
        reason = execution["Status"].get("StateChangeReason", state)
        raise QueryFailed(reason)

    bytes_scanned = execution.get("Statistics", {}).get("DataScannedInBytes", 0)

    columns: list[str] = []
    types: list[str] = []
    rows: list[list] = []
    header_skipped = False
    token = None
    # Read one row past the limit to know whether there were more.
    while len(rows) <= max_rows:
        kwargs = {"QueryExecutionId": qid, "MaxResults": min(PAGE, max_rows + 2 - len(rows))}
        if token:
            kwargs["NextToken"] = token
        page = athena.get_query_results(**kwargs)
        result_set = page["ResultSet"]
        if not columns:
            info = result_set["ResultSetMetadata"]["ColumnInfo"]
            columns = [c["Name"] for c in info]
            types = [c["Type"] for c in info]
        for raw in result_set["Rows"]:
            if not header_skipped:  # a SELECT's first row repeats the column names
                header_skipped = True
                continue
            values = [cell.get("VarCharValue") for cell in raw["Data"]]
            rows.append([_convert(v, t) for v, t in zip(values, types)])
        token = page.get("NextToken")
        if not token:
            break

    truncated = len(rows) > max_rows
    return QueryResult(columns, rows[:max_rows], truncated, bytes_scanned)
