"""Tests for sql_guard.py -- the second net after IAM: one read-only
statement, only on the allowed databases."""

import pytest

from sql_guard import SqlRejected, check_sql

GENERAL = {"marts", "curated"}
PII = {"marts", "curated", "curated_pii"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM marts.sales_lines",
        "select month, sum(amount_eur) from marts.sales_lines group by 1 order by 1;",
        "SELECT s.month FROM marts.sales_lines AS s JOIN curated.customers c ON c.id = s.customer_id",
        'SELECT * FROM "marts"."sales_lines"',
        "SELECT * FROM awsdatacatalog.marts.sales_lines",
        "WITH m AS (SELECT * FROM marts.sales_lines) SELECT count(*) FROM m",
        "WITH m (a, b) AS (SELECT 1, 2), n AS (SELECT * FROM m) SELECT * FROM n, m",
        "SELECT extract(year FROM invoice_date) FROM marts.sales_lines",
        "SELECT trim(both ' ' FROM name), substring(code FROM 2) FROM curated.customers",
        "SELECT * FROM (SELECT * FROM marts.sales_lines) t",
        "SELECT * FROM marts.sales_lines, curated.customers",
        "SELECT * FROM marts.sales_lines WHERE note = 'x; DROP TABLE y'",
        "SELECT * FROM marts.sales_lines -- ; drop\n",
        "SELECT * FROM marts.sales_lines /* delete */",
        "SELECT x FROM marts.sales_lines CROSS JOIN UNNEST(tags) AS t(x)",
        "SELECT * FROM marts.sales_lines WHERE id IN (SELECT id FROM curated.invoices)",
        "SELECT replace(name, 'a', 'b') FROM curated.customers",
        "SELECT 1",
        "(SELECT 1 FROM marts.sales_lines) UNION ALL (SELECT 2 FROM curated.invoices)",
    ],
)
def test_sql_guard_accepts_reads(sql):
    check_sql(sql, GENERAL)


def test_sql_guard_accepts_pii_database_when_allowed():
    check_sql("SELECT name FROM curated_pii.farmers", PII)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE marts.x (a int)",
        "CREATE TABLE marts.x AS SELECT * FROM marts.sales_lines",
        "CREATE OR REPLACE VIEW marts.v AS SELECT 1",
        "CREATE EXTERNAL TABLE curated.x (a int) LOCATION 's3://x/'",
        "INSERT INTO marts.sales_lines SELECT * FROM marts.sales_lines",
        "DELETE FROM marts.sales_lines",
        "UPDATE marts.sales_lines SET amount_eur = 0",
        "MERGE INTO marts.sales_lines t USING curated.x s ON t.id = s.id WHEN MATCHED THEN DELETE",
        "DROP TABLE marts.sales_lines",
        "ALTER TABLE marts.sales_lines ADD COLUMNS (x int)",
        "UNLOAD (SELECT * FROM marts.sales_lines) TO 's3://elsewhere/' WITH (format = 'CSV')",
        "MSCK REPAIR TABLE curated.invoices",
        "VACUUM curated.invoices",
        "OPTIMIZE curated.invoices REWRITE DATA USING BIN_PACK",
        "GRANT SELECT ON marts.sales_lines TO x",
        "SHOW TABLES IN curated_pii",
        "DESCRIBE curated_pii.farmers",
        "EXPLAIN SELECT 1",
        "PREPARE q FROM SELECT 1",
        "EXECUTE q",
        "WITH a AS (SELECT 1) INSERT INTO marts.x SELECT * FROM a",
        "/* hi */ drop table marts.sales_lines",
    ],
)
def test_sql_guard_rejects_ddl_dml_unload_ctas(sql):
    with pytest.raises(SqlRejected):
        check_sql(sql, PII)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; SELECT 2",
        "SELECT * FROM marts.sales_lines; DROP TABLE marts.sales_lines",
        "SELECT * FROM marts.sales_lines;;",
        "SELECT 1 ; -- comment\n SELECT 2",
    ],
)
def test_sql_guard_rejects_second_statement(sql):
    with pytest.raises(SqlRejected):
        check_sql(sql, GENERAL)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM raw.invoices",
        "SELECT * FROM stage.invoices",
        "SELECT * FROM curated_pii.farmers",
        'SELECT * FROM "curated_pii"."farmers"',
        "SELECT * FROM awsdatacatalog.curated_pii.farmers",
        "SELECT * FROM othercatalog.marts.sales_lines",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM marts.sales_lines s JOIN curated_pii.farmers f ON f.code = s.code",
        "SELECT * FROM marts.sales_lines, raw.invoices",
        "SELECT * FROM marts.sales_lines WHERE id IN (SELECT id FROM raw.invoices)",
        "SELECT * FROM (SELECT * FROM stage.x) t",
        "WITH a AS (SELECT * FROM raw.x) SELECT * FROM a",
        "SELECT * FROM sales_lines",  # unqualified: no default database
        "SELECT * FROM TABLE(system.query(query => 'select 1'))",
        "SELECT * FROM marts.sales_lines FOR TIMESTAMP AS OF now() JOIN raw.x ON true",
        "SELECT * FROM marts.sales_lines s JOIN (raw.x) ON true",
        "SELECT * FROM ((raw.x))",
        "SELECT * FROM (raw.x JOIN marts.sales_lines ON true)",
        "SELECT coalesce((SELECT max(a) FROM raw.x), 0)",
    ],
)
def test_sql_guard_rejects_other_databases(sql):
    with pytest.raises(SqlRejected):
        check_sql(sql, GENERAL)


@pytest.mark.parametrize(
    "sql",
    ["", "   ", "SELECT 'unterminated", "SELECT /* unterminated", 'SELECT "unterminated FROM marts.x'],
)
def test_sql_guard_rejects_malformed(sql):
    with pytest.raises(SqlRejected):
        check_sql(sql, GENERAL)


def test_rejection_says_why_in_bulgarian():
    with pytest.raises(SqlRejected) as e:
        check_sql("SELECT * FROM raw.invoices", GENERAL)
    assert "raw" in str(e.value)
