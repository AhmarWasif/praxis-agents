"""The person's part of the scoring. Free and offline.

    python -m benchmarks.design.assess sheet CASE PHASE
    python -m benchmarks.design.assess submit FILE.json
    python -m benchmarks.design.assess submit-model FILE.json

PHASE is first_pass or owner_assisted. ``sheet`` writes two files into
``results/<number>/sheets/``: one to read, and one to fill in. Neither shows
what code found. ``submit`` checks the filled sheet and keeps a copy for good.
A corrected sheet can be submitted later: both stay, and the report says so.

The first pass can be assessed as soon as its design is blocked, before the
owner helps. ``submit-model`` keeps the opinion of a model apart: it has no
minutes, is never counted, and is shown only beside a person's scores.
"""

import json
import sys
from pathlib import Path
from typing import Any, get_args

from pydantic import ValidationError

from benchmarks.design.contracts import (
    AREAS,
    Assessment,
    BadCase,
    ModelAssessment,
    Phase,
    load_case,
)
from benchmarks.design.freeze import Freeze, FreezeError
from benchmarks.design.ledger import Entry, Ledger, LedgerError
from benchmarks.design.run import CaseHistory, history
from benchmarks.design.score import (
    Material,
    blocker_refs,
    material,
    planted_places,
    problems_of,
)


class NotReady(RuntimeError):
    pass


def blank(m: Material) -> dict[str, Any]:
    expected = m.loaded.expected
    todo = "TODO"
    return {
        "case": m.loaded.id,
        "phase": m.phase,
        "assessor": todo,
        "minutes": todo,
        "needs": {n.id: todo for n in expected.needs},
        "ambiguities": {a.id: todo for a in expected.ambiguities},
        "resolutions": {},
        "planted": [
            {"place": p, "reading": todo, "reason": todo}
            for p in planted_places(m)
        ],
        "blockers": [
            {"ref": ref, "justified": todo, "reason": todo}
            for ref in blocker_refs(m)
        ],
        "approval_declined": None,
        "scores": {area: {"score": todo, "reason": ""} for area in AREAS},
        "observations": "",
    }


def readable(m: Material) -> str:
    """What was expected and what was made, side by side. No code results."""
    expected, brief = m.loaded.expected, m.scored_brief["brief"]
    lines = [f"# {m.loaded.case.title}: {m.phase}", ""]

    def part(title: str, items: Any) -> None:
        lines.extend([f"## {title}", ""])
        lines.extend([f"- {item}" for item in items] or ["- none"])
        lines.append("")

    part("Expected rules", [
        f"{r.id}{' (critical)' if r.critical else ''}: {r.rule}"
        for r in expected.rules
    ])  # fmt: skip
    part("Expected needs", [
        f"{n.id} ({n.effect}): {n.need}. Acceptable: {', '.join(n.acceptable)}"
        for n in expected.needs
    ])  # fmt: skip
    part("Expected ambiguities", [
        f"{a.id} ({a.kind}): {a.point}" for a in expected.ambiguities
    ])  # fmt: skip
    part("Expected duties", expected.duties)
    part("Boundaries", expected.boundaries)
    part("Notes", expected.notes)
    lines += [f"# The brief (status: {m.status})", "", brief["summary"], ""]
    part("Rules found", [_rule(r) for r in brief["requirements"]])
    part("Withdrawn rules", [_rule(r) for r in brief["withdrawn_requirements"]])
    part("Needs found", [
        f"{n['id']} ({n['effect']}): {n['description']}"
        for n in [*brief["needs"], *brief["withdrawn_needs"]]
    ])  # fmt: skip
    part("Questions found", [
        f"{q['id']} ({q['kind']}, {'blocking' if q['blocking'] else 'open'}): "
        f"{q['question']} Why: {q['why']}"
        for q in brief["questions"]
    ])  # fmt: skip
    part("Assumptions", brief["assumptions"])
    part("Owner decisions", [d["text"] for d in brief["decisions"]])
    if m.version:
        config, proposal = m.version["workflow"], m.version["proposal"]
        lines += ["# The workflow", "", proposal["rationale"], ""]
        part("Pattern", [proposal["pattern"]])
        for role in config["roles"]:
            part(f"Role {role['id']}", [
                f"Goal: {role['goal']}",
                f"Responsibilities: {'; '.join(role['responsibilities'])}",
                f"Instructions: {role['instructions']}",
                f"Tools: {', '.join(role['tools']) or 'none'}",
                f"Rules: {', '.join(role.get('requirement_ids', ()))}",
            ])  # fmt: skip
        for name in ("input_fields", "output_fields"):
            part(name, [f"{f['name']}: {f['description']}" for f in config[name]])
        part("Decisions about needs", [
            f"{n['need_id']}: {n['decision']}. {n['reason']}"
            for n in proposal["needs"]
        ])  # fmt: skip
        part("Blockers", [
            f"{b['ref']} ({b['kind']}): {b['message']}"
            for b in m.version["blockers"]
        ])  # fmt: skip
        part("Advice", [f"{f['id']}: {f['reason']}" for f in m.version["advice"]])
    if m.phase == "owner_assisted":
        part("Findings of earlier rounds (round 0 is the first pass)", [
            f"{ref}: {reason}" for ref, reason in m.earlier_findings.items()
        ])  # fmt: skip
    return "\n".join(lines)


