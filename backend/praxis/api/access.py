"""Who may reach the API, and as whom.

One of two gates, chosen when the program starts:

- ``LocalGate``: this machine only, and only with the shared token. Everybody
  with the token is the same owner.
- ``HostedGate``: only through our own web app, which proves itself with a key,
  and only with proof of who asks. See ``praxis/api/identity.py``.
"""

import ipaddress
import re
import secrets
from collections.abc import Callable
from typing import Protocol

import anyio.to_thread
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from praxis.db.approvals import LOCAL_OWNER
from praxis.settings import api_settings

# Everything else needs the token, including routes added later.
_NO_CHECKS = {"/health"}
_NO_TOKEN = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}

# Another name could be a web page's own domain pointed at this machine.
_LOCAL_HOST = re.compile(r"(127\.0\.0\.1|localhost)(:[0-9]{1,5})?", re.I)

GATEWAY_HEADER = "x-praxis-gateway"


def error_response(status: int, code: str, **more: object) -> JSONResponse:
    return JSONResponse({"error": code, **more}, status_code=status)


class Refused(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status, self.code = status, code
        super().__init__(code)


class Gate(Protocol):
    def owner(self, scope: Scope) -> str:
        """Who asks. Raises ``Refused``. May wait for the network."""
        ...


class LocalGate:
    """Every program on this machine is trusted with the same shared token."""

    def owner(self, scope: Scope) -> str:
        headers = Headers(scope=scope)
        if not _is_local(scope, headers):
            raise Refused(403, "local_requests_only")
        if scope["path"] in _NO_TOKEN:
            return LOCAL_OWNER
        try:
            expected = api_settings().token.get_secret_value()
        except ValidationError:
            raise Refused(503, "api_token_not_configured") from None
        kind, _, given = headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not _same(given, expected):
            raise Refused(401, "missing_or_wrong_token")
        return LOCAL_OWNER


class HostedGate:
    """``keys``: the current gateway key, and the next one while it is being
    replaced. ``identify`` says who asks, or raises ``Refused``. ``unnamed``:
    the few paths that need only the key.
    """

    def __init__(
        self,
        keys: tuple[str, ...],
        identify: Callable[[Headers], str],
        *,
        unnamed: frozenset[str] = frozenset(),
    ) -> None:
        if not keys or any(len(key) < 32 for key in keys):
            raise ValueError("a gateway key has at least 32 characters")
        self._keys, self._identify, self._unnamed = keys, identify, unnamed

    def owner(self, scope: Scope) -> str:
        headers = Headers(scope=scope)
        given = headers.getlist(GATEWAY_HEADER)
        # Every key is compared, so that the time taken says nothing.
        known = [_same(given[0], key) for key in self._keys if len(given) == 1]
        if not any(known):
            raise Refused(401, "missing_or_wrong_key")
        if scope["path"] in self._unnamed:
            return "nobody"
        return self._identify(headers)


class AccessControl:
    """Runs before routing, so a refused request's body is never read."""

    def __init__(self, app: ASGIApp, gate: Gate | None = None) -> None:
        self._app = app
        self._gate = gate or LocalGate()

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and scope["path"] not in _NO_CHECKS:
            try:
                owner = await anyio.to_thread.run_sync(self._gate.owner, scope)
            except Refused as error:
                refusal = error_response(error.status, error.code)
                await refusal(scope, receive, send)
                return
            scope = {**scope, "praxis.owner": owner}
        await self._app(scope, receive, send)


def _same(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode(), expected.encode())


def _is_local(scope: Scope, headers: Headers) -> bool:
    """Judged by the connection itself, never by what a header claims.

    A forwarding header can only get a request refused: it means that a proxy
    or tunnel is passing on requests from somewhere else.
    """
    for name in headers.keys():
        if name in ("forwarded", "via", "x-real-ip") or name.startswith(
            "x-forwarded-"
        ):
            return False
    hosts = headers.getlist("host")
    if len(hosts) != 1 or not _LOCAL_HOST.fullmatch(hosts[0]):
        return False
    try:
        return ipaddress.ip_address(scope["client"][0]).is_loopback
    except (TypeError, ValueError):  # no address, or not an IP address
        return False
