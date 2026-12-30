"""The two hosted backends for the browser tests, with restricted database roles
and prepared replies in place of Claude. Free.

Usage, from backend/: python -m tests.hosted_backend

It makes two throwaway schemas and drops them when it is stopped. Sign-in is
checked with the real code against the test's own sign-in server.
"""

import os
import signal
import threading
from contextlib import ExitStack
from uuid import UUID

import uvicorn

from demo.replies import DemoClaude
from praxis.api.access import HostedGate
from praxis.api.identity import OwnerIdentity, published_keys
from praxis.db.connection import connect
from praxis.db.migrate import migrate
from praxis.main import create_app
from praxis.settings import database_settings
from tests.db.hosting import api_uses, demo_program, restrict, working
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)


def server(app, port: str) -> uvicorn.Server:
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=int(port),
            log_level="warning",
            access_log=False,
            proxy_headers=False,
        )
    )


def main() -> None:
    given = {
        name: os.environ[f"PRAXIS_TEST_{name}"]
        for name in (
            *("OWNER_KEY", "DEMO_KEY", "AUTH_URL", "OWNER_ID"),
            *("OWNER_PORT", "DEMO_PORT"),
        )
    }
    for name in list(os.environ):
        if name.startswith(("PRAXIS_", "ANTHROPIC_")) and name not in (
            "PRAXIS_DATABASE_URL",
            "PRAXIS_DATABASE_CA_CERT",
        ):
            del os.environ[name]
    over = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: over.set())
    settings = database_settings().model_copy(
        update={"schema_name": new_schema_name()}
    )
    with ExitStack() as stack:
        conn = stack.enter_context(connect(settings))
        create_test_schema(conn, settings.schema_name)
        stack.callback(drop_test_schema, conn, settings.schema_name)
        migrate(conn, settings.schema_name)
        api, worker = restrict(settings)
        stack.enter_context(api_uses(api))
        stack.enter_context(working(worker))
        demo, _ = stack.enter_context(
            demo_program((given["DEMO_KEY"],), DemoClaude)
        )
        url = given["AUTH_URL"]
        gate = HostedGate(
            (given["OWNER_KEY"],),
            OwnerIdentity(url, UUID(given["OWNER_ID"]), published_keys(url)),
        )
        servers = (
            server(create_app(hosted_gate=gate), given["OWNER_PORT"]),
            server(demo, given["DEMO_PORT"]),
        )
        threads = [threading.Thread(target=each.run) for each in servers]
        for thread in threads:
            thread.start()
        over.wait()
        for each in servers:
            each.should_exit = True
        for thread in threads:
            thread.join(timeout=10)
    print("the throwaway schemas are dropped", flush=True)


if __name__ == "__main__":
    main()
