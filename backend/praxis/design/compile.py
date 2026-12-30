"""Turns a proposal and a confirmed brief into a checked workflow.

No model is involved. Code copies in the requirements, the objective and the
limits, checks what the proposal claims, and then passes the result through
``load_workflow``, the only way into the runtime.
"""

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

from pydantic import Field

from praxis.design.brief import (
    BriefNeed,
    ConfirmedBrief,
    ScopeDecision,
    content_sha256,
    open_question_notes,
)
from praxis.design.grounding import numbers
from praxis.design.issues import DesignIssueCode, DesignIssues, Issue, Note
from praxis.design.proposal import (
    NeedDecision,
    ProposedRole,
    WorkflowProposal,
)
from praxis.workflow.config import (
    ExecutionLimits,
    WorkflowConfig,
    config_sha256,
)
from praxis.workflow.fields import ContractModel, NonEmptyStr, is_empty
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import (
    PlatformCaps,
    WorkflowValidationError,
    load_workflow,
)

# Placeholders until real runs have been measured.
CALLS_PER_STEP = 3  # one to act and two to correct itself
CALLS_PER_TOOL = 2
SPARE_STEPS = 2  # one more delegation for a coordinator
SECONDS_PER_STEP = 150
MIN_SECONDS_PER_CALL = 10

# How the token limit is calculated. A draft keeps the number of its rule, so
# that one made by an older rule can still be rebuilt exactly.
#   1: the same for every step, whatever the step has to send
#   2: from what each role sends, counted again in each of its calls
LIMITS_RULE = 2
RULE_1_TOKENS_PER_STEP = 25_000
RULE_1_MIN_TOKENS_PER_CALL = 3_000

# The runtime's own text and the reply schema, in every call. With the role's
# text at 3 bytes per token this gave 7,454 tokens for a real prompt of 7,463.
TOKENS_PER_PROMPT = 1_600
TOKENS_PER_TOOL_REQUEST = 200


class Allowance(NamedTuple):
    """Tokens for what is not known before a run."""

    task_input: int
    handoff: int  # each earlier step's report
    tool_result: int
    reply: int  # the decision that ends a step


# Without these a run is not worth starting.
LEAST = Allowance(1_000, 1_000, 1_000, 4_000)
# Room for long inputs. The reply is the most that a run asks a model for.
AMPLE = Allowance(2_000, 4_000, 4_000, 8_192)


class Gap(ContractModel):
    """Something the process needs and this workflow will not do itself."""

    need_id: str
    description: NonEmptyStr
    # recommend_only: a person will act, if the owner accepts that.
    # unsupported: nothing covers it, which blocks the design.
    decision: Literal["recommend_only", "unsupported"]
    reason: NonEmptyStr


class WriteRequests(ContractModel):
    """What a workflow may ask the owner to change, and for which need.

    The owner accepts this when approving the design. It permits no change:
    each exact action still needs its own approval while the workflow runs.
    """

    need_id: str
    description: NonEmptyStr
    tools: tuple[str, ...]
    role_ids: tuple[str, ...]


class WorkflowDraft(ContractModel):
    """Valid and runnable, but neither reviewed nor approved by anyone."""

    proposal: WorkflowProposal  # what it was built from
    config: WorkflowConfig
    config_sha256: str
    brief_sha256: str
    source_fingerprint: str
    constraints_sha256: str  # the tools and caps it was built for
    gaps: tuple[Gap, ...]
    scope_decisions: tuple[ScopeDecision, ...]
    notes: tuple[Note, ...]
    # Set by the owner in an edit. Left out if code calculated them.
    owner_limits: ExecutionLimits | None = Field(
        default=None, exclude_if=is_empty
    )
    # Which rule calculated or checked the limits. Left out for rule 1, so that
    # drafts stored before rule 2 keep their hashes.
    limits_rule: Literal[2] | None = Field(default=None, exclude_if=is_empty)

    @property
    def sha256(self) -> str:
        """Covers everything above. The configuration's own hash does not: a
        need can change from unsupported to recommend_only without it.
        """
        return content_sha256(self.model_dump(mode="json"))


