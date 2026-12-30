"""The API application.

Usage, from backend/: python -m praxis.main

On a developer's machine it listens on 127.0.0.1 and nowhere else. With
PRAXIS_HOSTED=1 it listens for our own web app, and refuses to start with a
setting that does not belong there; see ``hosting.py``.
"""

import os
import sys
from collections.abc import Callable, Sequence
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI
from pydantic import ValidationError

from praxis.api.access import Gate, HostedGate
from praxis.api.identity import OwnerIdentity, published_keys
from praxis.api.projects import accepts_rich_files
from praxis.api.routes import install
from praxis.hosting import WrongSetup, hosted, prepare
from praxis.settings import (
    developer_mode,
    gateway_settings,
    owner_settings,
)

HOST = "127.0.0.1"
PORT = 8000


def create_app(
    *,
    developer: bool = False,
    hosted_gate: Gate | None = None,
    checks: Sequence[Callable[..., Any]] = (),
) -> FastAPI:
    """``developer`` adds ``POST /runs``, which accepts unreviewed workflows.
    With ``hosted_gate`` there are no documentation pages, and PDF and Word
    files are refused until their parser is isolated. ``checks`` are further
    dependencies of every route.
    """
    if developer and hosted_gate:
        raise ValueError("developer mode is only for this machine")
    closed = {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(
        title="Praxis API",
        version="0.0.1",
        dependencies=[Depends(check) for check in checks],
        **(closed if hosted_gate else {}),
    )
    install(app, developer_mode=developer, gate=hosted_gate)
    if hosted_gate:
        app.dependency_overrides[accepts_rich_files] = lambda: False

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe. Shows only that this process answers: not that the
        database can be reached or that a worker is running.
        """
        return {"status": "ok"}

    return app


def hosted_app() -> FastAPI:
    """Raises ``WrongSetup`` or ``ValidationError``."""
    prepare("api")
    owner = owner_settings()
    keys = tuple(k.get_secret_value() for k in gateway_settings().keys)
    identity = OwnerIdentity(
        owner.auth_url, owner.owner_id, published_keys(owner.auth_url)
    )
    return create_app(hosted_gate=HostedGate(keys, identity))


app = create_app(developer=developer_mode() and not hosted())


def main() -> int:
    if hosted():
        try:
            public = hosted_app()
        except WrongSetup as error:
            print(f"not started: {error}", file=sys.stderr)
            return 1
        except ValidationError as error:
            fields = [".".join(map(str, e["loc"])) for e in error.errors()]
            print(f"not started: invalid {', '.join(fields)}", file=sys.stderr)
            return 1
        serve_hosted(public)
        return 0
    if developer_mode():
        print(
            "DEVELOPER MODE: POST /runs accepts unreviewed workflows",
            file=sys.stderr,
        )
    # proxy_headers would let a header replace the address of the caller.
    uvicorn.run(app, host=HOST, port=PORT, proxy_headers=False)
    return 0


def serve_hosted(app: FastAPI) -> None:
    """The host's router stands before it and ends the encrypted connection."""
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", PORT)),
        proxy_headers=False,
        server_header=False,
        access_log=False,  # paths hold IDs
    )


if __name__ == "__main__":
    sys.exit(main())
