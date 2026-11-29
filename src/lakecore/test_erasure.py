"""Tests for the erasure list and columns (#148) -- no AWS. Synthetic codes only."""

import json
from pathlib import Path

import pytest

from erasure import ErasureListError, listed_columns, load_columns, parse_list, read_list

REPO_COLUMNS = Path(__file__).resolve().parents[2] / "schemas" / "erasure" / "columns.yml"


def body(data) -> bytes:
    return json.dumps(data).encode("utf-8")


def test_list_gives_the_ids_sorted():
    assert parse_list(body({"erased": [{"id": 12, "added": "2026-11-20"},
                                       {"id": 11, "added": "2026-11-14"}]})) == [11, 12]


def test_empty_list_must_be_written_out():
    assert parse_list(body({"erased": []})) == []


@pytest.mark.parametrize("raw", [
    b"",                                                   # empty file
    b"not json",
    body([]),                                              # wrong shape
    body({}),                                              # no "erased"
    body({"erased": [], "extra": 1}),                      # anything else
    body({"erased": [11]}),                                # bare id, no date
    body({"erased": [{"id": 11}]}),                        # no date
    body({"erased": [{"id": 11, "added": "2026-11-20", "name": "x"}]}),  # never a name
    body({"erased": [{"id": "11", "added": "2026-11-20"}]}),  # id as text
    body({"erased": [{"id": True, "added": "2026-11-20"}]}),
    body({"erased": [{"id": 0, "added": "2026-11-20"}]}),
    body({"erased": [{"id": -1, "added": "2026-11-20"}]}),
    body({"erased": [{"id": 11, "added": "20.11.2026"}]}),
    body({"erased": [{"id": 11, "added": "20261120"}]}),
    body({"erased": [{"id": 11, "added": "2026-11-20"}, {"id": 11, "added": "2026-11-21"}]}),
])
def test_anything_but_a_well_formed_list_fails(raw):
    with pytest.raises(ErasureListError):
        parse_list(raw)


def test_errors_never_quote_the_content():
    with pytest.raises(ErasureListError) as error:
        parse_list(body({"erased": [{"id": 98765, "added": "bad"}]}))
    assert "98765" not in str(error.value)


class MissingS3:
    def get_object(self, Bucket, Key):
        raise KeyError("NoSuchKey")


class ListS3:
    def __init__(self, data):
        self.data = data

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.data)}


def test_a_list_that_cannot_be_read_fails_closed():
    with pytest.raises(ErasureListError, match=r"cannot be read \(KeyError\)"):
        read_list(MissingS3(), "curated", "control/erased-contractors.json")


def test_read_list_parses_what_it_gets():
    assert read_list(ListS3(body({"erased": [{"id": 11, "added": "2026-11-20"}]})), "b", "k") == [11]


def test_a_rule_needs_exactly_one_kind(tmp_path):
    path = tmp_path / "columns.yml"
    path.write_text("tables:\n  OBJ1: {drop_rows_by: ID, code_columns: [Q01]}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="OBJ1 needs exactly one"):
        load_columns(path)