def write_requests(
    draft: WorkflowDraft,
    confirmed: ConfirmedBrief,
    tools: Iterable[ToolDeclaration],
) -> tuple[WriteRequests, ...]:
    """``tools`` are the ones the design was made with."""
    writing = {tool.id for tool in tools if tool.effect == "write"}
    described = {need.id: need.description for need in confirmed.brief.needs}
    found = []
    for item in draft.proposal.needs:
        used = [name for name in item.tools if name in writing]
        if used:
            found.append(
                WriteRequests(
                    need_id=item.need_id,
                    description=described[item.need_id],
                    tools=used,
                    role_ids=[
                        role.id
                        for role in draft.config.roles
                        if set(used) & set(role.tools)
                    ],
                )
            )
    return tuple(found)


def constraints_data(catalog: ToolCatalog, caps: PlatformCaps) -> list[Any]:
    """Every tool and limit a design may rely on, as plain data to store."""
    tools = {tool.id: tool.model_dump(mode="json") for tool in catalog}
    return [tools, caps.model_dump(mode="json")]


def constraints_sha256(catalog: ToolCatalog, caps: PlatformCaps) -> str:
    """The whole catalog counts: a new tool may close a gap."""
    return content_sha256(constraints_data(catalog, caps))


def compile_workflow(
    proposal: WorkflowProposal,
    confirmed: ConfirmedBrief,
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
    limits: ExecutionLimits | None = None,
    limits_rule: int = LIMITS_RULE,
) -> WorkflowDraft:
    """Raises ``DesignIssues`` with everything that is wrong.

    ``limits`` are the owner's, if they set any. No model can choose them.
    ``limits_rule`` is given only to rebuild a stored draft.
    """
    brief = confirmed.brief
    needs = {need.id: need for need in brief.needs}
    issues = [
        *_check_positions(proposal),
        *_check_needs(proposal, needs, catalog),
        *_check_grants(proposal),
        *_check_mentions(proposal),
    ]
    chosen = None
    if proposal.roles:
        tokens = (
            _tokens_by_step(proposal, brief.requirements)
            if limits_rule == 1
            else _tokens_by_content(proposal, brief.requirements, catalog)
        )
        least = _least_path(proposal, tokens[0])
        issues += [
            _issue(
                "path_exceeds_caps",
                "roles",
                f"running every role once needs {name} of {value}, above the "
                f"platform cap of {getattr(caps, name)}; use fewer roles",
            )
            for name, value in least.items()
            if value > getattr(caps, name)
        ]
        chosen = _limits(proposal, least, tokens[1], caps)
        if limits:
            chosen = limits.model_dump()
            issues += [
                _issue(
                    "limit_too_low",
                    f"limits.{name}",
                    f"running every role once needs at least {value}",
                )
                for name, value in least.items()
                if value > chosen[name]
            ]

    config = None
    try:
        config = load_workflow(
            _raw_config(proposal, confirmed, chosen), catalog=catalog, caps=caps
        )
    except WorkflowValidationError as error:
        # Do not report the same problem twice.
        known = {issue.code for issue in issues}
        if "path_exceeds_caps" in known:
            known.add("limit_too_low")
        issues += [
            Issue(**dict(issue))
            for issue in error.issues
            if issue.code not in known
        ]
    if issues or config is None:
        raise DesignIssues(issues)

    return WorkflowDraft(
        proposal=proposal,
        config=config,
        config_sha256=config_sha256(config),
        brief_sha256=confirmed.brief_sha256,
        source_fingerprint=confirmed.source_fingerprint,
        constraints_sha256=constraints_sha256(catalog, caps),
        gaps=tuple(
            Gap(
                need_id=item.need_id,
                description=needs[item.need_id].description,
                decision=item.decision,
                reason=item.reason,
            )
            for item in proposal.needs
            if item.decision in ("recommend_only", "unsupported")
        ),
        scope_decisions=brief.scope_decisions,
        notes=(
            *_number_notes(proposal, confirmed),
            *_simplicity_notes(proposal),
            *open_question_notes(brief),
        ),
        owner_limits=limits,
        limits_rule=None if limits_rule == 1 else limits_rule,
    )


# --- Building the configuration ------------------------------------------------------


