"""Shared test data.

The tools below are fictional and exist only for tests. They must never be
moved into, or imported by, the ``praxis`` package.
"""

import json
import socket
from pathlib import Path
from typing import Any

import psycopg
import pytest

from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import PlatformCaps

FIXTURES = Path(__file__).parent / "workflow" / "fixtures"


def fictional_catalog() -> ToolCatalog:
    ticket_id = {
        "name": "ticket_id",
        "type": "integer",
        "description": "Ticket number.",
    }
    label = {"name": "label", "type": "string", "description": "Label to add."}
    vendor_id = {
        "name": "vendor_id",
        "type": "string",
        "description": "Vendor record ID.",
    }
    return ToolCatalog(
        [
            ToolDeclaration(
                id="vendors.lookup",
                description="Fictional: read a vendor record.",
                parameters=[vendor_id],
                effect="read",
                requires_approval=False,
            ),
            ToolDeclaration(
                id="tickets.read",
                description="Fictional: read a ticket.",
                parameters=[ticket_id],
                effect="read",
                requires_approval=False,
            ),
            ToolDeclaration(
                id="tickets.add_label",
                description="Fictional: add a label to a ticket.",
                parameters=[ticket_id, label],
                effect="write",
                requires_approval=True,
            ),
        ]
    )


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch) -> None:
    """Fail any test that opens a connection, unless it is marked for it.

    psycopg looks up host names in Python but connects in C, out of reach of
    the socket patches, so it is blocked by name. Database tests may use it,
    and still cannot open any other connection.
    """
    if request.node.get_closest_marker("live"):
        return
    database = request.node.get_closest_marker("database")

    def blocked(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("network access is blocked in ordinary tests")

    if not database:
        monkeypatch.setattr(socket, "getaddrinfo", blocked)
        monkeypatch.setattr(psycopg, "connect", blocked)
        monkeypatch.setattr(psycopg.Connection, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)


@pytest.fixture
def catalog() -> ToolCatalog:
    return fictional_catalog()


@pytest.fixture
def caps() -> PlatformCaps:
    return PlatformCaps()


@pytest.fixture
def sequential() -> dict[str, Any]:
    return json.loads((FIXTURES / "vendor_onboarding.json").read_text())


@pytest.fixture
def coordinator() -> dict[str, Any]:
    return json.loads((FIXTURES / "refund_review.json").read_text())
