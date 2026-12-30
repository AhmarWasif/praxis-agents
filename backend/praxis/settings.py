"""Server settings, read from environment variables.

Secrets are ``SecretStr``, so printing a settings object does not reveal them.
A missing or invalid setting raises an error that names it, never its value.
"""

import os
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from praxis.workflow.fields import ContractModel

Effort = Literal["low", "medium", "high", "xhigh", "max"]
_Secret = Annotated[SecretStr, Field(min_length=1)]
_Text = Annotated[str, StringConstraints(min_length=1)]


class ModelOptions(ContractModel):
    """Which model is called, and how. Holds no key, so the API may read it."""

    model: _Text = "claude-sonnet-5-6"
    effort: Effort = "medium"
    # Thinking counts toward this cap, so a small value cuts replies off.
    max_output_tokens: Annotated[int, Field(ge=1_024, le=20_000)] = 8_192
    timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 120.0


class ModelSettings(ModelOptions):
    api_key: _Secret


class GitHubSettings(ContractModel):
    token: _Secret
    repository: _Text


class ToolSettings(ContractModel):
    """Where this server's tools act. Holds no token. Never set by a request."""

    mode: Literal["sandbox", "live"] = "sandbox"
    repository: _Text | None = None

    @model_validator(mode="after")
    def _live_needs_a_repository(self) -> Self:
        if self.mode == "live" and self.repository is None:
            raise ValueError("live mode needs PRAXIS_GITHUB_REPOSITORY")
        return self


class LiveWriteSettings(ContractModel):
    """Only for ``python -m livewrite.run``. The server and the worker never read
    this, so they cannot write to GitHub.
    """

    token: _Secret
    repository: _Text
    issue_number: Annotated[int, Field(ge=1, strict=False)]
    labels: Annotated[tuple[_Text, ...], Field(min_length=1, max_length=3)]
    # Off for every value but 1, and then only for that one command.
    enabled: bool = False


class ApiSettings(ContractModel):
    # Shared by everyone who may use the API. Local development only.
    token: Annotated[SecretStr, Field(min_length=32)]


class GatewaySettings(ContractModel):
    """For a hosted program. Two keys only while one is being replaced."""

    keys: Annotated[
        tuple[Annotated[SecretStr, Field(min_length=32)], ...],
        Field(min_length=1, max_length=2),
    ]


class OwnerSettings(ContractModel):
    """The one person who may sign in to the hosted API, and who vouches."""

    # Such as https://<project>.supabase.co/auth/v1
    auth_url: Annotated[str, StringConstraints(pattern=r"^https://[^/]+/auth/v1$")]
    owner_id: Annotated[UUID, Field(strict=False)]


class SpendingLimits(ContractModel):
    """In USD, for all paid calls together. A setting can lower a limit, never
    raise it: that takes a change to this file.
    """

    daily_usd: Annotated[Decimal, Field(ge=0, le=3, strict=False)] = Decimal(3)
    monthly_usd: Annotated[Decimal, Field(ge=0, le=15, strict=False)] = Decimal(
        15
    )


class DatabaseSettings(ContractModel):
    url: _Secret
    ca_cert: _Text  # path to the certificate the server must match
    # Not read from the environment. Tests replace it with their own schema.
    schema_name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] = (
        "praxis"
    )
    # Not read either. Tests use it to work with a restricted role's rights.
    role_name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None = (
        None
    )

    @field_validator("url")
    @classmethod
    def _refuse_transaction_pooler(cls, url: SecretStr) -> SecretStr:
        # It shares connections between clients, so our schema setting could
        # be lost between two statements.
        if re.search(r":6543(/|\?|$)", url.get_secret_value()):
            raise ValueError("use the session pooler (port 5432), not 6543")
        return url


_MODEL_OPTIONS = {
    "model": "PRAXIS_MODEL",
    "effort": "PRAXIS_MODEL_EFFORT",
    "max_output_tokens": "PRAXIS_MAX_OUTPUT_TOKENS",
    "timeout_seconds": "PRAXIS_MODEL_TIMEOUT_SECONDS",
}


def model_options(environ: Mapping[str, str] = os.environ) -> ModelOptions:
    return ModelOptions.model_validate(_present(environ, **_MODEL_OPTIONS))


def model_settings(environ: Mapping[str, str] = os.environ) -> ModelSettings:
    return ModelSettings.model_validate(
        _present(environ, api_key="ANTHROPIC_API_KEY", **_MODEL_OPTIONS)
    )


