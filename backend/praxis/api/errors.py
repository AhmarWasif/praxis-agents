"""Why a request was not carried out. Replies hold codes, never free text."""

from praxis.api.views import Problem


class NotConfigured(Exception):
    """A server setting is missing or invalid."""


class NotFound(Exception):
    pass


class Busy(Exception):
    """Try again in a moment."""


class RequestRefused(Exception):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