def _raw_config(
    proposal: WorkflowProposal,
    confirmed: ConfirmedBrief,
    limits: dict[str, int] | None,
) -> dict[str, Any]:
    brief = confirmed.brief
    if proposal.pattern == "sequential":
        orchestration = {
            "pattern": "sequential",
            "steps": [role.id for role in proposal.roles],
        }
    else:
        specialists = [r for r in proposal.roles if r.position == "specialist"]
        orchestration = {
            "pattern": "coordinator",
            "coordinator": next(
                (r.id for r in proposal.roles if r.position == "coordinator"),
                "missing",
            ),
            "specialists": [role.id for role in specialists],
            "required_specialists": [r.id for r in specialists if r.must_report],
        }
    granted = [tool for role in proposal.roles for tool in role.tools]
    return {
        "schema_version": "1",
        "name": proposal.name,
        "objective": brief.objective,
        "input_fields": _fields(proposal.input_fields),
        "output_fields": _fields(proposal.output_fields),
        "requirements": [r.model_dump(mode="json") for r in brief.requirements],
        "roles": [
            {
                "id": role.id,
                "goal": role.goal,
                "responsibilities": list(role.responsibilities),
                "instructions": role.instructions,
                "tools": list(role.tools),
                "handoff_fields": _fields(role.handoff_fields),
                "requirement_ids": list(role.requirement_ids),
                "max_model_calls_per_step": _calls_per_step(role),
            }
            for role in proposal.roles
        ],
        "orchestration": orchestration,
        "allowed_tools": list(dict.fromkeys(granted)),
        "limits": limits or {},
    }


def _fields(fields: tuple) -> list[dict[str, Any]]:
    return [field.model_dump(mode="json") for field in fields]


def _calls_per_step(role: ProposedRole) -> int:
    return CALLS_PER_STEP + CALLS_PER_TOOL * len(role.tools)


def _least_path(proposal: WorkflowProposal, tokens: int) -> dict[str, int]:
    """What it takes for every role to act once, using each of its tools once
    and making no mistakes. More than ``load_workflow`` asks for, which counts
    only the roles that must take part.
    """
    roles = proposal.roles
    steps = len(roles)
    calls = sum(1 + len(role.tools) for role in roles)
    if proposal.pattern == "coordinator":
        # One turn to start, then out and back for each specialist.
        specialists = sum(role.position == "specialist" for role in roles)
        steps = 1 + 2 * specialists
        calls += specialists
    return {
        "max_steps": steps,
        "max_model_calls": calls,
        "max_tool_calls": sum(len(role.tools) for role in roles),
        "max_total_tokens": tokens,
        "max_duration_seconds": calls * MIN_SECONDS_PER_CALL,
    }


def _tokens_by_content(
    proposal: WorkflowProposal, requirements: tuple, catalog: ToolCatalog
) -> tuple[int, int]:
    """The least that every role needs to act once, and an ample amount with
    room for one correction in each step. Both are estimates.
    """
    rules = {item.id: _size(item) for item in requirements}
    tools = {tool.id: _size(tool) for tool in catalog}
    output = sum(_size(field) for field in proposal.output_fields)

    def prompt(role: ProposedRole) -> int:
        """What every call of this role sends, whatever has happened so far."""
        text = _size(role) + sum(rules.get(n, 0) for n in role.requirement_ids)
        text += sum(tools.get(name, 0) for name in role.tools)
        if not role.handoff_fields:
            text += output  # the role that finishes
        return TOKENS_PER_PROMPT + text // 3

    # Every activation: the role's prompt, and the tools it uses in it.
    path = [(prompt(role), len(role.tools)) for role in proposal.roles]
    spare = 0
    if proposal.pattern == "coordinator":
        back = [
            (prompt(role), 0)
            for role in proposal.roles
            if role.position != "specialist"
        ]
        specialists = sum(r.position == "specialist" for r in proposal.roles)
        path += back * specialists
        spare = SPARE_STEPS

    def step(place: int, size: int, uses: int, room: Allowance) -> tuple[int, int]:
        """All calls of one activation, and one correction at its end. Each
        call sends everything again, with the tool results so far.
        """
        first = size + room.task_input + place * room.handoff
        last = first + uses * (room.tool_result + TOKENS_PER_TOOL_REQUEST)
        calls = (first + last) * (uses + 1) // 2
        calls += uses * TOKENS_PER_TOOL_REQUEST + room.reply
        return calls, last + 2 * room.reply

    least = sum(
        step(place, *one, LEAST)[0] for place, one in enumerate(path)
    )
    ample = [sum(step(place, *one, AMPLE)) for place, one in enumerate(path)]
    # Never less strict than rule 1 about what is worth starting.
    least = max(least, _tokens_by_step(proposal, requirements)[0])
    return least, sum(ample) + spare * max(ample)


