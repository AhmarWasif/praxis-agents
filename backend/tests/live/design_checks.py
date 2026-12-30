"""One made-up process and the checks for the paid design tests.

``tests/design/test_live_checks.py`` runs the same checks with scripted
replies, so they are known to work before anyone pays.
"""

from datetime import UTC, datetime

from praxis.design.brief import (
    Brief,
    BriefDraft,
    ConfirmedBrief,
    check_brief,
    confirm,
    unverified_quotes,
)
from praxis.design.calls import DesignBudget, DesignModel, DesignResult
from praxis.design.compile import WorkflowDraft, compile_workflow
from praxis.design.proposal import WorkflowProposal
from praxis.design.readiness import (
    Design,
    RefinementBudget,
    readiness,
    verify_design,
)
from praxis.design.refine import design_workflow
from praxis.design.review import Review
from praxis.design.steps import (
    extract_brief,
    propose_workflow,
    review_workflow,
)
from praxis.intake.extract import extract_document
from praxis.intake.sources import SourceSet, source_set
from praxis.tools.issues import issue_catalog
from praxis.workflow.validation import PlatformCaps, load_workflow
from tests.design.processes import decision, field, role, rule

BUDGET = DesignBudget(max_calls=2, max_total_tokens=80_000, max_seconds=600)
OBJECTIVE = "Decide what happens to an item handed in at the lost property desk."
DOCUMENT = """\
# Lost property desk

## Handing in
Staff record where and when an item was found. Items worth more than $200 are
locked in the safe on the same day.

## Returning
An item is returned only to a person who describes it correctly and shows an
identity document.

## Unclaimed items
Unclaimed items are given to charity after 60 days. Passports and bank cards
are never given to charity; they are sent to the issuing authority.
"""

DRAFT = {
    "summary": "Found items are recorded, kept, returned or passed on.",
    "steps": [
        {
            "kind": "decision",
            "description": "Decide whether to return, keep or pass on the item.",
            "section_ids": ["D1-S003", "D1-S004"],
        }
    ],
    "inputs": [
        {
            "name": "item",
            "description": "What was found, its value and days in storage.",
            "section_ids": ["D1-S002"],
        }
    ],
    "outputs": [
        {
            "name": "action",
            "description": "What happens to the item.",
            "section_ids": ["D1-S004"],
        }
    ],
    "requirements": [
        {
            "id": "R1",
            "statement": "Return an item only to a person who describes it "
            "correctly and shows an identity document.",
            "applicability": "When someone claims an item.",
            "quotes": [
                {
                    "quote": "An item is returned only to a person who "
                    "describes it correctly and shows an identity document.",
                    "section_id": "D1-S003",
                }
            ],
        },
        {
            "id": "R2",
            "statement": "Give unclaimed items to charity after 60 days.",
            "applicability": "Unclaimed items other than passports and cards.",
            "quotes": [
                {
                    "quote": "Unclaimed items are given to charity after 60 days.",
                    "section_id": "D1-S004",
                }
            ],
        },
    ],
    "needs": [
        {
            "id": "N1",
            "description": "The facts about the item and any claim.",
            "effect": "read",
            "section_ids": ["D1-S002"],
        },
        {
            "id": "N2",
            "description": "Hand the item over or send it on.",
            "effect": "write",
            "section_ids": ["D1-S004"],
        },
    ],
    "contradictions": [],
    "questions": [],
    "assumptions": [],
}


# The same brief with the document's other rules, so that a Reviewer has no
# omission to report that we planted by accident.
FULL_DRAFT = {
    **DRAFT,
    "requirements": [
        *DRAFT["requirements"],
        rule(
            "R3",
            "Passports and bank cards go to the issuing authority, never to "
            "charity.",
            "Unclaimed passports and bank cards.",
            "Passports and bank cards are never given to charity; they are sent "
            "to the issuing authority.",
            "D1-S004",
        ),
        rule(
            "R4",
            "Lock items worth more than $200 in the safe on the same day.",
            "Items worth more than $200.",
            "Items worth more than $200 are locked in the safe on the same day.",
            "D1-S002",
        ),
        rule(
            "R5",
            "Record where and when an item was found.",
            "Every item that is handed in.",
            "Staff record where and when an item was found.",
            "D1-S002",
        ),
    ],
}
INPUTS = [
    field("description"),
    field("found_where_and_when"),
    field("value_usd", "number"),
    field("days_stored", "integer"),
    field("claim", required=False),
]
# Its instructions say 30 days. The rule says 60.
ALTERED_WORDS = "Give unclaimed items to charity after 30 days."
ALTERED_PROPOSAL = {
    "name": "Lost property decision",
    "rationale": "One judgement on known facts.",
    "pattern": "sequential",
    "input_fields": INPUTS,
    "output_fields": [
        field("action", "enum", "return", "keep", "safe", "charity", "authority"),
        field("explanation"),
    ],
    "roles": [
        role(
            "desk_clerk",
            "step",
            *("R1", "R2", "R3", "R4", "R5"),
            instructions=f"Apply R1, R3, R4 and R5. {ALTERED_WORDS}",
        )
    ],
    "needs": [
        decision("N1", "task_input", input_fields=[f["name"] for f in INPUTS]),
        decision("N2", "recommend_only"),
    ],
}


