# Lets the tests import lakecore from src/, like the image does from /var/task.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
