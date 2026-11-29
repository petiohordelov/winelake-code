"""Tests for the registry loader -- files only, no AWS."""

from pathlib import Path

import pytest

from registry import load_registry

REPO_SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"


def test_file_name_is_the_table(tmp_path):
    (tmp_path / "OBJ9.yml").write_text("source_table: OBJ9\ncolumns: []\n", encoding="utf-8")

    assert list(load_registry(tmp_path)) == ["OBJ9"]


def test_source_table_that_differs_from_the_file_name_fails(tmp_path):
    (tmp_path / "OBJ9.yml").write_text("source_table: OBJ10\n", encoding="utf-8")

    with pytest.raises(ValueError, match="OBJ9.yml: source_table is 'OBJ10'"):
        load_registry(tmp_path)


def test_other_files_are_ignored(tmp_path):
    (tmp_path / "OBJ9.yml").write_text("source_table: OBJ9\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("not a schema", encoding="utf-8")

    assert list(load_registry(tmp_path)) == ["OBJ9"]


def test_empty_directory_fails(tmp_path):
    with pytest.raises(ValueError, match="no schemas found"):
        load_registry(tmp_path)
