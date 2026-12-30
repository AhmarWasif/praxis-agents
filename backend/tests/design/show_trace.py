"""Follow one requirement from its document to a finished run. No AI, no cost.

Usage, from backend/: python -m tests.design.show_trace travel R5
                      python -m tests.design.show_trace library R1

The documents and all model replies are made up; the code between them is real.
"""

import argparse
import json

from praxis.design.brief import review_notes
from praxis.design.trace import BrokenTrace
from tests.design.processes import PROCESSES, run_process


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("process", choices=PROCESSES)
    parser.add_argument("requirement", nargs="?", default="R1")
    chosen = parser.parse_args(arguments)
    done = run_process(PROCESSES[chosen.process])
    brief, draft, state = done.confirmed.brief, done.draft, done.state
    try:
        trace = done.trace(chosen.requirement)
    except BrokenTrace as error:
        active = ", ".join(item.id for item in brief.requirements)
        raise SystemExit(f"{error}; this brief has {active}") from None

    print("SCRIPTED MODELS: this shows the links, not the quality of a design\n")
    print("1. SOURCE")
    for source in trace.sources:
        if source.section_id is None:
            print(f'   Owner decision: "{source.text}"')
            continue
        path = " > ".join(source.heading_path)
        place = source.locator.model_dump(exclude_none=True)
        print(f"   {source.document}, {source.section_id}, {path}, {place}")
        print(f"   Quote: {json.dumps(source.text)}")
    print(f"\n2. BRIEF, revision {brief.revision}, {done.confirmed.brief_sha256[:12]}")
    print(f"   {trace.requirement.id}: {trace.requirement.statement}")
    print(f"   Applies: {trace.requirement.applicability}")
    print(f"\n3. WORKFLOW '{draft.config.name}', {draft.config_sha256[:12]}")
    print(f"   Pattern: {draft.config.orchestration.pattern}")
    print(f"   Given to: {', '.join(trace.roles)}")
    print("\n4. RUN")
    for item in trace.citations:
        print(f"   Cited by {item.role} in {item.where}: {item.note}")
    if not trace.citations:
        print("   Not cited in this run")
    print(f"   Final result: {json.dumps(state.output)}")
    print("   A citation is a valid reference, not proof of compliance.")
    print("\nNOT COVERED BY THIS WORKFLOW")
    for gap in draft.gaps:
        print(f"   {gap.need_id} {gap.decision}: {gap.description}")
    print("\nFOR THE OWNER TO LOOK AT")
    notes = (*review_notes(brief, done.sources), *draft.notes)
    for note in {(n.code, n.subject): n for n in notes}.values():
        print(f"   {note.code} {note.subject}: {note.message}")


if __name__ == "__main__":
    main()
