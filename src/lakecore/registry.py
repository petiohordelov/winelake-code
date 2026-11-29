"""The schema registry (schemas/*.yml) as a dict: {table: schema}.

In the image the YAML files sit next to this package, in
${LAMBDA_TASK_ROOT}/schemas. Tests pass their own directory.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

DEFAULT_DIR = Path(os.environ.get("LAMBDA_TASK_ROOT", "/var/task")) / "schemas"


def load_registry(schemas_dir: str | Path = DEFAULT_DIR) -> dict[str, dict]:
    """Read every <TABLE>.yml in the directory. The file name is the table.

    A file whose `source_table` differs from its name is an error: the
    registry would then describe one table under another table's name.
    """
    registry = {}
    for path in sorted(Path(schemas_dir).glob("*.yml")):
        with open(path, encoding="utf-8") as f:
            schema = yaml.safe_load(f)
        table = path.stem
        declared = schema.get("source_table")
        if declared != table:
            raise ValueError(f"{path.name}: source_table is {declared!r}, the file name says {table!r}")
        registry[table] = schema
    if not registry:
        raise ValueError(f"no schemas found in {schemas_dir}")
    return registry
