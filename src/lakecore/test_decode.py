"""Tests for the cp1251 decode -- no AWS, no real export."""

import gzip

import pytest

from decode import DecodeError, decode_gzip_file, decode_lines

CYRILLIC = "ПРИЕМЧИК ГРОЗДЕ"


def test_cp1251_becomes_utf8_and_line_endings_stay():
    lines = [b"ID,Q01\r\n", f"1,{CYRILLIC}\r\n".encode("cp1251")]

    out = b"".join(decode_lines(lines, "USERS1"))

    assert out == f"ID,Q01\r\n1,{CYRILLIC}\r\n".encode("utf-8")


def test_invalid_byte_names_the_table_and_the_line_but_not_the_content():
    # 0x98 is the one byte cp1251 leaves undefined.
    lines = [b"ID,Q01\n", b"1,secret-name\n", b"2,secret\x98name\n"]

    with pytest.raises(DecodeError) as raised:
        list(decode_lines(lines, "OBJ521"))

    message = str(raised.value)
    assert message == "OBJ521: line 3 has a byte that is not valid cp1251 (byte 9 of the line)"
    assert "secret" not in message
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True


def test_lines_are_decoded_one_by_one():
    # Regression guard (like archive's #53 review): nothing may read ahead.
    def source():
        yield b"ID,Q01\n"
        raise AssertionError("read past the first line too early")

    decoded = decode_lines(source(), "OBJ520")

    assert next(decoded) == b"ID,Q01\n"


def test_gzip_file_is_decoded_into_a_plain_utf8_file(tmp_path):
    source = tmp_path / "USERS1.csv.gz"
    dest = tmp_path / "USERS1.csv"
    source.write_bytes(gzip.compress(f"ID,Q04\r\n101,{CYRILLIC}\r\n".encode("cp1251")))

    count = decode_gzip_file(str(source), str(dest), "USERS1")

    assert count == 2
    assert dest.read_bytes() == f"ID,Q04\r\n101,{CYRILLIC}\r\n".encode("utf-8")
