"""Tests for athena.py -- start, wait, read at most max_rows. No AWS: a fake
Athena client returns canned states and result pages."""

from decimal import Decimal

import pytest

from athena import QueryFailed, QueryResult, run_query

COLUMNS = [("month", "varchar"), ("litres", "bigint"), ("amount_eur", "decimal"), ("share", "double")]


def row(values):
    return {"Data": [{} if v is None else {"VarCharValue": v} for v in values]}


class FakeAthena:
    """`data_rows` are lists of strings (None = SQL NULL). Pages hold
    `page_size` rows; the first page starts with the header row, like
    Athena's answer to a SELECT."""

    def __init__(self, data_rows, states=("RUNNING", "SUCCEEDED"), page_size=1000,
                 scanned=12345, reason=None):
        self.data_rows = data_rows
        self.states = list(states)
        self.page_size = page_size
        self.scanned = scanned
        self.reason = reason
        self.started = []
        self.stopped = []
        self.rows_served = 0

    def start_query_execution(self, **kwargs):
        self.started.append(kwargs)
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        status = {"State": state}
        if self.reason:
            status["StateChangeReason"] = self.reason
        return {
            "QueryExecution": {
                "QueryExecutionId": QueryExecutionId,
                "Status": status,
                "Statistics": {"DataScannedInBytes": self.scanned},
            }
        }

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)

    def get_query_results(self, QueryExecutionId, MaxResults, NextToken=None):
        assert MaxResults <= 1000
        all_rows = [row([c for c, _ in COLUMNS])] + [row(r) for r in self.data_rows]
        start = int(NextToken or 0)
        end = start + min(MaxResults, self.page_size)
        page = all_rows[start:end]
        self.rows_served += len(page)
        answer = {
            "ResultSet": {
                "Rows": page,
                "ResultSetMetadata": {
                    "ColumnInfo": [{"Name": c, "Type": t} for c, t in COLUMNS]
                },
            }
        }
        if end < len(all_rows):
            answer["NextToken"] = str(end)
        return answer


class FakeSession:
    def __init__(self, athena):
        self.athena = athena

    def client(self, name, **kwargs):
        assert name == "athena"
        return self.athena


def no_sleep(_):
    pass


def data(n):
    return [["2026-11", str(i), "1234.50", "0.5"] for i in range(n)]


def test_run_query_truncates_rows():
    athena = FakeAthena(data(250), page_size=100)
    result = run_query(FakeSession(athena), "SELECT 1", "reports", max_rows=200, sleep=no_sleep)

    assert isinstance(result, QueryResult)
    assert result.columns == ["month", "litres", "amount_eur", "share"]
    assert len(result.rows) == 200
    assert result.truncated is True
    assert result.bytes_scanned == 12345
    # It stops reading once it knows there is more; it does not page through everything.
    assert athena.rows_served <= 1 + 201 + 100


def test_run_query_not_truncated_at_exact_limit():
    result = run_query(FakeSession(FakeAthena(data(200))), "SELECT 1", "reports", max_rows=200, sleep=no_sleep)
    assert len(result.rows) == 200
    assert result.truncated is False


def test_values_are_typed():
    athena = FakeAthena([["2026-11", "42", "1234.50", "0.25"], [None, None, None, None]])
    result = run_query(FakeSession(athena), "SELECT 1", "reports", sleep=no_sleep)
    assert result.rows[0] == ["2026-11", 42, Decimal("1234.50"), 0.25]
    assert result.rows[1] == [None, None, None, None]


def test_query_runs_in_given_workgroup():
    athena = FakeAthena(data(1))
    run_query(FakeSession(athena), "SELECT 1", "reports-pii", sleep=no_sleep)
    (start,) = athena.started
    assert start["WorkGroup"] == "reports-pii"
    assert start["QueryString"] == "SELECT 1"


def test_failed_query_raises_with_athena_reason():
    athena = FakeAthena([], states=("FAILED",), reason="TABLE_NOT_FOUND: marts.nope")
    with pytest.raises(QueryFailed, match="TABLE_NOT_FOUND"):
        run_query(FakeSession(athena), "SELECT 1", "reports", sleep=no_sleep)


def test_slow_query_is_stopped():
    athena = FakeAthena([], states=("RUNNING",))
    ticks = iter(range(0, 10_000, 5))
    with pytest.raises(QueryFailed, match="timed out|изтече"):
        run_query(FakeSession(athena), "SELECT 1", "reports", sleep=no_sleep,
                  timeout=60, clock=lambda: next(ticks))
    assert athena.stopped == ["q-1"]
