"""The Messages API as a mock transport, under the real SDK."""

import json

import httpx2

from praxis.runtime.anthropic_model import AnthropicModel
from praxis.settings import ModelSettings

KEY = "sk-ant-secret"
SIGNATURE = "opaque-signature"
THINKING = {"type": "thinking", "thinking": "", "signature": SIGNATURE}


def message(content, stop="end_turn", *, model="claude-sonnet-5-6", **usage):
    return httpx2.Response(
        200,
        headers={"request-id": "req_1"},
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 100, **usage},
        },
    )


def decide(decision, **options):
    text = json.dumps({"decision": decision})
    return message([THINKING, {"type": "text", "text": text}], **options)


def tool_use(name="github-get_issue", call_id="toolu_1", **arguments):
    return {
        "type": "tool_use",
        "id": call_id,
        "name": name,
        "input": arguments or {"issue_number": 12},
    }


def use_tool(*blocks, stop="tool_use"):
    return message([THINKING, *(blocks or [tool_use()])], stop)


class ClaudeStub:
    """Gives scripted replies in order: a response, an error, or a function
    that builds the response from the request body it was sent.
    """

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    @property
    def bodies(self):
        return [json.loads(request.content) for request in self.requests]

    def __call__(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(json.loads(request.content)) if callable(reply) else reply

    def connect(self, **settings):
        return AnthropicModel(
            ModelSettings(api_key=KEY, **settings),
            transport=httpx2.MockTransport(self),
        )
