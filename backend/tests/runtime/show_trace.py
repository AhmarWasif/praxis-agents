"""Print a real engine run driven by the FAKE model. No AI, no network.

Usage, from backend/: python -m tests.runtime.show_trace sequential
                      python -m tests.runtime.show_trace coordinator
                      python -m tests.runtime.show_trace triage
                      python -m tests.runtime.show_trace triage-coordinated

The two triage runs read made-up issues through the sandbox tools.
"""

import argparse
import json

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.store import InMemoryRunStore
from praxis.workflow.validation import PlatformCaps
from tests.conftest import FIXTURES, fictional_catalog
from tests.runtime import scripts
from tests.tools import scripts as triage

PATTERNS = ["sequential", "coordinator", "triage", "triage-coordinated"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pattern", choices=PATTERNS)
    pattern = parser.parse_args().pattern
    tools, catalog = None, fictional_catalog()
    if pattern.startswith("triage"):
        tools = triage.sandbox()
        catalog, task_input = tools.catalog, triage.TRIAGE_INPUT
        if pattern == "triage":
            name, replies = "issue_triage.json", triage.triage_replies()
        else:
            name = "issue_triage_coordinated.json"
            replies = triage.coordinated_replies()
        model = FakeModel(replies)
    elif pattern == "sequential":
        name, task_input = "vendor_onboarding.json", scripts.VENDOR_INPUT
        model = FakeModel(scripts.vendor_replies(missing=["tax form"]))
    else:
        name, task_input = "refund_review.json", scripts.REFUND_INPUT
        model = scripts.refund_model_with_premature_finish()

    store = InMemoryRunStore()
    engine = Engine(model, store, tools=tools)
    queued = engine.start(
        json.loads((FIXTURES / name).read_text()),
        task_input,
        catalog=catalog,
        caps=PlatformCaps(),
    )
    engine.run(queued.run_id)
    state = store.load(queued.run_id)

    print(f"FAKE MODEL RUN: {state.config.name} ({pattern})\n\nEVENTS")
    for event in store.events(state.run_id):
        details = json.dumps(event.details) if event.details else ""
        print(
            f"{event.sequence:>3} step {event.step} "
            f"{event.role or '-':<22} {event.type:<21} {details}"
        )
    print("\nHANDOFFS")
    for item in state.handoffs:
        print(item.model_dump_json(indent=2))
    print("\nFINAL RUN STATE (config and handoffs omitted)")
    print(state.model_dump_json(indent=2, exclude={"config", "handoffs"}))


if __name__ == "__main__":
    main()
