"""Builds the report from saved files only. The same files always give the
same report. No model, no database, no clock.

Usage, from backend/: python -m benchmarks.design.report
"""

import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from benchmarks.design.contracts import (
    AREAS,
    CASE_IDS,
    HELD_OUT,
    MUST_RUN,
    NUMBER,
    Assessment,
    LoadedCase,
    ModelAssessment,
    load_case,
)
from benchmarks.design.freeze import (
    ADMISSION_LIMIT_USD,
    DESIGN_MODEL,
    Freeze,
    FreezeError,
)
from benchmarks.design.ledger import Entry, Ledger, LedgerError
from benchmarks.design.run import history, spent
from benchmarks.design.score import (
    Check,
    Material,
    checks,
    material,
    verdict,
)

_PHASES = (("first_pass", "First pass"), ("owner_assisted", "Owner-assisted"))


@dataclass(frozen=True)
class Outcome:
    case: str
    phase: str
    material: Material | None  # None: this phase never took place
    assessment: Assessment | None
    submissions: int
    verdict: str
    assessed_late: bool = False  # after the owner had already helped

    @property
    def checks(self) -> tuple[Check, ...]:
        """Shown only once a person has scored, so as not to influence them."""
        if self.material is None or (
            self.assessment is None and self.material.scored_brief
        ):
            return ()
        if self.verdict == "not_executed":
            return ()
        return checks(self.material, self.assessment)


def outcomes(
    cases: Mapping[str, LoadedCase], ledger: Ledger
) -> tuple[Outcome, ...]:
    """Two for every case, including those that were never started."""
    entries, found = ledger.entries(), []
    for case_id in CASE_IDS:
        for phase, _ in _PHASES:
            given = [
                e
                for e in entries
                if (e.kind, e.case, e.data.get("phase"))
                == ("assessed", case_id, phase)
            ]
            last = given and Assessment.model_validate(
                ledger.read(given[-1].data["file"], given[-1].data["sha256"])
            )
            m = (
                material(cases[case_id], ledger, entries, phase)
                if case_id in cases
                else None
            )
            if m:
                result = verdict(m, last or None)
            elif phase == "first_pass":
                result = "not_executed"
            else:
                # The owner may have helped without a design coming of it.
                began = any(
                    e.case == case_id and e.data.get("phase") == phase
                    for e in entries
                )
                result = "unfinished" if began else "no_round"
            late = phase == "first_pass" and any(
                e.kind == "sent"
                and e.case == case_id
                and e.data.get("phase") == "owner_assisted"
                and given
                and e.n < given[0].n
                for e in entries
            )
            found.append(
                Outcome(
                    *(case_id, phase, m, last or None, len(given), result),
                    assessed_late=late,
                )
            )
    return tuple(found)


def _table(head: tuple[str, ...], rows: list[tuple[Any, ...]]) -> list[str]:
    def line(cells: tuple[Any, ...]) -> str:
        text = (str(c).replace("|", "/").replace("\n", " ") for c in cells)
        return f"| {' | '.join(text)} |"

    return [line(head), "|" + "---|" * len(head), *map(line, rows), ""]


def _usage(entries: list[Entry]) -> dict[str, Any]:
    used = [e.data["usage"] for e in entries if "usage" in e.data]
    known, extra = spent(tuple(entries))
    return {
        "calls": sum(u["model_calls"] for u in used),
        "input": sum(u["input_tokens"] for u in used),
        "output": sum(u["output_tokens"] for u in used),
        "cost": known,
        "extra": extra,
        "incomplete": sum(u["incomplete_calls"] for u in used),
        "model_seconds": sum(u["model_seconds"] for u in used),
        "total_seconds": sum(u["total_seconds"] for u in used),
    }


def _money(value: Decimal) -> str:
    return f"${value:.4f}"


