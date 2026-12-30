"""Shared building blocks: base model, ID formats and declared data fields.

A ``FieldSpec`` lets a workflow declare the shape of its own data (inputs,
outputs, handoff findings, tool parameters) without anyone writing Python.
"""

from collections.abc import Sequence
from typing import Annotated, Any, Literal, NotRequired, Self, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    TypeAdapter,
    model_validator,
)


class ContractModel(BaseModel):
    """Base for all contracts: unknown fields are rejected.

    ``frozen`` blocks attribute reassignment only. It is NOT deep immutability:
    a dict held by a frozen model can still be edited in place. Durable
    immutable snapshots are the job of the persistence layer (Milestone 3.5).
    """

    model_config = ConfigDict(
        frozen=True, extra="forbid", hide_input_in_errors=True
    )


NonEmptyStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]
# Lowercase snake_case names, e.g. "risk_assessor".
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
]
# Namespaced tool names, e.g. "namespace.operation".
ToolId = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", max_length=128
    ),
]

def is_none(value: object) -> bool:
    """As ``is_empty``, for a new field whose default is ``None``."""
    return value is None


def is_empty(value: object) -> bool:
    """For ``Field(exclude_if=is_empty)``, on fields added after Phase 3.

    An unused new field is then left out when saving. Older workflows keep
    their exact text and hash, by which saved runs find their snapshot.
    """
    return not value


FieldType = Literal[
    "string", "integer", "number", "boolean", "enum", "string_list"
]


class FieldSpec(ContractModel):
    """One named, typed piece of data. Deliberately flat: no nested objects."""

    name: Identifier
    type: FieldType
    description: NonEmptyStr
    required: StrictBool = True
    allowed_values: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _check_allowed_values(self) -> Self:
        if self.type == "enum" and not self.allowed_values:
            raise ValueError("enum fields need at least one allowed value")
        if self.type != "enum" and self.allowed_values:
            raise ValueError("allowed_values is only valid for enum fields")
        return self


_PYTHON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": Annotated[float, Field(allow_inf_nan=False)],
    "boolean": bool,
    "string_list": list[str],
}


def validate_payload(
    fields: Sequence[FieldSpec], payload: object
) -> dict[str, Any]:
    """Check a payload against declared fields and return it.

    Raises ``pydantic.ValidationError`` for missing, extra or wrongly typed
    values. Nothing is coerced: "5" is not an integer. An optional field may be
    omitted, but may not be null.
    """
    annotations: dict[str, Any] = {}
    for field in fields:
        python_type = (
            Literal[field.allowed_values]
            if field.type == "enum"
            else _PYTHON_TYPES[field.type]
        )
        annotations[field.name] = (
            python_type if field.required else NotRequired[python_type]
        )

    # A TypedDict (rather than a generated BaseModel) means a declared field
    # name can never collide with a BaseModel attribute such as "copy".
    payload_type = TypedDict("Payload", annotations)
    payload_type.__pydantic_config__ = ConfigDict(
        strict=True, extra="forbid", hide_input_in_errors=True
    )
    return TypeAdapter(payload_type).validate_python(payload)
