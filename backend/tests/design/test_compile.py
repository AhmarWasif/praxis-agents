"""What a proposal may claim, and what code decides instead of the model."""

import copy

import pytest

from praxis.design.brief import ConfirmedBrief, OwnerDecision, confirm, decide
from praxis.design.compile import compile_workflow
from praxis.design.issues import DesignIssues
from praxis.design.proposal import WorkflowProposal
from praxis.tools.issues import issue_catalog
from praxis.workflow.config import minimum_steps
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import PlatformCaps, load_workflow
from tests.conftest import fictional_catalog
from tests.design.processes import (
    COMMENTS,
    GET_ISSUE,
    LIBRARY,
    NOW,
    TRAVEL,
    confirmed_of,
    decision,
    field,
    role,
    sources_of,
)

CATALOG = ToolCatalog([*issue_catalog(), *fictional_catalog()])
READ, WRITE = "tickets.read", "tickets.add_label"


@pytest.fixture(scope="module")
def confirmed():
    return {
        process.file_name: confirmed_of(process, sources_of(process))
        for process in (TRAVEL, LIBRARY)
    }


@pytest.fixture
def build(confirmed):
    """Compile a process after one change to its valid proposal."""

    def _build(process, change=lambda p: None, caps=PlatformCaps()):
        raw = copy.deepcopy(process.proposal)
        change(raw)
        return compile_workflow(
            WorkflowProposal.model_validate(raw),
            confirmed[process.file_name],
            catalog=CATALOG,
            caps=caps,
        )

    return _build


@pytest.fixture
def codes(build):
    def _codes(*args, **options):
        with pytest.raises(DesignIssues) as caught:
            build(*args, **options)
        return {issue.code for issue in caught.value.issues}

    return _codes


# --- What code supplies -------------------------------------------------------


@pytest.mark.parametrize("process", [TRAVEL, LIBRARY], ids=lambda p: p.file_name)
def test_code_supplies_policies_objective_and_provenance(
    build, confirmed, process
) -> None:
    draft, source = build(process), confirmed[process.file_name]
    assert draft.config.requirements == source.brief.requirements
    assert draft.config.objective == process.objective
    assert draft.brief_sha256 == source.brief_sha256
    assert draft.source_fingerprint == source.source_fingerprint
    # It passes the runtime's own gate again, from plain data.
    raw = draft.config.model_dump(mode="json")
    again = load_workflow(raw, catalog=CATALOG, caps=PlatformCaps())
    assert again == draft.config


def test_withdrawn_requirement_reaches_neither_workflow_nor_role(codes) -> None:
    sources = sources_of(TRAVEL)
    brief = confirmed_of(TRAVEL, sources).brief
    brief = decide(brief, [OwnerDecision(text="Not ours.", withdraws=["R1"])])
    confirmed = confirm(brief, brief.sha256, sources=sources, at=NOW)
    with pytest.raises(DesignIssues) as caught:
        compile_workflow(
            WorkflowProposal.model_validate(TRAVEL.proposal),
            confirmed,
            catalog=CATALOG,
            caps=PlatformCaps(),
        )
    assert {i.code for i in caught.value.issues} == {"unknown_requirement"}


@pytest.mark.parametrize(
    "extra", ["limits", "extra_approval_tools", "requirements", "objective"]
)
def test_the_model_has_no_way_to_set(extra) -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        WorkflowProposal.model_validate({**TRAVEL.proposal, extra: "x"})


# --- Needs, actions and tools -------------------------------------------------


def set_need(raw, index, *args, **options):
    name = raw["needs"][index]["need_id"]
    raw["needs"][index] = decision(name, *args, **options)


def swap_tool(raw, new):
    raw["roles"][1]["tools"] = [new]
    set_need(raw, 0, "tool", [new])


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda p: p["needs"].pop(), {"need_decision_missing"}),
        (
            lambda p: p["needs"].append(p["needs"][3]),
            {"need_decision_duplicate"},
        ),
        (
            lambda p: p["needs"].append(decision("N9", "unsupported")),
            {"unknown_need"},
        ),
        # N3 is an action: commenting on the issue.
        (
            lambda p: set_need(p, 2, "task_input", input_fields=["issue_number"]),
            {"action_not_covered"},
        ),
        (lambda p: set_need(p, 2, "tool", [GET_ISSUE]), {"action_not_covered"}),
        # N1 is information: the issue itself.
        (
            lambda p: set_need(p, 0, "recommend_only"),
            {"information_not_covered", "unjustified_tool"},
        ),
        (
            lambda p: set_need(p, 0, "task_input", input_fields=["ghost"]),
            {"unknown_input_field", "unjustified_tool"},
        ),
        (
            lambda p: set_need(p, 3, "unsupported", [GET_ISSUE]),
            {"inconsistent_decision"},
        ),
        (lambda p: set_need(p, 0, "tool"), {"inconsistent_decision", "unjustified_tool"}),
        (lambda p: swap_tool(p, "procurehub.order"), {"unregistered_tool"}),
        (
            lambda p: p["roles"][0].update(tools=["procurehub.order"]),
            {"unregistered_tool", "unjustified_tool"},
        ),
        (lambda p: p["roles"][1].update(tools=[]), {"tool_not_granted"}),
        (lambda p: p["roles"][0].update(tools=[READ]), {"unjustified_tool"}),
    ],
    ids=[
        "need ignored",
        "need decided twice",
        "need invented",
        "action met by an input",
        "action met by reading",
        "information only recommended",
        "input nobody supplies",
        "tools beside another decision",
        "tool decision without a tool",
        "invented connector",
        "invented connector for a role only",
        "tool given to nobody",
        "tool nothing calls for",
    ],
)
def test_refused_needs_and_tools(codes, change, expected) -> None:
    assert codes(LIBRARY, change) == expected


