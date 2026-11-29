"""Print the tag of an image for the code in this checkout: the DuckDB image
by default, or the image whose inputs file is given as the first argument
(the reports agent: src/reports_agent/image-inputs.txt).

The tag is a hash of the files listed in inputs.txt: each file as
"<path> <sha256 of its bytes>", sorted by path, joined with newlines, hashed
again, first 16 hex characters. Terraform computes the same value in
terraform/services/images/main.tf (and terraform/services/reports/agent.tf
for the agent). Change one, change all.

Run from anywhere: python images/duckdb/image_tag.py [inputs file]
"""

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INPUTS = Path(__file__).resolve().parent / "inputs.txt"


def patterns(inputs: Path = INPUTS) -> list[str]:
    lines = inputs.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def image_files(inputs: Path = INPUTS) -> list[str]:
    files = set()
    for pattern in patterns(inputs):
        for path in ROOT.glob(pattern):
            if path.is_file() and not path.name.startswith("test_") and path.name != "conftest.py":
                files.add(path.relative_to(ROOT).as_posix())
    return sorted(files)


def image_tag(inputs: Path = INPUTS) -> str:
    lines = [f"{f} {hashlib.sha256((ROOT / f).read_bytes()).hexdigest()}" for f in image_files(inputs)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


if __name__ == "__main__":
    print(image_tag(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else image_tag())
