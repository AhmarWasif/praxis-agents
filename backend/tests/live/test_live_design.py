"""PAID: does Claude accept our design requests and pass our checks?

Runs only with ``-m live`` and PRAXIS_RUN_LIVE_TESTS=1. Needs only the Claude
key. At most two calls each, and four for the whole loop. It does not measure
how good a design is.
"""

import os

import pytest

from praxis.design.claude_model import ClaudeDesigner
from praxis.settings import design_settings
from tests.live import design_checks

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_LIVE_TESTS") != "1",
        reason="set PRAXIS_RUN_LIVE_TESTS=1 to allow paid live calls",
    ),
]


def test_live_brief() -> None:
    design_checks.check_extraction(ClaudeDesigner(design_settings()))


def test_live_proposal() -> None:
    design_checks.check_proposal(ClaudeDesigner(design_settings()))


def test_live_review() -> None:
    design_checks.check_review_step(ClaudeDesigner(design_settings()))


def test_live_refinement() -> None:
    model = ClaudeDesigner(design_settings())
    design_checks.check_refinement(model, model)
