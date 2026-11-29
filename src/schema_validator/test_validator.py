from pathlib import Path

from validator import (
    check_foreign_key_min_match,
    check_duplicates,
    check_erasure_columns,
    check_file_name,
    check_foreign_keys,
    check_known_fields,
    check_pii_unless,
    check_primary_key,
    check_required_fields,
    check_types,
    check_zero_means_none,
    load_erasure,
    load_registry,
    validate,
)

# src/schema_validator/test_validator.py -> the repository root is two levels up.
SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"


def test_reference_files_have_all_required_fields():
    registry = load_registry(SCHEMAS)
    for name, schema in registry.items():
        assert check_required_fields(name, schema) == []


def test_missing_fields_are_reported():
    broken = {
        "source_table": "OBJ999",
        # curated_table and primary_key are missing on purpose
        "columns": [{"source": "Q01", "name": "code"}],  # no type
        "dropped": [{"source": "Q02"}],  # no reason
    }
    errors = check_required_fields("OBJ999", broken)

    assert "OBJ999: missing 'curated_table'" in errors
    assert "OBJ999: missing 'primary_key'" in errors
    assert "OBJ999: column 1 is missing 'type'" in errors
    assert "OBJ999: every dropped column needs 'source' and 'reason'" in errors


def test_reference_files_have_no_duplicates():
    registry = load_registry(SCHEMAS)
    for name, schema in registry.items():
        assert check_duplicates(name, schema) == []


def test_duplicates_are_reported():
    broken = {
        "columns": [
            {"source": "Q01", "name": "code"},
            {"source": "Q02", "name": "code"},  # same name twice
        ],
        "unknown": [{"source": "Q01"}],  # Q01 is already under columns
    }
    errors = check_duplicates("OBJ999", broken)

    assert "OBJ999: source column 'Q01' is listed more than once" in errors
    assert "OBJ999: name 'code' is used more than once" in errors


def test_reference_files_use_known_types():
    registry = load_registry(SCHEMAS)
    for name, schema in registry.items():
        assert check_types(name, schema) == []


def test_unknown_types_are_reported():
    broken = {
        "columns": [
            {"source": "Q01", "type": "strnig"},  # typo
            {"source": "Q02", "type": "decimal(2,5)"},  # scale bigger than precision
            {"source": "Q03", "type": "decimal(18,3)"},  # fine
        ],
    }
    errors = check_types("OBJ999", broken)

    assert errors == [
        "OBJ999: column 'Q01' has unknown type 'strnig'",
        "OBJ999: column 'Q02' has unknown type 'decimal(2,5)'",
    ]


def test_reference_files_have_a_valid_primary_key():
    registry = load_registry(SCHEMAS)
    for name, schema in registry.items():
        assert check_primary_key(name, schema) == []


def test_wrong_primary_key_is_reported():
    broken = {
        "primary_key": ["artcle_id"],  # typo of article_id
        "columns": [{"source": "ID", "name": "article_id"}],
    }
    errors = check_primary_key("OBJ999", broken)

    assert errors == ["OBJ999: primary key 'artcle_id' is not a column name"]


def test_foreign_keys():
    registry = {
        "OBJ210": {"columns": [{"source": "ID", "name": "article_id"}]},
        "OBJ521": {
            "columns": [
                # fine: OBJ210.ID exists
                {"source": "Q04", "foreign_key": "OBJ210.ID"},
                # fine: OBJ02 is not in the registry, but it is marked
                {"source": "Q03", "foreign_key": "OBJ02.ID", "foreign_key_pending": True},
                # wrong: OBJ999 is not in the registry and not marked
                {"source": "Q05", "foreign_key": "OBJ999.ID"},
                # wrong: OBJ210 has no column Q77
                {"source": "Q06", "foreign_key": "OBJ210.Q77"},
            ]
        },
    }
    errors = check_foreign_keys(registry)

    assert errors == [
        "OBJ521: column 'Q05' points to OBJ999.ID, but OBJ999 is not in the registry "
        "(mark it foreign_key_pending: true)",
        "OBJ521: column 'Q06' points to OBJ210.Q77, but OBJ210 has no column Q77",
    ]


def test_reference_files_have_valid_foreign_keys():
    registry = load_registry(SCHEMAS)
    assert check_foreign_keys(registry) == []


def test_validate_passes_on_the_real_files():
    assert validate(SCHEMAS) == []


def test_validate_collects_errors_from_every_check(tmp_path):
    (tmp_path / "OBJ999.yml").write_text(
        "source_table: OBJ999\n"
        "curated_table: broken\n"
        "primary_key: [missing_id]\n"
        "columns:\n"
        "  - {source: ID, name: broken_id, type: strnig}\n"
        "  - {source: Q01, name: other_id, type: int, foreign_key: OBJ555.ID}\n",
        encoding="utf-8",
    )

    errors = validate(tmp_path)

    assert any("strnig" in e for e in errors)
    assert any("missing_id" in e for e in errors)
    assert any("OBJ555" in e for e in errors)


def test_reference_files_use_only_known_fields():
    registry = load_registry(SCHEMAS)

    for file_name, schema in registry.items():
        assert check_known_fields(file_name, schema) == []


def test_unknown_fields_and_bad_flags_are_reported():
    schema = {
        "source_table": "OBJ999",
        "grian": "one row per thing",  # typo of "grain"
        "columns": [
            {"source": "Q01", "name": "a", "type": "string", "pi": True},  # typo of "pii"
            {"source": "Q02", "name": "b", "type": "string", "pii": "yes"},  # not a boolean
        ],
        "unknown": [{"source": "Q03", "observd": "always 0"}],  # typo of "observed"
    }

    errors = check_known_fields("OBJ999", schema)

    assert errors == [
        "OBJ999: unknown field 'grian'",
        "OBJ999: columns entry 'Q01' has unknown field 'pi'",
        "OBJ999: unknown entry 'Q03' has unknown field 'observd'",
        "OBJ999: column 'Q02' has pii: 'yes', it must be true or false",
    ]


