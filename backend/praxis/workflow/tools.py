"""Server-owned tool declarations. Descriptions only: no handlers.

A workflow config refers to tools by ID. It cannot define one. Real tools are
declared in ``praxis/tools/``, which also holds the code that runs them.
"""

from collections.abc import Iterable, Iterator
from typing import Literal, Self

from pydantic import StrictBool, model_validator

from praxis.workflow.fields import ContractModel, FieldSpec, NonEmptyStr, ToolId


class ToolDeclaration(ContractModel):
    id: ToolId
    description: NonEmptyStr
    parameters: tuple[FieldSpec, ...] = ()
    effect: Literal["read", "write"]
    requires_approval: StrictBool

    @model_validator(mode="after")
    def _check_declaration(self) -> Self:
        if self.effect == "write" and not self.requires_approval:
            raise ValueError("write tools must require approval")
        names = [parameter.name for parameter in self.parameters]
        if len(names) != len(set(names)):
            raise ValueError("parameter names must be unique")
        return self


class ToolCatalog:
    """The set of tools the server has registered."""

    def __init__(self, declarations: Iterable[ToolDeclaration] = ()) -> None:
        self._tools: dict[str, ToolDeclaration] = {}
        for tool in declarations:
            if tool.id in self._tools:
                raise ValueError(f"duplicate tool ID: {tool.id}")
            self._tools[tool.id] = tool

    def __contains__(self, tool_id: object) -> bool:
        return tool_id in self._tools

    def __iter__(self) -> Iterator[ToolDeclaration]:
        return iter(self._tools.values())

    def get(self, tool_id: str) -> ToolDeclaration:
        """Return a declaration, or raise ``KeyError`` if unregistered."""
        return self._tools[tool_id]
