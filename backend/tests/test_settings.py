import pytest
from pydantic import ValidationError

from praxis.claude import model_pin
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.state import ToolScope
from praxis.settings import (
    api_settings,
    database_settings,
    github_settings,
    model_options,
    model_settings,
    tool_settings,
)
from praxis.tools.server import connect_tools, server_scope


def test_model_defaults() -> None:
    settings = model_settings({"ANTHROPIC_API_KEY": "sk-1", "PRAXIS_MODEL": ""})
    assert (settings.model, settings.effort) == ("claude-sonnet-5-6", "medium")
    assert (settings.max_output_tokens, settings.timeout_seconds) == (8192, 120)
    assert "sk-1" not in repr(settings) + settings.model_dump_json()


def test_values_are_read_from_the_environment() -> None:
    settings = model_settings(
        {
            "ANTHROPIC_API_KEY": "sk-1",
            "PRAXIS_MODEL": "claude-opus-5-6",
            "PRAXIS_MODEL_EFFORT": "high",
            "PRAXIS_MAX_OUTPUT_TOKENS": "4096",
            "PRAXIS_MODEL_TIMEOUT_SECONDS": "30",
        }
    )
    assert (settings.model, settings.effort) == ("claude-opus-5-6", "high")
    assert (settings.max_output_tokens, settings.timeout_seconds) == (4096, 30)


@pytest.mark.parametrize(
    "bad",
    [
        {"ANTHROPIC_API_KEY": " "},
        {"PRAXIS_MODEL_EFFORT": "secret-value"},
        {"PRAXIS_MAX_OUTPUT_TOKENS": "100"},
        {"PRAXIS_MODEL_TIMEOUT_SECONDS": "nan"},
    ],
)
def test_bad_setting_is_refused_without_showing_values(bad) -> None:
    with pytest.raises(ValidationError) as caught:
        model_settings({"ANTHROPIC_API_KEY": "sk-1", **bad})
    assert "sk-1" not in str(caught.value)
    assert "secret-value" not in str(caught.value)


def test_a_general_github_token_is_not_picked_up() -> None:
    with pytest.raises(ValidationError):
        github_settings(
            {"GITHUB_TOKEN": "x", "PRAXIS_GITHUB_REPOSITORY": "a/b"}
        )


DATABASE = {
    "PRAXIS_DATABASE_URL": "postgresql://user:hunter2@host.example:5432/postgres",
    "PRAXIS_DATABASE_CA_CERT": "/tmp/ca.crt",
}


def test_database_settings_hide_the_url() -> None:
    settings = database_settings(DATABASE)
    assert settings.schema_name == "praxis"
    assert "hunter2" not in repr(settings) + settings.model_dump_json()


@pytest.mark.parametrize(
    "bad",
    [
        {"PRAXIS_DATABASE_URL": ""},
        {"PRAXIS_DATABASE_CA_CERT": ""},
        {"PRAXIS_DATABASE_URL": "postgresql://user:hunter2@host:6543/postgres"},
    ],
    ids=["no url", "no certificate", "transaction pooler"],
)
def test_bad_database_setting_is_refused(bad) -> None:
    with pytest.raises(ValidationError) as caught:
        database_settings({**DATABASE, **bad})
    assert "hunter2" not in str(caught.value)


def test_api_and_worker_pin_the_same_model_settings() -> None:
    """Otherwise no worker would ever match a run made by the API."""
    environ = {"PRAXIS_MODEL_EFFORT": "high", "PRAXIS_MODEL_TIMEOUT_SECONDS": "30"}
    api_side = model_pin(model_options(environ))
    settings = model_settings({"ANTHROPIC_API_KEY": "sk-1", **environ})
    worker_side = AnthropicModel(settings).pin
    assert api_side.model_dump_json() == worker_side.model_dump_json()
    assert api_side.effort == "high"


def test_tools_are_the_sandbox_unless_live_is_chosen(monkeypatch) -> None:
    settings = tool_settings({"PRAXIS_GITHUB_REPOSITORY": "owner/name"})
    assert settings.mode == "sandbox"
    assert connect_tools(settings).scope == server_scope(settings)
    assert server_scope(settings) == ToolScope(mode="sandbox", resource="demo")

    live = {"PRAXIS_TOOL_MODE": "live", "PRAXIS_GITHUB_REPOSITORY": "owner/name"}
    for name, value in {**live, "PRAXIS_GITHUB_TOKEN": "x"}.items():
        monkeypatch.setenv(name, value)
    settings = tool_settings(live)
    assert connect_tools(settings).scope == server_scope(settings)
    assert server_scope(settings) == ToolScope(mode="live", resource="owner/name")


@pytest.mark.parametrize(
    "bad",
    [
        {"PRAXIS_TOOL_MODE": "live"},
        {"PRAXIS_TOOL_MODE": "LIVE", "PRAXIS_GITHUB_REPOSITORY": "a/b"},
    ],
)
def test_bad_tool_setting_is_refused(bad) -> None:
    with pytest.raises(ValidationError):
        tool_settings(bad)


def test_api_token_must_be_long_and_stays_hidden() -> None:
    assert "t" * 32 not in repr(api_settings({"PRAXIS_API_TOKEN": "t" * 32}))
    with pytest.raises(ValidationError) as caught:
        api_settings({"PRAXIS_API_TOKEN": "hunter2"})
    assert "hunter2" not in str(caught.value)
