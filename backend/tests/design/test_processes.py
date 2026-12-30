"""From two unrelated documents to two finished runs, with the same code."""

import pytest

from praxis.design.trace import BrokenTrace, trace_requirement
from tests.design.processes import LIBRARY, PROCESSES, TRAVEL, run_process
from tests.design.show_trace import main


@pytest.fixture(scope="module")
def done():
    return {name: run_process(process) for name, process in PROCESSES.items()}


def test_different_documents_give_different_workflows_that_run(done) -> None:
    travel, library = done["travel"], done["library"]
    a, b = travel.draft.config, library.draft.config
    assert a.orchestration.pattern == "sequential"
    assert b.orchestration.pattern == "coordinator"
    assert not {role.id for role in a.roles} & {role.id for role in b.roles}
    assert (a.allowed_tools, len(b.allowed_tools)) == ((), 2)
    assert a.input_fields != b.input_fields and a.output_fields != b.output_fields
    assert travel.draft.config_sha256 != library.draft.config_sha256

    assert travel.state.status == library.state.status == "succeeded"
    assert travel.state.output["decided_by"] == "nobody_yet"
    assert library.state.output["outcome"] == "ask_legal"
    assert library.state.usage.tool_calls == 2


def test_requirement_is_traced_from_quote_to_final_decision(done) -> None:
    trace = done["travel"].trace("R2")
    (source,) = trace.sources
    assert (source.document, source.section_id) == ("travel.md", "D1-S002")
    assert source.heading_path == ("Conference travel", "Budget")
    lines = TRAVEL.document.split("\n")
    place = source.locator
    assert source.text in "\n".join(lines[place.first - 1 : place.last])
    assert trace.roles == ("request_router",)
    assert [(c.role, c.where) for c in trace.citations] == [
        ("request_router", "final result")
    ]


def test_owner_decision_is_traced_as_such(done) -> None:
    trace = done["travel"].trace("R5")
    assert trace.sources[0].section_id is None
    assert trace.sources[0].text == TRAVEL.decisions[1].text
    assert trace.citations[-1].where == "final result"


def test_requirement_that_was_not_cited_says_so(done) -> None:
    # The trip is abroad, so only R3 was applied.
    assert done["travel"].trace("R4").citations == ()


def test_records_that_do_not_belong_together_give_no_trace(done) -> None:
    travel, library = done["travel"], done["library"]
    records = {
        "sources": travel.sources,
        "confirmed": travel.confirmed,
        "draft": travel.draft,
        "state": travel.state,
    }
    assert trace_requirement("R1", **records)
    for name in records:
        with pytest.raises(BrokenTrace):
            trace_requirement(
                "R1", **{**records, name: getattr(library, name)}
            )
    with pytest.raises(BrokenTrace, match="has no R9"):
        trace_requirement("R9", **records)


@pytest.mark.parametrize("name", PROCESSES)
def test_trace_command(name, capsys) -> None:
    main([name, "R1"])
    out = capsys.readouterr().out
    for expected in ("SOURCE", "Quote:", "not proof of compliance", "NOT COVERED"):
        assert expected in out


def test_platform_code_knows_nothing_about_these_processes() -> None:
    """Made-up names from the documents must not appear in praxis/."""
    from pathlib import Path

    import praxis

    code = "".join(
        file.read_text().lower()
        for file in Path(praxis.__file__).parent.rglob("*.py")
    )
    for word in ("procurehub", "travel", "licence", "refund", "escalat"):
        assert word not in code, word
    assert "ProcureHub" in LIBRARY.document