def grant(raw, need, *tools):
    set_need(raw, need, "tool", tools)
    raw["roles"][0]["tools"] = [WRITE]


def test_a_write_tool_is_granted_only_for_a_change(build, codes) -> None:
    """N1 is information, also if a reading tool covers it. N3 is a change."""
    for tools in ([WRITE], [GET_ISSUE, WRITE]):
        found = codes(LIBRARY, lambda raw: grant(raw, 0, *tools))
        assert "write_not_needed" in found
    draft = build(LIBRARY, lambda raw: grant(raw, 2, WRITE))
    assert WRITE in draft.config.allowed_tools
    assert [gap.need_id for gap in draft.gaps] == ["N4"]


def test_a_reading_tool_that_needs_approval_is_refused(confirmed) -> None:
    """There is no such step, and the role would just never be offered it."""
    secret = ToolDeclaration(
        id="tickets.read_secret",
        description="Read a secret.",
        effect="read",
        requires_approval=True,
    )
    raw = copy.deepcopy(LIBRARY.proposal)
    set_need(raw, 0, "tool", [secret.id])
    raw["roles"][1]["tools"] = [secret.id]
    with pytest.raises(DesignIssues) as caught:
        compile_workflow(
            WorkflowProposal.model_validate(raw),
            confirmed[LIBRARY.file_name],
            catalog=ToolCatalog([*CATALOG, secret]),
            caps=PlatformCaps(),
        )
    assert {i.code for i in caught.value.issues} == {"tool_needs_approval"}


def test_gaps_stay_visible(build) -> None:
    gaps = {g.need_id: (g.decision, g.description) for g in build(LIBRARY).gaps}
    assert gaps == {
        "N3": ("recommend_only", "Comment the outcome on the issue."),
        "N4": ("unsupported", "Order a contract in ProcureHub."),
    }
    assert build(LIBRARY).config.allowed_tools == (GET_ISSUE, COMMENTS)


# --- Roles and requirements ---------------------------------------------------


@pytest.mark.parametrize(
    ("process", "change", "expected"),
    [
        (
            TRAVEL,
            lambda p: p["roles"][0].update(position="coordinator"),
            {"wrong_position"},
        ),
        (
            LIBRARY,
            lambda p: p["roles"][1].update(position="coordinator"),
            {"wrong_position", "unused_role", "missing_handoff_fields"},
        ),
        (
            TRAVEL,
            lambda p: p["roles"][1].update(requirement_ids=["R1", "R2"]),
            {"requirement_not_given", "unassigned_requirement"},
        ),
        (
            TRAVEL,
            lambda p: p["roles"][0].update(instructions="Apply R3, R4 and R1."),
            {"requirement_not_given"},
        ),
        (
            TRAVEL,
            lambda p: p["roles"][0].update(requirement_ids=["R3", "R4", "R9"]),
            {"unknown_requirement"},
        ),
        (TRAVEL, lambda p: p.update(roles=[]), {"invalid_structure"}),
        (
            TRAVEL,
            lambda p: p["roles"][0].update(handoff_fields=[]),
            {"missing_handoff_fields"},
        ),
        (
            TRAVEL,
            lambda p: p["output_fields"].append(field("choice", "enum")),
            {"invalid_structure"},
        ),
    ],
    ids=[
        "coordinator in a sequence",
        "two coordinators",
        "requirement given to nobody",
        "text mentions a hidden requirement",
        "invented requirement",
        "no roles",
        "nothing to hand on",
        "enum without values",
    ],
)
def test_refused_structure(codes, process, change, expected) -> None:
    found = codes(process, change)
    if process is LIBRARY:  # follow-on problems may or may not be listed
        assert "wrong_position" in found <= expected
    else:
        assert found == expected


def test_number_that_is_not_in_the_brief_is_pointed_out(build) -> None:
    def change(raw):
        raw["roles"][1]["instructions"] = "Apply R1 up to $1,500, R2 above $5,000."

    (note,) = build(TRAVEL, change).notes
    assert (note.code, note.subject) == ("number_not_in_brief", "request_router")
    assert "5000" in note.message and "1500" not in note.message


# --- Limits -------------------------------------------------------------------