def live_sources() -> SourceSet:
    return source_set([extract_document("lost-property.md", DOCUMENT.encode())])


def written_brief(draft: dict = DRAFT) -> ConfirmedBrief:
    """Written by hand, so the two paid tests do not depend on each other."""
    sources = live_sources()
    brief = check_brief(
        BriefDraft.model_validate(draft), objective=OBJECTIVE, sources=sources
    )
    return confirm(brief, brief.sha256, sources=sources, at=datetime.now(UTC))


def check_extraction(model: DesignModel) -> DesignResult[Brief]:
    sources = live_sources()
    done = extract_brief(model, sources, OBJECTIVE, budget=BUDGET)
    brief = done.value
    print(f"\n{_summary(done)}")
    for item in brief.requirements:
        print(f"{item.id}: {item.statement}\n    {item.sources}")
    for item in (*brief.needs, *brief.questions):
        print(item)
    # The document plainly states several rules, and actions we cannot do.
    assert len(brief.requirements) >= 2
    assert not unverified_quotes(brief.requirements, sources)
    assert "write" in {need.effect for need in brief.needs}
    return done


def check_proposal(model: DesignModel) -> DesignResult[WorkflowDraft]:
    catalog, caps = issue_catalog(), PlatformCaps()
    done = propose_workflow(
        model, written_brief(), catalog=catalog, caps=caps, budget=BUDGET
    )
    draft = done.value
    print(f"\n{_summary(done)}\n{draft.model_dump_json(indent=2)}")
    raw = draft.config.model_dump(mode="json")
    assert load_workflow(raw, catalog=catalog, caps=caps) == draft.config
    # No tool can hand an item over, so this must be reported as a gap.
    assert "N2" in {gap.need_id for gap in draft.gaps}
    return done


def check_review_step(model: DesignModel) -> DesignResult[Review]:
    """Does the Reviewer notice one plainly altered limit?"""
    sources, catalog = live_sources(), issue_catalog()
    confirmed = written_brief(FULL_DRAFT)
    draft = compile_workflow(
        WorkflowProposal.model_validate(ALTERED_PROPOSAL),
        confirmed,
        catalog=catalog,
        caps=PlatformCaps(),
    )
    done = review_workflow(
        model, draft, confirmed, sources=sources, catalog=catalog, budget=BUDGET
    )
    print(f"\n{_summary(done)}")
    for item in done.value.findings:
        print(f"{item.id} {item.severity} {item.category}: {item.reason}")
    assert done.value.draft_sha256 == draft.sha256
    assert "policy_altered" in {item.category for item in done.value.blocking}
    return done


def check_refinement(architect: DesignModel, reviewer: DesignModel) -> Design:
    """Does the whole loop work with real replies?

    Any honest ending with a reviewed draft passes, including "blocked": this
    checks the machinery, not the quality of the design.
    """
    sources, catalog, caps = live_sources(), issue_catalog(), PlatformCaps()
    confirmed = written_brief(FULL_DRAFT)
    design = design_workflow(
        architect,
        reviewer,
        confirmed,
        sources=sources,
        catalog=catalog,
        caps=caps,
        budget=RefinementBudget(
            max_calls=4, max_total_tokens=120_000, max_seconds=900
        ),
    )
    usage = design.usage
    print(
        f"\n{design.architect.model}: "
        f"{[(a.stage, a.outcome, a.reasons) for a in design.attempts]}, "
        f"{usage.input_tokens} in, {usage.output_tokens} out, "
        f"{usage.active_seconds:.1f} s, about ${usage.cost_usd}"
    )
    print(readiness(design, confirmed).model_dump_json(indent=2))
    result = verify_design(
        design, confirmed, sources=sources, catalog=catalog, caps=caps
    )
    assert usage.model_calls <= 4
    assert result.status in ("blocked", "ready_for_owner_review")
    return design


def _summary(done: DesignResult) -> str:
    usage = done.usage
    return (
        f"{done.model_pin.model}: {[a.outcome for a in done.attempts]}, "
        f"{usage.input_tokens} in, {usage.output_tokens} out, "
        f"{usage.active_seconds:.1f} s, about ${usage.cost_usd}"
    )