_DESIGN_OPTIONS = {
    "model": "PRAXIS_DESIGN_MODEL",
    "effort": "PRAXIS_DESIGN_EFFORT",
    "max_output_tokens": "PRAXIS_DESIGN_MAX_OUTPUT_TOKENS",
    "timeout_seconds": "PRAXIS_DESIGN_TIMEOUT_SECONDS",
}
# Replies are longer than those of a role.
_DESIGN_DEFAULTS = {"max_output_tokens": 16_000, "timeout_seconds": 300}


def design_options(environ: Mapping[str, str] = os.environ) -> ModelOptions:
    """For designing workflows. Reads no key, so the API may use it."""
    return ModelOptions.model_validate(
        _DESIGN_DEFAULTS | _present(environ, **_DESIGN_OPTIONS)
    )


def design_settings(environ: Mapping[str, str] = os.environ) -> ModelSettings:
    return ModelSettings.model_validate(
        _DESIGN_DEFAULTS
        | _present(environ, api_key="ANTHROPIC_API_KEY", **_DESIGN_OPTIONS)
    )


def tool_settings(environ: Mapping[str, str] = os.environ) -> ToolSettings:
    return ToolSettings.model_validate(
        _present(
            environ,
            mode="PRAXIS_TOOL_MODE",
            repository="PRAXIS_GITHUB_REPOSITORY",
        )
    )


def developer_mode(environ: Mapping[str, str] = os.environ) -> bool:
    """Read once, when the server starts. Off for every value but 1."""
    return environ.get("PRAXIS_DEVELOPER_MODE") == "1"


def api_settings(environ: Mapping[str, str] = os.environ) -> ApiSettings:
    return ApiSettings.model_validate(
        _present(environ, token="PRAXIS_API_TOKEN")
    )


def gateway_settings(
    environ: Mapping[str, str] = os.environ,
) -> GatewaySettings:
    given = environ.get("PRAXIS_GATEWAY_KEYS", "").split(",")
    keys = tuple(key.strip() for key in given if key.strip())
    return GatewaySettings.model_validate({"keys": keys})


def owner_settings(environ: Mapping[str, str] = os.environ) -> OwnerSettings:
    return OwnerSettings.model_validate(
        _present(
            environ, auth_url="PRAXIS_AUTH_URL", owner_id="PRAXIS_OWNER_ID"
        )
    )


def spending_limits(
    environ: Mapping[str, str] = os.environ,
) -> SpendingLimits:
    return SpendingLimits.model_validate(
        _present(
            environ,
            daily_usd="PRAXIS_DAILY_LIMIT_USD",
            monthly_usd="PRAXIS_MONTHLY_LIMIT_USD",
        )
    )


def github_settings(environ: Mapping[str, str] = os.environ) -> GitHubSettings:
    return GitHubSettings.model_validate(
        _present(
            environ,
            token="PRAXIS_GITHUB_TOKEN",
            repository="PRAXIS_GITHUB_REPOSITORY",
        )
    )


def live_write_settings(
    environ: Mapping[str, str] = os.environ,
) -> LiveWriteSettings:
    """Refuses to share the token or the repository with the reading tools."""
    given = _present(
        environ,
        token="PRAXIS_GITHUB_WRITE_TOKEN",
        repository="PRAXIS_GITHUB_WRITE_REPOSITORY",
        issue_number="PRAXIS_GITHUB_WRITE_ISSUE",
        labels="PRAXIS_GITHUB_WRITE_LABELS",
    )
    reading = _present(
        environ,
        token="PRAXIS_GITHUB_TOKEN",
        repository="PRAXIS_GITHUB_REPOSITORY",
    )
    for name, value in reading.items():
        if given.get(name, "").lower() == value.lower():
            raise ValueError(
                f"the write {name} must not be the one used for reading"
            )
    if "labels" in given:
        names = [name.strip() for name in given["labels"].split(",")]
        given["labels"] = tuple(name for name in names if name)
    return LiveWriteSettings.model_validate(
        given | {"enabled": environ.get("PRAXIS_ALLOW_LIVE_WRITES") == "1"}
    )


def database_settings(
    environ: Mapping[str, str] = os.environ,
) -> DatabaseSettings:
    return DatabaseSettings.model_validate(
        _present(
            environ,
            url="PRAXIS_DATABASE_URL",
            ca_cert="PRAXIS_DATABASE_CA_CERT",
        )
    )


def _present(environ: Mapping[str, str], **names: str) -> dict[str, str]:
    """Collect the variables that are set. Blank counts as not set."""
    return {
        field: value
        for field, name in names.items()
        if (value := environ.get(name, "").strip())
    }
