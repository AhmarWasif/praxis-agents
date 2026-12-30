"""What the server decides about a new run, and a request cannot."""

from dataclasses import dataclass

from praxis.api.errors import NotConfigured
from praxis.claude import model_pin
from praxis.runtime.state import ModelPin, ToolScope
from praxis.settings import model_options, tool_settings
from praxis.tools.server import server_catalog, server_scope
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps


@dataclass(frozen=True)
class RunTerms:
    """What every new run is pinned to. Holds no key and no token."""

    model_pin: ModelPin
    tool_scope: ToolScope
    catalog: ToolCatalog
    caps: PlatformCaps


def run_terms() -> RunTerms:
    try:
        tools = tool_settings()
        return RunTerms(
            model_pin(model_options()),
            server_scope(tools),
            server_catalog(tools),
            PlatformCaps(),
        )
    except ValueError:  # includes pydantic's ValidationError
        raise NotConfigured from None
