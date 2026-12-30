"""Claude's message format, and short ways to write the prepared replies."""

import json
from typing import Any

import httpx2

THINKING = {"type": "thinking", "thinking": "", "signature": "scripted"}


def message(
    content: list[dict[str, Any]], stop: str = "end_turn", **usage: int
) -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={"request-id": "scripted"},
        json={
            "id": "msg_scripted",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-6",
            "content": content,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 100, **usage},
        },
    )


def tool_use(name: str, call_id: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


# --- Parts of a brief and of a proposal ------------------------------------------


def need(name: str, effect: str, description: str, section: str) -> dict:
    return {
        "id": name,
        "description": description,
        "effect": effect,
        "section_ids": [section],
    }


def decision(name: str, kind: str, tools=(), input_fields=()) -> dict:
    return {
        "need_id": name,
        "decision": kind,
        "reason": "See the brief.",
        "tools": list(tools),
        "input_fields": list(input_fields),
    }


def rule(
    name: str, statement: str, applicability: str, quote: str, section: str
) -> dict:
    return {
        "id": name,
        "statement": statement,
        "applicability": applicability,
        "quotes": [{"quote": quote, "section_id": section}],
    }


# --- Reading a request -----------------------------------------------------------


def material(body: dict[str, Any]) -> dict[str, Any]:
    (result,) = body["messages"][2]["content"]
    return json.loads(result["content"])["untrusted_data"]


def first(body: dict[str, Any]) -> dict[str, Any]:
    content = body["messages"][0]["content"]
    return json.loads(content if isinstance(content, str) else content[0]["text"])


def results_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        json.loads(block["content"])
        for turn in body["messages"][1:]
        if turn["role"] == "user" and isinstance(turn["content"], list)
        for block in turn["content"]
        if block["type"] == "tool_result"
    ]


def reports_of(given: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        each["from_role"]: each["body"]["findings"]
        for each in given["handoffs"]
        if "findings" in each["body"]
    }