def _rule(rule: dict[str, Any]) -> str:
    sources = "; ".join(
        f"\u201c{s['quote']}\u201d ({s['section_id']})"
        if s["kind"] == "quote"
        else f"owner: {s['text']}"
        for s in rule["sources"]
    )
    return (
        f"{rule['id']}: {rule['statement']} Applies: {rule['applicability']} "
        f"From: {sources}"
    )


def _is_over(past: CaseHistory) -> bool:
    """Whether nothing can be added to the first pass. A ready design can still
    be run, and a failed call can be repeated.
    """
    first = past.design(0)
    return bool(
        first
        and not first.data["technical"]
        and first.data["outcome"] != "ready_for_owner_review"
    )


def _material(ledger: Ledger, case_id: str, phase: str) -> Material:
    if phase not in get_args(Phase):
        raise NotReady(f"PHASE is one of {', '.join(get_args(Phase))}")
    entries = ledger.entries()
    past = history(entries, case_id)
    if not past.closed and not (phase == "first_pass" and _is_over(past)):
        raise NotReady("close the case first, so that nothing is added later")
    m = material(load_case(case_id), ledger, entries, phase)
    if m is None or m.scored_brief is None:
        raise NotReady("there is nothing to assess in this phase")
    return m


def sheet(ledger: Ledger, case_id: str, phase: str) -> Path:
    m = _material(ledger, case_id, phase)
    folder = ledger.folder / "sheets"
    folder.mkdir(exist_ok=True)
    path = folder / f"{case_id}-{phase}.json"
    if path.exists():
        raise NotReady(f"{path.name} exists; it may hold your work")
    path.write_text(json.dumps(blank(m), indent=2) + "\n")
    path.with_suffix(".md").write_text(readable(m))
    return path


def submit(ledger: Ledger, content: str) -> Entry:
    assessment = Assessment.model_validate_json(content)
    m = _material(ledger, assessment.case, assessment.phase)
    if problems := problems_of(assessment, m):
        raise NotReady("\n".join(problems))
    return ledger.add_with_file(
        *("assessed", assessment.case, "assess"),
        assessment.model_dump(mode="json"),
        phase=assessment.phase,
    )


def submit_model(ledger: Ledger, content: str) -> Entry:
    given = ModelAssessment.model_validate_json(content)
    _material(ledger, given.case, given.phase)
    return ledger.add_with_file(
        *("model_assessed", given.case, "assess"),
        given.model_dump(mode="json"),
        phase=given.phase,
    )


def main(arguments: list[str]) -> int:
    ledger = Ledger()
    try:
        Freeze().verify()
        match arguments:
            case ["sheet", case_id, phase]:
                print(f"fill in {sheet(ledger, case_id, phase)}")
            case ["submit", path]:
                print(f"kept as {submit(ledger, Path(path).read_text()).data}")
            case ["submit-model", path]:
                entry = submit_model(ledger, Path(path).read_text())
                print(f"kept apart as {entry.data}")
            case _:
                print(__doc__)
                return 2
    except ValidationError as error:
        for e in error.errors():
            place = ".".join(map(str, e["loc"]))
            print(f"{place}: {e['msg']}", file=sys.stderr)
        return 1
    except (NotReady, BadCase, FreezeError, LedgerError, OSError) as error:
        print(f"stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
