from athena import with_prefix


def test_no_prefix_leaves_the_sql_alone():
    sql = "SELECT * FROM marts.deliveries"
    assert with_prefix(sql, "") == sql


def test_the_databases_get_the_prefix():
    out = with_prefix('SELECT * FROM marts.a JOIN "curated_pii".b ON 1=1 JOIN Curated.c ON 1=1', "winelake_")
    assert out == 'SELECT * FROM winelake_marts.a JOIN "winelake_curated_pii".b ON 1=1 JOIN winelake_curated.c ON 1=1'


def test_columns_named_like_a_database_are_not_touched():
    assert with_prefix("SELECT d.marts_total FROM marts.x d", "winelake_") == "SELECT d.marts_total FROM winelake_marts.x d"