@pytest.mark.parametrize("process", [TRAVEL, LIBRARY], ids=lambda p: p.file_name)
def test_limits_allow_every_role_once_within_the_caps(build, process) -> None:
    config, caps = build(process).config, PlatformCaps()
    limits = config.limits
    for name in type(limits).model_fields:
        assert getattr(limits, name) <= getattr(caps, name)
    tools = sum(len(role.tools) for role in config.roles)
    steps = max(minimum_steps(config), len(config.roles))
    assert limits.max_steps >= steps
    assert limits.max_model_calls >= steps + tools
    assert limits.max_tool_calls >= tools
    for item in config.roles:
        assert item.max_model_calls_per_step >= len(item.tools) + 1


@pytest.mark.parametrize(
    ("cap", "least"),
    [
        ("max_steps", 5),  # lead, reviewer, lead, reviewer, lead
        ("max_model_calls", 7),  # and one more to read each tool's result
        ("max_tool_calls", 2),
    ],
)
def test_caps_too_low_for_the_shortest_path(build, codes, cap, least) -> None:
    exact = build(LIBRARY, caps=PlatformCaps(**{cap: least})).config
    assert getattr(exact.limits, cap) == least
    assert codes(LIBRARY, caps=PlatformCaps(**{cap: least - 1})) == {
        "path_exceeds_caps"
    }


def one_role(raw, size):
    """One role with two tools and about ``size`` bytes of instructions."""
    lead, *others = raw["roles"]
    raw["pattern"] = "sequential"
    lead["position"] = "step"
    lead["tools"] = sorted({t for r in others for t in r["tools"]})
    lead["requirement_ids"] = sorted(
        {n for r in raw["roles"] for n in r["requirement_ids"]}
    )
    lead["instructions"] = "word " * (size // 5)
    raw["roles"] = [lead]
    for need in raw["needs"]:
        if need.get("role_ids"):
            need["role_ids"] = [lead["id"]]


def test_a_long_prompt_sent_again_after_each_tool_leaves_room(build) -> None:
    """Benchmark 01: 25,000 tokens for a step whose prompt of about 7,500 was
    sent three times. The third reply was cut off, and nothing was left.
    """
    limits = build(LIBRARY, lambda raw: one_role(raw, 14_000)).config.limits
    prompts = 7_463 + 7_722 + 7_993
    correction = 7_993 + 8_192
    assert limits.max_total_tokens >= prompts + 8_192 + correction + 8_192


def test_tokens_grow_with_text_and_tools_up_to_the_cap(build) -> None:
    def tokens(size, tools=2, caps=PlatformCaps()):
        def change(raw):
            one_role(raw, size)
            if not tools:
                raw["roles"][0]["tools"] = []
                for need in raw["needs"]:
                    if need["decision"] == "tool":
                        need |= decision(need["need_id"], "unsupported")

        return build(LIBRARY, change, caps).config.limits.max_total_tokens

    assert tokens(1_000, tools=0) < tokens(1_000) < tokens(20_000)
    assert tokens(120_000) == PlatformCaps().max_total_tokens  # never above
    assert tokens(1_000, caps=PlatformCaps(max_total_tokens=40_000)) == 40_000


def test_a_design_that_cannot_fit_is_refused_before_it_runs(confirmed) -> None:
    """Under the first rule this was accepted, and could only fail in a run."""
    raw = copy.deepcopy(LIBRARY.proposal)
    one_role(raw, 14_000)

    def made(rule):
        return compile_workflow(
            WorkflowProposal.model_validate(raw),
            confirmed[LIBRARY.file_name],
            catalog=CATALOG,
            caps=PlatformCaps(max_total_tokens=25_000),
            limits_rule=rule,
        )

    assert made(1).config.limits.max_total_tokens == 25_000
    with pytest.raises(DesignIssues) as caught:
        made(2)
    assert {issue.code for issue in caught.value.issues} == {"path_exceeds_caps"}


def test_a_draft_remembers_how_its_limits_were_calculated(confirmed) -> None:
    def made(**options):
        return compile_workflow(
            WorkflowProposal.model_validate(TRAVEL.proposal),
            confirmed["travel.md"],
            catalog=CATALOG,
            caps=PlatformCaps(),
            **options,
        )

    old, new = made(limits_rule=1), made()
    assert (old.limits_rule, new.limits_rule) == (None, 2)
    assert "limits_rule" not in old.model_dump(mode="json")
    assert old.config.limits.max_total_tokens == 50_000  # 25,000 for each step


def test_long_role_text_counts_toward_the_token_limit(codes) -> None:
    def change(raw):
        raw["roles"][0]["instructions"] = "word " * 60_000

    assert codes(TRAVEL, change) == {"path_exceeds_caps"}


def test_too_many_roles(codes) -> None:
    def change(raw):
        raw["roles"][1:1] = [
            role(f"extra_{n}", "step", fields=[field("x")]) for n in range(20)
        ]

    assert codes(TRAVEL, change) == {"path_exceeds_caps"}


def test_a_changed_brief_is_not_a_confirmed_one(confirmed) -> None:
    good = confirmed["travel.md"]
    other = good.brief.model_copy(update={"summary": "Something else."})
    with pytest.raises(ValueError, match="not the revision"):
        ConfirmedBrief(**{**dict(good), "brief": other})