def test_reference_file_names_match_source_table():
    registry = load_registry(SCHEMAS)

    for file_name, schema in registry.items():
        assert check_file_name(file_name, schema) == []


def test_wrong_file_name_is_reported():
    # OBJ250.yml that says it describes OBJ520 -- a copy-paste mistake.
    errors = check_file_name("OBJ250", {"source_table": "OBJ520"})

    assert errors == ["OBJ250: file name does not match source_table 'OBJ520'"]


def test_wrong_pii_unless_is_reported():
    schema = {
        "columns": [
            {"source": "Q31", "name": "kind", "type": "int"},
            # wrong: pii is missing
            {"source": "Q01", "name": "a", "type": "string", "pii_unless": {"column": "Q31", "in": [3]}},
            # wrong: Q99 is not a column in this file
            {"source": "Q02", "name": "b", "type": "string", "pii": True,
             "pii_unless": {"column": "Q99", "in": [3]}},
            # wrong: empty list of safe values
            {"source": "Q03", "name": "c", "type": "string", "pii": True,
             "pii_unless": {"column": "Q31", "in": []}},
            # wrong: "equals" instead of "in"
            {"source": "Q04", "name": "d", "type": "string", "pii": True,
             "pii_unless": {"column": "Q31", "equals": 3}},
        ]
    }

    errors = check_pii_unless("OBJ999", schema)

    assert errors == [
        "OBJ999: column 'Q01' has pii_unless but not pii: true",
        "OBJ999: column 'Q02': pii_unless column 'Q99' is not a column in OBJ999",
        "OBJ999: column 'Q03': pii_unless 'in' must be a non-empty list of values",
        "OBJ999: column 'Q04': pii_unless must have exactly 'column' and 'in'",
    ]


def test_strip_from_raw_must_be_true_or_false():
    schema = {
        "source_table": "OBJ999",
        "columns": [],
        "dropped": [{"source": "Q02", "reason": "x", "strip_from_raw": "yes"}],
    }

    errors = check_known_fields("OBJ999", schema)

    assert errors == [
        "OBJ999: dropped entry 'Q02' has strip_from_raw: 'yes', it must be true or false"
    ]



def test_reference_files_have_valid_foreign_key_min_match():
    registry = load_registry(SCHEMAS)
    for file_name, schema in registry.items():
        assert check_foreign_key_min_match(file_name, schema) == []


def test_reference_files_have_valid_zero_means_none():
    registry = load_registry(SCHEMAS)
    for file_name, schema in registry.items():
        assert check_zero_means_none(file_name, schema) == []
        assert check_known_fields(file_name, schema) == []


def test_wrong_zero_means_none_is_reported():
    schema = {
        "source_table": "OBJ1",
        "columns": [
            {"source": "Q01", "name": "a", "type": "bigint", "foreign_key": "OBJ110.ID",
             "zero_means_none": True},
            # wrong: no foreign_key
            {"source": "Q02", "name": "b", "type": "bigint", "zero_means_none": True},
            # wrong: compared with 0, so it must be a whole number
            {"source": "Q03", "name": "c", "type": "string", "foreign_key": "OBJ110.ID",
             "zero_means_none": True},
            # wrong: not a boolean
            {"source": "Q04", "name": "d", "type": "bigint", "foreign_key": "OBJ110.ID",
             "zero_means_none": "yes"},
        ],
    }
    assert check_zero_means_none("OBJ1", schema) == [
        "OBJ1: column 'Q02' has zero_means_none but no foreign_key",
        "OBJ1: column 'Q03' has zero_means_none but type 'string', it must be bigint or int",
    ]
    assert check_known_fields("OBJ1", schema) == [
        "OBJ1: column 'Q04' has zero_means_none: 'yes', it must be true or false"]


def test_wrong_foreign_key_min_match_is_reported():
    schema = {
        "columns": [
            {"source": "Q01", "name": "a", "type": "bigint", "foreign_key": "OBJ100.ID",
             "foreign_key_min_match": 95.6},
            # wrong: no foreign_key
            {"source": "Q02", "name": "b", "type": "bigint", "foreign_key_min_match": 99},
            # wrong: above 100
            {"source": "Q03", "name": "c", "type": "bigint", "foreign_key": "OBJ100.ID",
             "foreign_key_min_match": 101},
            # wrong: text
            {"source": "Q04", "name": "d", "type": "bigint", "foreign_key": "OBJ100.ID",
             "foreign_key_min_match": "99"},
        ]
    }
    assert check_foreign_key_min_match("OBJ1", schema) == [
        "OBJ1: column 'Q02' has foreign_key_min_match but no foreign_key",
        "OBJ1: column 'Q03': foreign_key_min_match must be a number from 0 to 100",
        "OBJ1: column 'Q04': foreign_key_min_match must be a number from 0 to 100",
    ]



# --- schemas/erasure/columns.yml (#148) -----------------------------------------

ORDERS = {"source_table": "OBJ410", "primary_key": ["order_id"],
          "columns": [{"source": "ID", "name": "order_id", "type": "bigint"},
                      {"source": "Q04", "name": "customer_id", "type": "bigint"},
                      {"source": "Q08", "name": "reference", "type": "string"}]}


def erasure(tables):
    return {"target": "OBJ100.ID", "tables": tables}


def test_the_repo_erasure_columns_are_valid():
    assert check_erasure_columns(load_erasure(SCHEMAS), load_registry(SCHEMAS)) == []

