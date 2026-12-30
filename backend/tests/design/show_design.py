"""Watch a design being reviewed, revised and checked. No AI, no cost.

Usage, from backend/: python -m tests.design.show_design travel
                      python -m tests.design.show_design library

The documents and all model replies are made up; the code between them is real.
"""

import argparse

from praxis.design.readiness import DesignMismatch, verify_design
from tests.design.processes import LIBRARY, TRAVEL
from tests.design.reviews import (
    ALTERED_FINDING,
    CAPS,
    CATALOG,
    FIXED,
    OUT_OF_SCOPE,
    altered_proposal,
    finding,
    library_without_contracts,
    review,
    run_design,
    smaller_proposal,
)


def show(design, confirmed, sources) -> None:
    calls = ", ".join(f"{a.stage} {a.outcome}" for a in design.attempts)
    print(f"  Brief revision {confirmed.brief.revision}: {confirmed.brief_sha256[:12]}")
    print(f"  Calls ({len(design.attempts)} of 8): {calls}")
    for number, revision in enumerate(design.revisions, start=1):
        draft = revision.draft
        print(f"  Draft {number}: {draft.sha256[:12]}")
        if revision.review is None:
            print("    not reviewed")
            continue
        print(f"    review made for {revision.review.draft_sha256[:12]}")
        for item in revision.review.findings:
            print(f"    {item.id} {item.severity} {item.category}: {item.reason}")
            for quote in item.design_quotes:
                print(f'       in {quote.part}: "{quote.quote}"')
        for item in revision.review.resolutions:
            checks = ", ".join(item.checks)
            print(f"    {item.finding.id} resolved, says the Reviewer.")
            print(f"       Code confirmed only: {checks}")
    for item in design.result.draft.scope_decisions:
        sections = ", ".join(item.need.section_ids)
        print(f"  Out of scope: {item.need.id} {item.need.description} ({sections})")
        print(f'    Owner: "{item.decision}"')

    result = verify_design(
        design, confirmed, sources=sources, catalog=CATALOG, caps=CAPS
    )
    print(f"  STATUS: {result.status} (stopped: {design.stopped})")
    for item in result.blockers:
        print(f"    blocks: {item.kind} {item.ref}: {item.message}")
        print(f"       to be fixed by the {item.fixed_by}")
    for gap in result.needs_acceptance:
        print(f"    owner must accept: {gap.need_id} {gap.description} (by a person)")
    for item in result.advice:
        print(f"    advice: {item.id} {item.category}: {item.reason}")
    if result.status == "ready_for_owner_review":
        print("    This is not an approval.")


def show_travel() -> None:
    print("\nThe Architect changes a limit; the Reviewer objects; it is corrected.")
    advice = finding("case_undefined", reason="Nothing about trips of one day.")
    done = run_design(
        TRAVEL,
        [altered_proposal(), TRAVEL.proposal],
        [review(ALTERED_FINDING), review(advice, previous=[FIXED])],
    )
    show(*done[:3])


def show_library() -> None:
    print("\n1. The process needs a system that is not available.")
    first, old, sources, *_ = run_design(LIBRARY, [LIBRARY.proposal], [review()])
    show(first, old, sources)
    print("\n2. The owner takes that need out of scope and confirms the new brief.")
    print(f'  "{OUT_OF_SCOPE.text}"')
    new = library_without_contracts(sources)
    try:
        verify_design(first, new, sources=sources, catalog=CATALOG, caps=CAPS)
    except DesignMismatch as error:
        print(f"  The first design no longer counts: {error}.")
    print("\n3. A new design is made from the new brief.")
    second = run_design(LIBRARY, [smaller_proposal()], [review()], confirmed=new)
    show(*second[:3])


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("process", choices=("travel", "library"))
    chosen = parser.parse_args(arguments).process
    print("SCRIPTED MODELS: this shows the rules, not the quality of a review")
    show_travel() if chosen == "travel" else show_library()


if __name__ == "__main__":
    main()
