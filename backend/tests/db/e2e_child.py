"""The end-to-end test with scripted replies in place of Claude, and a throwaway
schema. Free. Usage: python -m tests.db.e2e_child COMMAND...
"""

import os
import sys
from pathlib import Path

from e2e import run
from tests.db.schemas import check_test_schema
from tests.scripted_claude import ScriptedClaude

run.SCHEMA = check_test_schema(os.environ["LAB_SCHEMA"])
run.RESULTS = Path(os.environ["LAB_FOLDER"]) / "results"
run.TRANSPORT = ScriptedClaude(os.environ["LAB_BEHAVIOUR"]).transport()
run.MODULE = "tests.db.e2e_child"

if __name__ == "__main__":
    sys.exit(run.main())
