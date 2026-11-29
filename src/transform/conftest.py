"""Lets the tests import lakecore the way the image does (/var/task/lakecore)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
