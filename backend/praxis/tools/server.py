"""The tools this server uses, chosen by its settings and never by a request."""

from praxis.runtime.state import ToolScope
from praxis.settings import ToolSettings, github_settings
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.github import GitHubIssues, github_dispatcher, live_scope
from praxis.tools.actions import action_catalog
from praxis.tools.issues import issue_catalog
from praxis.tools.sandbox import DEMO_SCOPE, EffectLog, demo_dispatcher
from praxis.workflow.tools import ToolCatalog


def server_scope(settings: ToolSettings) -> ToolScope:
    """What new runs are pinned to. Needs no token."""
    if settings.mode == "live":
        return live_scope(settings.repository)
    return DEMO_SCOPE


def server_catalog(settings: ToolSettings) -> ToolCatalog:
    """What new runs may use. Live mode has no tool that writes."""
    return issue_catalog() if settings.mode == "live" else action_catalog()


def connect_tools(
    settings: ToolSettings, effects: EffectLog | None = None
) -> ToolDispatcher:
    """The tools themselves, for the worker. Live mode needs the token.

    ``effects`` is where the sandbox keeps what it was made to write. Without
    it, the sandbox only reads. Live mode always only reads.
    """
    if settings.mode == "live":
        github = github_settings()
        return github_dispatcher(GitHubIssues(github.token, github.repository))
    return demo_dispatcher(effects)
