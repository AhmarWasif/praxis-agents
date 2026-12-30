"""Scripted Reviewer replies and complete designs. No AI."""

import copy

from praxis.design.brief import OwnerDecision, confirm, decide
from praxis.design.fake_model import FakeDesigner
from praxis.design.refine import design_workflow
from praxis.tools.issues import issue_catalog
from praxis.workflow.validation import PlatformCaps
from tests.design.processes import (
    LIBRARY,
    NOW,
    TRAVEL,
    confirmed_of,
    sources_of,
)

CATALOG, CAPS = issue_catalog(), PlatformCaps()
LISTS = (
    *("requirement_ids", "need_ids", "role_ids", "output_fields"),
    *("source_quotes", "design_quotes"),
)


def finding(category, **evidence):
    empty = {name: [] for name in LISTS}
    return {"reason": f"Seen: {category}.", "category": category} | empty | evidence


def in_design(part, quote):
    return {"part": part, "quote": quote}


def in_source(section, quote):
    return {"section_id": section, "quote": quote}


def answer(name, status="resolved", **evidence):
    empty = {n: [] for n in ("requirement_ids", "need_ids", "design_quotes")}
    return {"finding_id": name, "reason": "Compared.", "status": status} | (
        empty | evidence
    )


def review(*findings, previous=(), missing=()):
    """A reply that answers for every section it is asked about."""

    def reply(request):
        return {
            "uncited_sections": [
                {
                    "section_id": name,
                    "reason": "Read.",
                    "has_missing_rule": name in missing,
                }
                for name in request.data["uncited_sections"]
            ],
            "previous_findings": list(previous),
            "findings": list(findings),
        }

    return reply


# --- Travel: the Architect changes a limit, and then corrects it --------------

ALTERED = "Apply R1 up to $2,000, then R2 and R5."


def altered_proposal(text=ALTERED):
    proposal = copy.deepcopy(TRAVEL.proposal)
    proposal["roles"][1]["instructions"] = text
    return proposal


ALTERED_FINDING = finding(
    "policy_altered",
    reason="R1 says $1,500, not $2,000.",
    requirement_ids=["R1"],
    role_ids=["request_router"],
    design_quotes=[in_design("request_router", "Apply R1 up to $2,000")],
)
FIXED = answer(
    "F1",
    design_quotes=[in_design("request_router", "Apply R1 and R2 and R5.")],
)

# --- Library: one need nothing can cover, until the owner takes it out of scope ---

OUT_OF_SCOPE = OwnerDecision(
    text="Purchasing orders support contracts itself. Not part of this workflow.",
    withdraws=["N4"],
)


def library_without_contracts(sources):
    old = confirmed_of(LIBRARY, sources)
    brief = decide(old.brief, [OUT_OF_SCOPE])
    return confirm(brief, brief.sha256, sources=sources, at=NOW)


def smaller_proposal():
    proposal = copy.deepcopy(LIBRARY.proposal)
    proposal["needs"].pop()
    return proposal


def run_design(process, proposals, reviews, confirmed=None, **options):
    """Returns the design, its inputs, and both fakes."""
    sources = sources_of(process)
    confirmed = confirmed or confirmed_of(process, sources)
    architect, reviewer = FakeDesigner(*proposals), FakeDesigner(*reviews)
    options = {"sleep": lambda _: None, "clock": lambda: 0.0} | options
    design = design_workflow(
        architect,
        reviewer,
        confirmed,
        sources=sources,
        catalog=CATALOG,
        caps=CAPS,
        **options,
    )
    return design, confirmed, sources, architect, reviewer
