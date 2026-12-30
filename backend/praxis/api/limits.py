"""How much a request may send, and headers for every reply."""

import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from praxis.api.access import error_response
from praxis.intake.contracts import MAX_FILE_BYTES

MAX_BODY_BYTES = 1_000_000
_UPLOAD = re.compile(r"/projects/[^/]+/documents")


def body_limit(method: str, path: str) -> int:
    if method == "POST" and _UPLOAD.fullmatch(path):
        return MAX_FILE_BYTES
    return MAX_BODY_BYTES


class BodyLimit:
    """Reads the body itself and counts it, whatever its headers claim."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        limit = body_limit(scope["method"], scope["path"])
        too_large = error_response(413, "request_too_large", limit_bytes=limit)
        claimed = Headers(scope=scope).get("content-length", "")
        # Saves reading a body that admits to being too large.
        if claimed.isdecimal() and int(claimed[:20]) > limit:
            await too_large(scope, receive, send)
            return
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return  # the caller has gone
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > limit:
                await too_large(scope, receive, send)
                return
        given = False

        async def replay() -> Message:
            nonlocal given
            if given:
                return await receive()
            given = True
            return {"type": "http.request", "body": bytes(body)}

        await self._app(scope, replay, send)


class SafeHeaders:
    """Replies may hold a customer's text: not to be cached, nor guessed to be
    another type of content.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        async def marked(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self._app(scope, receive, marked)
