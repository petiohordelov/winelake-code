"""cp1251 -> UTF-8, one line at a time.

DuckDB reads only UTF-8, and the ERP export is cp1251, so every table is
decoded in Python before DuckDB sees it. A byte that is not valid cp1251
stops the table with an error that names the table and the line, never the
content: the export holds personal data, and the error ends up in the
pipeline mail.
"""

from __future__ import annotations

import gzip
from collections.abc import Iterable


class DecodeError(Exception):
    """A line of a table is not valid cp1251."""


def decode_lines(lines: Iterable[bytes], table: str) -> Iterable[bytes]:
    """Yield each line re-encoded as UTF-8, line endings unchanged.

    Line numbers count physical lines of the file (1 = the header), which is
    what an editor shows, even when a quoted value spans several lines.
    """
    for number, line in enumerate(lines, start=1):
        try:
            text = line.decode("cp1251")
        except UnicodeDecodeError as error:
            # "from None": the original error quotes the bytes around the
            # bad one, which could be personal data.
            raise DecodeError(
                f"{table}: line {number} has a byte that is not valid cp1251 "
                f"(byte {error.start + 1} of the line)"
            ) from None
        yield text.encode("utf-8")


def decode_gzip_file(source_path: str, dest_path: str, table: str) -> int:
    """Decode a gzipped cp1251 CSV into a plain UTF-8 file. Returns the line count.

    Streams: only one line is in memory at a time, whatever the table's size.
    """
    count = 0
    with gzip.open(source_path, "rb") as source, open(dest_path, "wb") as dest:
        for line in decode_lines(source, table):
            dest.write(line)
            count += 1
    return count