def build(
    cases: Mapping[str, LoadedCase], ledger: Ledger, frozen: Mapping[str, str]
) -> str:
    entries = ledger.entries()
    all_outcomes = outcomes(cases, ledger)
    lines = [
        f"# Design benchmark {NUMBER}",
        "",
        f"{len(CASE_IDS)} processes, each designed once. This shows what happened once. It "
        "is not a measurement of reliability, and not an evaluation of how "
        "approved workflows behave (Phase 5).",
        "",
        "## Setup",
        "",
        f"- Model for designs: {DESIGN_MODEL.model}, {DESIGN_MODEL.effort} "
        "effort",
        f"- Implementation manifest: `{frozen['implementation_sha256']}`",
        f"- Dataset manifest: `{frozen['dataset_sha256']}`",
        f"- Log: {len(entries)} entries, unbroken; last entry "
        f"`{entries[-1].sha256 if entries else 'none'}`",
        f"- {_reconciled(entries)}",
        "",
    ]
    if unlisted := ledger.unlisted_files():
        lines += [f"**Files that are not in the log:** {', '.join(unlisted)}", ""]
    for phase, title in _PHASES:
        lines += _results(title, [o for o in all_outcomes if o.phase == phase])
    lines += _scores(all_outcomes)
    lines += _opinions(all_outcomes, ledger)
    lines += _failed(all_outcomes)
    lines += _attempts(entries)
    lines += _stopped_by_budget(entries)
    lines += _costs(entries)
    lines += _runs(entries)
    lines += [
        "## Limits of this benchmark",
        "",
        "- One attempt per case. Another attempt could end differently.",
        "- One person scored, and also acted as the owner.",
        "- Only the held-out cases "
        f"({', '.join(HELD_OUT)}) were unknown to whoever wrote the prompts. The "
        "others were used in benchmark 01, whose results led to changes. They "
        "show whether known problems are fixed, and nothing about new processes.",
        "- Code compares words and IDs. It cannot tell whether a statement "
        "follows from its quote.",
        "- Costs are estimates from list prices. An invoice can differ, and "
        "the admission limit cannot stop a task in progress.",
        "- The drafts between two revisions of one design are not shown by the "
        "API and not kept here.",
        "",
    ]
    return "\n".join(lines)


def _reconciled(entries: tuple[Entry, ...]) -> str:
    done = [e for e in entries if e.kind == "reconciled"]
    if not done or any(
        e.kind in ("sent", "created", "ended") and e.n > done[-1].n
        for e in entries
    ):
        return "**Not compared with the database since the last step**"
    last = done[-1]
    wrong = {
        name: last.data[name]
        for name in ("not_in_log", "not_in_database", "not_ended")
        if last.data[name]
    }
    if wrong:
        return f"**The log and the database differ:** {json.dumps(wrong)}"
    return f"The log matches the database: {last.data['jobs']} jobs"


def _results(title: str, found: list[Outcome]) -> list[str]:
    rows, happened = [], [o for o in found if o.verdict != "no_round"]
    for o in found:
        status = o.material.status if o.material else "-"
        ran = (o.material and o.material.run_outcome) or "-"
        minor = [
            c.name
            for c in o.checks
            if c.kind == "information" and c.result == "fail"
        ]
        verdict_text = o.verdict.replace("_", " ")
        if o.verdict == "no_round":
            verdict_text = "no owner round"
        rows.append((o.case, status, verdict_text, ran, ", ".join(minor) or "-"))
    passed = sum(o.verdict.startswith("pass") for o in happened)
    return [
        f"## {title}",
        "",
        f"{passed} of {len(happened)} passed."
        if happened
        else "No case had an owner round.",
        "",
        *_table(("Case", "Status", "Verdict", "Run", "Minor points"), rows),
    ]


def _scores(found: tuple[Outcome, ...]) -> list[str]:
    rows = []
    for o in found:
        if not o.assessment:
            continue
        scores = [o.assessment.scores[area].score for area in AREAS]
        again = f" (corrected {o.submissions - 1}x)" if o.submissions > 1 else ""
        rows.append(
            (
                f"{o.case}, {o.phase}{again}",
                *("n/a" if s is None else s for s in scores),
                o.assessment.minutes,
            )
        )
    head = ("Case", *(a.replace("_", " ") for a in AREAS), "minutes")
    lines = [
        "## Scores by a person",
        "",
        "2 = sound, 1 = minor point, 0 = material correction needed.",
        "",
        *_table(head, rows),
    ]
    for o in found:
        if o.assessed_late:
            lines.append(
                f"- **{o.case}, first pass:** scored after the owner had helped."
            )
        if o.assessment:
            lines += [
                f"- **{o.case}, {area.replace('_', ' ')} ({s.score}):** {s.reason}"
                for area in AREAS
                if (s := o.assessment.scores[area]).score in (0, 1)
            ]
            if o.assessment.approval_declined:
                lines.append(
                    f"- **{o.case}, approval declined:** "
                    f"{o.assessment.approval_declined}"
                )
            if o.assessment.observations:
                lines.append(f"- {o.case}: {o.assessment.observations}")
    return [*lines, ""]


def _opinions(found: tuple[Outcome, ...], ledger: Ledger) -> list[str]:
    """Shown only once a person has scored, so as not to influence them."""
    scored = {(o.case, o.phase) for o in found if o.assessment}
    rows, hidden = [], 0
    for e in ledger.entries():
        if e.kind != "model_assessed":
            continue
        if (e.case, e.data["phase"]) not in scored:
            hidden += 1
            continue
        given = ModelAssessment.model_validate(
            ledger.read(e.data["file"], e.data["sha256"])
        )
        scores = [given.scores[area].score for area in AREAS]
        rows.append(
            (
                *(f"{given.case}, {given.phase}", given.model),
                *("n/a" if s is None else s for s in scores),
            )
        )
    if not rows and not hidden:
        return []
    head = ("Case", "Model", *(a.replace("_", " ") for a in AREAS))
    return [
        "## Opinions of models",
        "",
        "Not scores. They count in no verdict and no total.",
        "",
        *([f"{hidden} not shown: no person has scored that phase yet.", ""]
          if hidden else []),
        *_table(head, rows),
    ]  # fmt: skip