def _tokens_by_step(
    proposal: WorkflowProposal, requirements: tuple
) -> tuple[int, int]:
    """Rule 1. Its limit is only for drafts that were made with it."""
    path = _least_path(proposal, 0)
    texts = {item.id: item.model_dump_json() for item in requirements}
    size = max(
        len(role.model_dump_json().encode())
        + sum(len(texts.get(n, "").encode()) for n in role.requirement_ids)
        for role in proposal.roles
    )
    steps = path["max_steps"]
    if proposal.pattern == "coordinator":
        steps += SPARE_STEPS
    return (
        # The longest role's text, at 3 bytes per token, in every call.
        path["max_model_calls"] * (RULE_1_MIN_TOKENS_PER_CALL + size // 3),
        steps * RULE_1_TOKENS_PER_STEP,
    )


def _size(item: ContractModel) -> int:
    return len(item.model_dump_json().encode())


def _limits(
    proposal: WorkflowProposal,
    least: dict[str, int],
    tokens: int,
    caps: PlatformCaps,
) -> dict[str, int]:
    """Room for corrections, never below the least path nor above a cap."""
    steps = least["max_steps"]
    if proposal.pattern == "coordinator":
        steps += SPARE_STEPS
    wanted = {
        "max_steps": steps,
        "max_model_calls": 2 * least["max_model_calls"] + 2,
        "max_tool_calls": 3 * least["max_tool_calls"],
        "max_total_tokens": tokens,
        "max_duration_seconds": SECONDS_PER_STEP * steps,
    }
    return {
        name: min(max(wanted[name], least[name]), getattr(caps, name))
        for name in ExecutionLimits.model_fields
    }


# --- Checking the proposal --------------------------------------------------


def _issue(code: DesignIssueCode, path: str, message: str) -> Issue:
    return Issue(code=code, path=path, message=message)


def _check_positions(proposal: WorkflowProposal) -> list[Issue]:
    count = Counter(role.position for role in proposal.roles)
    if proposal.pattern == "sequential":
        fits = not count["coordinator"] and not count["specialist"]
        message = "every role of a sequential workflow is a 'step'"
    else:
        fits = count["coordinator"] == 1 and not count["step"]
        message = "use exactly one 'coordinator'; all others are 'specialist'"
    return [] if fits else [_issue("wrong_position", "roles", message)]


def _check_needs(
    proposal: WorkflowProposal, needs: dict[str, BriefNeed], catalog: ToolCatalog
) -> list[Issue]:
    """Every need has one decision, and the decision really covers it."""
    decided = Counter(item.need_id for item in proposal.needs)
    issues = [
        _issue("need_decision_missing", "needs", f"{name} has no decision")
        for name in needs
        if name not in decided
    ]
    issues += [
        _issue("need_decision_duplicate", "needs", f"{name} is decided twice")
        for name, count in decided.items()
        if count > 1
    ]
    fields = {field.name for field in proposal.input_fields}
    for index, item in enumerate(proposal.needs):
        path = f"needs.{index}"
        need = needs.get(item.need_id)
        if need is None:
            message = f"the brief has no need {item.need_id!r}"
            issues.append(_issue("unknown_need", path, message))
            continue
        if bool(item.tools) != (item.decision == "tool") or (
            bool(item.input_fields) != (item.decision == "task_input")
        ):
            message = (
                "list tools for the decision 'tool' and input_fields for "
                "'task_input'; leave both empty otherwise"
            )
            issues.append(_issue("inconsistent_decision", path, message))
        issues += [
            _issue(
                "unknown_input_field",
                f"{path}.input_fields",
                f"the workflow has no input field {name!r}",
            )
            for name in item.input_fields
            if name not in fields
        ]
        issues += _check_coverage(path, item, need, catalog)
    return issues


def _check_coverage(
    path: str, item: NeedDecision, need: BriefNeed, catalog: ToolCatalog
) -> list[Issue]:
    issues = []
    effects = set()
    for name in item.tools:
        if name not in catalog:
            message = f"the server has no tool {name!r}"
            issues.append(_issue("unregistered_tool", f"{path}.tools", message))
            continue
        tool = catalog.get(name)
        effects.add(tool.effect)
        if tool.effect == "write" and need.effect != "write":
            # Also beside a reading tool that does cover the need.
            message = (
                f"{name} changes something outside, but {need.id} is only "
                "information"
            )
            issues.append(_issue("write_not_needed", f"{path}.tools", message))
        if tool.effect == "read" and tool.requires_approval:
            # A role would never be offered it, without any error.
            message = f"{name} needs an approval step that does not exist"
            issues.append(_issue("tool_needs_approval", f"{path}.tools", message))
    if item.decision == "unsupported":
        return issues
    if need.effect == "write":
        # Being told about something, or reading it, does not do it.
        covered = item.decision == "recommend_only" or "write" in effects
        if not covered:
            message = (
                f"{need.id} changes something outside the workflow; reading or "
                "being given data does not do that. Use 'recommend_only' if a "
                "person will act, otherwise 'unsupported'"
            )
            issues.append(_issue("action_not_covered", path, message))
    elif item.decision == "recommend_only" or (
        item.decision == "tool" and effects == {"write"}
    ):
        message = (
            f"{need.id} is information; it needs a reading tool, a task input "
            "or 'unsupported'"
        )
        issues.append(_issue("information_not_covered", path, message))
    return issues


def _check_grants(proposal: WorkflowProposal) -> list[Issue]:
    """Tools are granted because a need calls for them, and for no other
    reason.
    """
    justified = {tool for item in proposal.needs for tool in item.tools}
    granted = {tool for role in proposal.roles for tool in role.tools}
    issues = [
        _issue("tool_not_granted", "needs", f"no role may use {name!r}")
        for name in sorted(justified - granted)
    ]
    for index, role in enumerate(proposal.roles):
        issues += [
            _issue(
                "unjustified_tool",
                f"roles.{index}.tools",
                f"no need is decided by {name!r}",
            )
            for name in role.tools
            if name not in justified
        ]
    return issues


def _role_text(role: ProposedRole) -> str:
    return "\n".join((role.goal, *role.responsibilities, role.instructions))


def _check_mentions(proposal: WorkflowProposal) -> list[Issue]:
    """A role is never told to apply a requirement it will not see."""
    return [
        _issue(
            "requirement_not_given",
            f"roles.{index}",
            f"its text mentions {name}, which is not in its requirement_ids",
        )
        for index, role in enumerate(proposal.roles)
        for name in sorted(set(re.findall(r"\bR\d+\b", _role_text(role))))
        if name not in role.requirement_ids
    ]


def _number_notes(
    proposal: WorkflowProposal, confirmed: ConfirmedBrief
) -> list[Note]:
    """Numbers a role is told that the brief does not contain: possibly a
    changed policy. Changes without a number are not noticed.
    """
    brief = confirmed.brief.model_dump(
        mode="json", exclude={"previous_sha256", "source_fingerprint", "revision"}
    )
    # What was withdrawn no longer counts as part of the brief.
    for name in ("withdrawn_requirements", "withdrawn_needs", "questions"):
        del brief[name]
    known = _all_numbers(brief)
    notes = []
    for role in proposal.roles:
        if extra := numbers(_role_text(role)) - known:
            message = f"not in the brief: {', '.join(sorted(extra))}"
            notes.append(
                Note(code="number_not_in_brief", subject=role.id, message=message)
            )
    return notes


def _simplicity_notes(proposal: WorkflowProposal) -> list[Note]:
    notes = [
        Note(
            code="role_without_rules_or_tools",
            subject=role.id,
            message="it applies no requirement and uses no tool; is it needed?",
        )
        for role in proposal.roles
        if not role.requirement_ids and not role.tools
    ]
    lead, *others = sorted(proposal.roles, key=lambda r: r.position)
    if proposal.pattern == "coordinator" and len(others) == 1:
        message = "it has one specialist, so there is nothing to choose between"
        notes.append(
            Note(code="one_specialist", subject=lead.id, message=message)
        )
    return notes


def _all_numbers(value: Any) -> set[str]:
    if isinstance(value, str):
        return numbers(value)
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return set().union(*map(_all_numbers, value))
    return set()
