"""Runs the demonstration tool in its own process, with a made-up GitHub and a
throwaway schema. Usage: python -m tests.db.livewrite_child COMMAND...
"""

import os
import sys
from pathlib import Path

import httpx2

from livewrite import run
from tests.db.schemas import check_test_schema
from tests.tools.fake_github import FakeGitHub

folder = Path(os.environ["LAB_FOLDER"])
run.SCHEMA = check_test_schema(os.environ["LAB_SCHEMA"])
run.RESULTS = folder / "results"
run.TRANSPORT = httpx2.MockTransport(FakeGitHub(folder / "github.json"))

if __name__ == "__main__":
    sys.exit(run.main())
