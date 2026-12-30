"""What 4.4a-3 code stored and sent, so that later code can be compared with it.

``phase4.json`` was recorded at commit cf65e1b, before owners could edit briefs
and workflows. It is evidence, not a snapshot to refresh: if a test that uses it
fails, saved briefs, designs or approvals may have been broken.

Everything here is scripted. No model is called and nothing is sent.
"""

import json
from pathlib import Path
from typing import Any

from anthropic import transform_schema

from praxis.design.brief import canonical_json, decide
from praxis.design.compile import constraints_data
from praxis.design.fake_model import FakeDesigner
from praxis.design.steps import extract_brief
from tests.design.processes import LIBRARY, TRAVEL, sources_of
from tests.design.reviews import (
    ALTERED_FINDING,
    CAPS,
    CATALOG,
    FIXED,
    OUT_OF_SCOPE,
    altered_proposal,
    library_without_contracts,
    review,
    run_design,
    smaller_proposal,
)

BASELINE = Path(__file__).with_name("phase4.json")

# name -> (process, proposals, reviews, whether the owner withdrew N4)
DESIGNS = {
    "corrected_by_the_architect": (
        TRAVEL,
        [altered_proposal(), TRAVEL.proposal],
        [review(ALTERED_FINDING), review(previous=[FIXED])],
        False,
    ),
    "blocked_by_a_need": (LIBRARY, [LIBRARY.proposal], [review()], False),
    "ready_after_a_scope_decision": (
        LIBRARY,
        [smaller_proposal()],
        [review()],
        True,
    ),
}


def _stored(model: Any) -> str:
    """The very text that PostgreSQL is given and hashes."""
    return canonical_json(model.model_dump(mode="json"))


def _sent(designer: FakeDesigner) -> list[dict[str, Any]]:
    """Every request: the prompt, the data and the shape of the reply."""
    return [
        {
            "instructions": request.instructions,
            "data": json.dumps(request.data),
            "schema": json.dumps(transform_schema(request.reply_type)),
        }
        for request in designer.requests
    ]


def record(name: str) -> dict[str, Any]:
    process, proposals, reviews, withdrawn = DESIGNS[name]
    sources = sources_of(process)
    reader = FakeDesigner(process.draft)
    extracted = extract_brief(
        reader, sources, process.objective, clock=lambda: 0.0
    ).value
    revisions = [extracted]
    for decision in (*process.decisions, *([OUT_OF_SCOPE] if withdrawn else [])):
        revisions.append(decide(revisions[-1], [decision]))
    design, confirmed, _, architect, reviewer = run_design(
        process,
        proposals,
        reviews,
        library_without_contracts(sources) if withdrawn else None,
    )
    return {
        "source_fingerprint": sources.fingerprint,
        "briefs": [_stored(brief) for brief in revisions],
        "confirmed": _stored(confirmed),
        "constraints": canonical_json(constraints_data(CATALOG, CAPS)),
        "design": _stored(design),
        "drafts": [_stored(revision.draft) for revision in design.revisions],
        "reviews": [_stored(revision.review) for revision in design.revisions],
        "requests": {
            "extract": _sent(reader),
            "architect": _sent(architect),
            "reviewer": _sent(reviewer),
        },
    }


if __name__ == "__main__":
    if BASELINE.exists():
        raise SystemExit("already recorded; it must not be replaced")
    BASELINE.write_text(
        json.dumps({name: record(name) for name in DESIGNS}, indent=1) + "\n"
    )
