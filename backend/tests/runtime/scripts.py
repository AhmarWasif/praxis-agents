"""Fake-model scripts for the two fixture workflows.

Only the first role's facts are fixed. Every later reply is computed from the
handoffs in the request, so breaking context propagation breaks these runs.
"""

from typing import Any

from praxis.runtime.fake_model import FakeModel, Reply
from praxis.runtime.model import ModelRequest

VENDOR_INPUT = {"vendor_id": "V-204", "annual_spend": 150_000.0}
REFUND_INPUT = {"ticket_id": 7}


def delegate(to_role: str, task: str = "Do your part.") -> dict[str, Any]:
    return {"action": "delegate", "to_role": to_role, "task": task}


def handoff(findings: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "action": "handoff",
        "summary": "Work done.",
        "findings": findings,
        **extra,
    }


def finish(output: dict[str, Any]) -> dict[str, Any]:
    return {"action": "finish", "summary": "Run done.", "output": output}


def findings_from(request: ModelRequest, role: str) -> dict[str, Any]:
    """Latest findings a role reported, as seen in THIS request's context."""
    reports = [
        item.body.findings
        for item in request.handoffs
        if item.from_role == role and item.body.action == "handoff"
    ]
    return reports[-1]


# --- Vendor onboarding (sequential) ------------------------------------------


def assess_risk(request: ModelRequest) -> dict[str, Any]:
    missing = findings_from(request, "document_analyst")["missing_documents"]
    high = request.task_input["annual_spend"] > 100_000 and bool(missing)
    return handoff({"risk_level": "high" if high else "low"})


def decide_vendor(request: ModelRequest) -> dict[str, Any]:
    missing = findings_from(request, "document_analyst")["missing_documents"]
    risk = findings_from(request, "risk_assessor")["risk_level"]
    if missing:
        decision = "needs_information"
    else:
        decision = "reject" if risk == "high" else "approve"
    reason = f"Risk {risk}; missing: {', '.join(missing) or 'nothing'}."
    return finish({"decision": decision, "reason": reason})


def vendor_replies(missing: list[str]) -> dict[str, list[Reply]]:
    report = handoff(
        {"documents_complete": not missing, "missing_documents": missing},
        evidence=[
            {"kind": "task_input", "ref": "vendor_id", "note": "Vendor."}
        ],
    )
    return {
        "document_analyst": [report],
        "risk_assessor": [assess_risk],
        "decision_writer": [decide_vendor],
    }


# --- Refund review (coordinator) ---------------------------------------------


def apply_policy(request: ModelRequest) -> dict[str, Any]:
    days = findings_from(request, "evidence_investigator").get(
        "days_since_purchase"
    )
    within = days is not None and days <= 30
    return handoff({"within_policy": within, "needs_manager": not within})


def decide_refund(request: ModelRequest) -> dict[str, Any]:
    policy = findings_from(request, "policy_analyst")
    facts = findings_from(request, "evidence_investigator")
    outcome = "eligible" if policy["within_policy"] else "escalate"
    days = facts.get("days_since_purchase", "unknown")
    explanation = f"Days since purchase: {days}."
    return finish({"outcome": outcome, "explanation": explanation})


def refund_replies(days: int | None) -> dict[str, list[Reply]]:
    facts: dict[str, Any] = {"missing_details": []}
    if days is None:
        facts["missing_details"] = ["purchase date"]
    else:
        facts["days_since_purchase"] = days
    return {
        "case_manager": [
            delegate("evidence_investigator", "Establish the purchase date."),
            delegate("policy_analyst", "Apply the return window."),
            decide_refund,
        ],
        "evidence_investigator": [
            handoff(
                facts,
                evidence=[
                    {"kind": "task_input", "ref": "ticket_id", "note": "Case."}
                ],
            )
        ],
        "policy_analyst": [apply_policy],
    }


def refund_model_with_premature_finish() -> FakeModel:
    """The coordinator tries to finish before the required specialist."""
    replies = refund_replies(days=None)
    replies["case_manager"].insert(
        1, finish({"outcome": "ineligible", "explanation": "Guess."})
    )
    return FakeModel(replies)
