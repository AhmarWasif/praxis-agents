"""A small workflow whose one role may propose labels and comments."""

from praxis.runtime.approval import decide
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT
from praxis.tools.sandbox import Effect, sandbox_dispatcher
from tests.tools.scripts import call, comment, issue

LABELS = ("bug", "priority-high")
LABEL = call(ADD_LABELS, issue_number=12, labels=["priority-high"])
COMMENT = call(CREATE_COMMENT, issue_number=12, body="Exports are blocked.")


def action_config(**limits):
    return {
        "schema_version": "1",
        "name": "Issue clerk",
        "objective": "Record what was found on the issue.",
        "input_fields": [
            {
                "name": "issue_number",
                "type": "integer",
                "description": "The issue.",
            }
        ],
        "output_fields": [
            {"name": "done", "type": "string", "description": "What was done."}
        ],
        "roles": [
            {
                "id": "clerk",
                "goal": "Update the issue.",
                "responsibilities": ["Propose the update"],
                "instructions": "Propose it, then say what happened.",
                "tools": ["github.get_issue", ADD_LABELS, CREATE_COMMENT],
                "max_model_calls_per_step": 6,
            }
        ],
        "orchestration": {"pattern": "sequential", "steps": ["clerk"]},
        "allowed_tools": ["github.get_issue", ADD_LABELS, CREATE_COMMENT],
        "limits": {
            "max_steps": 1,
            "max_model_calls": 6,
            "max_tool_calls": 4,
            "max_total_tokens": 40_000,
            "max_duration_seconds": 300,
            **limits,
        },
    }


class MemoryEffects:
    def __init__(self):
        self.all = []

    def add(self, action):
        content = dict(action.arguments)
        number = content.pop("issue_number")
        effect = Effect(
            len(self.all) + 1,
            action.tool_id,
            number,
            content,
            "2026-12-02T10:00:00Z",
        )
        self.all.append((action.run_id, effect))

    def of_run(self, run_id):
        return tuple(effect for owner, effect in self.all if owner == run_id)


def sandbox_with_actions(effects, name="sandbox", labels=LABELS):
    return sandbox_dispatcher(
        [issue()], {12: [comment()]}, name=name, effects=effects, labels=labels
    )


def owner_says(store, run_id, *, approve):
    """What the database does with a decision, for a store in memory."""
    state = store.load(run_id)
    state, event = decide(
        state, state.pending.action.action_id, approve=approve
    )
    store.save(state, [event])
    return state