def _failed(found: tuple[Outcome, ...]) -> list[str]:
    rows = [
        (f"{o.case}, {o.phase}", c.kind, c.name, c.detail or "-")
        for o in found
        for c in o.checks
        if c.result in ("fail", "not_done")
    ]
    count = sum(c.result == "pass" for o in found for c in o.checks)
    skipped = sum(c.result == "not_applicable" for o in found for c in o.checks)
    return [
        "## Checks by code that did not pass",
        "",
        f"{count} checks passed, {len(rows)} did not, {skipped} did not apply.",
        "",
        *_table(("Case", "Kind", "Check", "Detail"), rows),
    ]


def _attempts(entries: tuple[Entry, ...]) -> list[str]:
    rows = []
    for e in entries:
        if e.kind == "ended":
            outcome = e.data["outcome"] + (
                " (technical)" if e.data["technical"] else ""
            )
        elif e.kind == "not_admitted":
            outcome = "not admitted: over the limit"
        elif e.kind == "closed":
            outcome = f"closed: {e.data['reason']}"
        elif e.kind == "sent" and not any(
            x.kind == "ended" and x.n > e.n for x in entries
        ):
            outcome = "**never ended**"
        else:
            continue
        usage = e.data.get("usage", {})
        rows.append(
            (
                *(e.n, e.case, e.step or "-", e.data.get("phase") or "-", outcome),
                usage.get("model_calls", "-"),
                _money(Decimal(usage["cost_usd"])) if usage else "-",
            )
        )
    head = ("Entry", "Case", "Step", "Phase", "Outcome", "Calls", "Cost")
    return ["## Every attempt", "", *_table(head, rows)]


def _stopped_by_budget(entries: tuple[Entry, ...]) -> list[str]:
    """Steps that were refused and never carried out afterwards."""
    last = {(e.case, e.step): e for e in entries if e.kind == "not_admitted"}
    rows = [
        (
            *(e.case, e.step),
            *(
                _money(Decimal(e.data[name]))
                for name in ("spent_usd", "allowance_usd", "reserve_usd")
            ),
        )
        for e in last.values()
        if not any(
            (x.kind, x.case, x.step) == ("sent", e.case, e.step) and x.n > e.n
            for x in entries
        )
    ]
    head = ("Case", "Step", "Spent", "Allowed for lost calls", "Reserved")
    return [
        "## Not carried out because of the budget",
        "",
        *(_table(head, rows) if rows else ["None.", ""]),
    ]


def _costs(entries: tuple[Entry, ...]) -> list[str]:
    def row(name: str, mine: list[Entry]) -> tuple[Any, ...]:
        u = _usage(mine)
        return (
            *(name, u["calls"], f"{u['input']:,}", f"{u['output']:,}"),
            *(_money(u["cost"]), u["incomplete"], _money(u["extra"])),
            *(f"{u['model_seconds']:.1f}", f"{u['total_seconds']:.1f}"),
        )

    rows = [
        row(case_id, [e for e in entries if e.case == case_id])
        for case_id in CASE_IDS
    ]
    rows += [
        row(f"all: {step}", [e for e in entries if e.step == step])
        for step in ("extract", "design", "run")
    ]
    head = (
        *("Case", "Calls", "Input tokens", "Output tokens", "Estimated cost"),
        *("Incomplete calls", "Allowed for them", "Model s", "Total s"),
    )
    return [
        "## Cost, tokens and time",
        "",
        f"No new paid task was admitted beyond an estimate of "
        f"${ADMISSION_LIMIT_USD}. That is not a spending ceiling.",
        "",
        *_table(head, [*rows, row("**Total**", list(entries))]),
    ]


def _runs(entries: tuple[Entry, ...]) -> list[str]:
    rows = []
    for case_id in MUST_RUN:
        runs = history(entries, case_id).of("run")
        done = bool(runs) and runs[-1].data["outcome"] == "succeeded"
        rows.append((case_id, "met" if done else "**not met**"))
    return [
        "## Phase 4: a finished run of three different processes",
        "",
        *_table(("Case", "Criterion"), rows),
    ]


def main() -> int:
    ledger = Ledger()
    try:
        frozen = Freeze().verify()
        cases = {name: load_case(name) for name in CASE_IDS}
        text = build(cases, ledger, frozen)
    except (FreezeError, LedgerError, OSError) as error:
        print(f"stopped: {error}", file=sys.stderr)
        return 1
    path = ledger.folder / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
