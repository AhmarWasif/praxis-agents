"""Hosted mode: who gets in, what a program refuses to start with, and that no
paid call is made without room for it. No network and no database.
"""

import json
import time
from decimal import Decimal
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError

from praxis import main, spending
from praxis.api import owner
from praxis.api.access import HostedGate
from praxis.api.identity import OwnerIdentity
from praxis.api.projects import project_store_opener
from praxis.db.spending import Spent
from praxis.hosting import WrongSetup, check_setup
from praxis.main import create_app
from praxis.runtime.model import (
    ModelError,
    ModelResponse,
    TokenBudgetTooSmall,
)
from praxis.runtime.state import ModelPin, OpenModelCall
from praxis.settings import SpendingLimits, spending_limits
from praxis.spending import Metered, SpendingRefused

AUTH = "https://project.example/auth/v1"
OWNER = UUID("11111111-1111-4111-8111-111111111111")
KEY, NEXT_KEY = "g" * 40, "h" * 40
SIGNER, STRANGER = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))


class PublishedKeys:
    def __init__(self, key=None, error=None):
        self._key, self._error = key or SIGNER.public_key(), error

    def get_signing_key_from_jwt(self, token):
        jwt.get_unverified_header(token)
        if self._error:
            raise self._error
        return self._key


def claims(**changes):
    now = int(time.time())
    given = {
        "iss": AUTH,
        "aud": "authenticated",
        "sub": str(OWNER),
        "role": "authenticated",
        "is_anonymous": False,
        "iat": now,
        "exp": now + 3600,
        **changes,
    }
    return {name: value for name, value in given.items() if value is not None}


def signed(key=SIGNER, algorithm="ES256", **changes):
    return jwt.encode(claims(**changes), key, algorithm=algorithm)


def hosted_client(keys=None):
    gate = HostedGate(
        (KEY, NEXT_KEY), OwnerIdentity(AUTH, OWNER, keys or PublishedKeys())
    )
    return TestClient(create_app(hosted_gate=gate), base_url="https://api.test")


def ask(token=None, gateway=KEY, path="/nothing-here", client=None):
    headers = {}
    if gateway is not None:
        headers["x-praxis-gateway"] = gateway
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    reply = (client or hosted_client()).get(path, headers=headers)
    return reply.status_code, reply.json().get("error")


# --- The gate ------------------------------------------------------------------


def test_the_owner_gets_in_with_either_key() -> None:
    # 404 comes from the router, which is only reached behind the gate.
    assert ask(signed())[0] == 404
    assert ask(signed(), gateway=NEXT_KEY)[0] == 404


@pytest.mark.parametrize("gateway", [None, "", "wrong", KEY[:-1], KEY + "g"])
def test_nobody_gets_in_without_the_gateway_key(gateway) -> None:
    assert ask(signed(), gateway=gateway) == (401, "missing_or_wrong_key")


def hs256_with_the_public_key():
    """The classic forgery: the published key used as a shared secret."""
    import base64
    import hashlib
    import hmac

    def part(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    secret = SIGNER.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )
    text = b".".join(
        part(json.dumps(each).encode())
        for each in ({"alg": "HS256", "typ": "JWT"}, claims())
    )
    signature = hmac.new(secret, text, hashlib.sha256).digest()
    return (text + b"." + part(signature)).decode()


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "not-a-token",
        signed(key=STRANGER),
        signed(key=None, algorithm="none"),
        hs256_with_the_public_key(),
        signed(exp=int(time.time()) - 60),
        signed(exp=None),
        signed(sub=None),
        signed(aud="somebody-else"),
        signed(aud=None),
        signed(iss="https://other.example/auth/v1"),
        signed(iss=None),
        signed(iat=int(time.time()) + 600),
        signed()[:-4] + "AAAA",
    ],
)
def test_forged_expired_and_foreign_tokens_are_refused(token) -> None:
    assert ask(token) == (401, "not_signed_in")


def test_another_kind_of_key_is_refused() -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert ask(signed(key=other, algorithm="RS256"))[0] == 401
    assert ask(signed(key=other, algorithm="PS256"))[0] == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"sub": str(uuid4())},
        {"is_anonymous": True},
        {"is_anonymous": None},
        {"role": "service_role"},
        {"role": "anon"},
    ],
    ids=str,
)
def test_a_valid_token_of_anybody_else_is_refused(changes) -> None:
    assert ask(signed(**changes)) == (403, "not_the_owner")


def test_sign_in_that_cannot_be_checked_is_refused() -> None:
    keys = PublishedKeys(error=jwt.PyJWKClientConnectionError("no network"))
    client = hosted_client(keys)
    assert ask(signed(), client=client) == (503, "sign_in_check_unavailable")


def test_every_route_is_behind_the_gate() -> None:
    client = hosted_client()
    routes = [
        (method, route.path)
        for route in client.app.routes
        if route.path != "/health"
        for method in route.methods
    ]
    assert len(routes) >= 30
    for method, path in routes:
        for headers in (
            {},
            {"x-praxis-gateway": KEY},
            {"authorization": f"Bearer {signed()}"},
        ):
            assert client.request(method, path, headers=headers).status_code == 401
    assert client.get("/health").status_code == 200


def test_hosted_api_has_no_pages_and_no_raw_runs() -> None:
    paths = {route.path for route in hosted_client().app.routes}
    assert not paths & {"/docs", "/redoc", "/openapi.json", "/runs"}
    with pytest.raises(ValueError):
        create_app(developer=True, hosted_gate=HostedGate((KEY,), lambda _: "x"))


def test_short_gateway_keys_are_refused() -> None:
    for keys in ((), ("short",), (KEY, "short")):
        with pytest.raises(ValueError):
            HostedGate(keys, lambda _: "x")


@pytest.mark.parametrize("name", ["a.pdf", "A.PDF", "b.docx"])
def test_pdf_and_word_are_switched_off(name) -> None:
    app = hosted_client().app

    def untouched():
        raise AssertionError("the file was looked at")

    app.dependency_overrides[project_store_opener] = lambda: untouched
    reply = TestClient(app).post(
        f"/projects/{uuid4()}/documents",
        content=b"%PDF-1.7",
        headers={
            "x-praxis-gateway": KEY,
            "authorization": f"Bearer {signed()}",
            "x-file-name": name,
        },
    )
    assert (reply.status_code, reply.json()["reason"]) == (422, "switched_off")


def test_every_id_in_a_path_has_an_owner_check() -> None:
    app = create_app(developer=True)
    names = {
        name
        for route in app.routes
        for name in getattr(route, "param_convertors", {})
    }
    assert names == set(owner._OWNERS)


# --- Starting --------------------------------------------------------------------


def database(role):
    return f"postgresql://{role}.project:secret@db.example:5432/postgres"


GOOD = {
    "api": {
        "PRAXIS_DATABASE_URL": database("praxis_api"),
        "PRAXIS_GATEWAY_KEYS": KEY,
        "PRAXIS_AUTH_URL": AUTH,
        "PRAXIS_OWNER_ID": str(OWNER),
    },
    "worker": {
        "PRAXIS_DATABASE_URL": database("praxis_worker"),
        "ANTHROPIC_API_KEY": "sk-secret",
        "PRAXIS_MAX_OUTPUT_TOKENS": "8192",
    },
    "demo": {
        "PRAXIS_DATABASE_URL": database("praxis_demo"),
        "PRAXIS_GATEWAY_KEYS": KEY,
    },
}


@pytest.mark.parametrize("program", GOOD)
def test_each_program_starts_with_exactly_its_own(program) -> None:
    host = {"RAILWAY_PROJECT_ID": "x", "GPG_KEY": "x", "PORT": "1", "EMPTY_KEY": ""}
    check_setup(program, GOOD[program] | host)
    needed = set(GOOD[program]) - {"PRAXIS_MAX_OUTPUT_TOKENS"}
    for name in needed:
        with pytest.raises(WrongSetup, match=name):
            check_setup(program, {**GOOD[program], name: " "})


@pytest.mark.parametrize(
    ("program", "name"),
    [
        ("demo", "ANTHROPIC_API_KEY"),
        ("api", "ANTHROPIC_API_KEY"),
        ("worker", "PRAXIS_GATEWAY_KEYS"),
        *(
            (program, name)
            for program in GOOD
            for name in (
                "PRAXIS_GITHUB_TOKEN",
                "PRAXIS_GITHUB_WRITE_TOKEN",
                "SUPABASE_SERVICE_ROLE_KEY",
                "PRAXIS_API_TOKEN",
                "RAILWAY_TOKEN",
                "PRAXIS_DEVELOPER_MODE",
                "PRAXIS_ALLOW_LIVE_WRITES",
            )
        ),
    ],
)
def test_a_secret_in_the_wrong_place_stops_the_program(program, name) -> None:
    with pytest.raises(WrongSetup) as error:
        check_setup(program, {**GOOD[program], name: "hunter2"})
    assert name in str(error.value)
    assert "hunter2" not in str(error.value)


@pytest.mark.parametrize("program", GOOD)
def test_only_its_own_database_role_and_only_the_sandbox(program) -> None:
    others = {"postgres", "praxis_api", "praxis_worker", "praxis_demo"}
    for role in others - {f"praxis_{program}"}:
        with pytest.raises(WrongSetup, match="must be the login"):
            check_setup(
                program,
                {**GOOD[program], "PRAXIS_DATABASE_URL": database(role)},
            )
    with pytest.raises(WrongSetup, match="sandbox"):
        check_setup(program, {**GOOD[program], "PRAXIS_TOOL_MODE": "live"})


def test_hosted_api_does_not_start_with_a_wrong_setup(monkeypatch, capsys) -> None:
    monkeypatch.setenv("PRAXIS_HOSTED", "1")
    monkeypatch.setattr(
        main.uvicorn, "run", lambda *_, **__: pytest.fail("it started")
    )
    for name in GOOD["api"]:
        monkeypatch.delenv(name, raising=False)
    assert main.main() == 1
    assert "not started" in capsys.readouterr().err


# --- Spending ----------------------------------------------------------------------

LIMITS = SpendingLimits()


def test_limits_can_be_lowered_but_never_raised() -> None:
    assert (LIMITS.daily_usd, LIMITS.monthly_usd) == (3, 15)
    lower = spending_limits({"PRAXIS_DAILY_LIMIT_USD": "0.5"})
    assert lower.daily_usd == Decimal("0.5")
    for wrong in (
        {"PRAXIS_DAILY_LIMIT_USD": "3.01"},
        {"PRAXIS_MONTHLY_LIMIT_USD": "16"},
        {"PRAXIS_DAILY_LIMIT_USD": "-1"},
        {"PRAXIS_DAILY_LIMIT_USD": "nan"},
        {"PRAXIS_DAILY_LIMIT_USD": "lots"},
    ):
        with pytest.raises(ValidationError):
            spending_limits(wrong)


@pytest.mark.parametrize(
    ("today", "month", "paused", "refused"),
    [
        ("0", "0", False, False),
        ("2.9", "2.9", False, False),  # exactly reaches the limit
        ("2.900001", "3", False, True),
        ("0", "14.9", False, False),
        ("0", "14.95", False, True),
        ("0", "0", True, True),
    ],
)
def test_when_a_call_is_refused(today, month, paused, refused) -> None:
    spent = Spent(Decimal(today), Decimal(month), paused)
    assert spent.refuses(Decimal("0.1"), LIMITS) is refused


class Book:
    def __init__(self, room=True):
        self.room, self.reserved, self.settled = room, [], []

    def reserve(self, purpose, model, usd, limits):
        if not self.room:
            return None
        self.reserved.append(usd)
        return len(self.reserved)

    def settle(self, number, usd):
        self.settled.append((number, usd))


class Claude:
    pin = ModelPin(provider="anthropic", model="claude-sonnet-5-6")

    def __init__(self, answer, tokens=50_000):
        self.answer, self.tokens, self.calls = answer, tokens, 0

    def estimate(self, request):
        return OpenModelCall(max_tokens=self.tokens, max_seconds=1)

    def complete(self, request):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def answered(cost):
    return ModelResponse(
        output={}, input_tokens=1, output_tokens=1, cost_usd=cost
    )


def test_a_call_is_reserved_at_the_dearest_price_and_settled_at_its_own() -> None:
    book, claude = Book(), Claude(answered(Decimal("0.02")))
    Metered(claude, book, "run", LIMITS).complete(None)
    assert book.reserved == [Decimal("0.5")]  # 50,000 at 10 USD per million
    assert book.settled == [(1, Decimal("0.02"))]


def test_without_room_nothing_is_sent() -> None:
    claude = Claude(answered(Decimal(0)))
    with pytest.raises(SpendingRefused) as error:
        Metered(claude, Book(room=False), "run", LIMITS).complete(None)
    assert (error.value.kind, error.value.retryable) == ("spending_limit", False)
    assert claude.calls == 0


@pytest.mark.parametrize(
    ("answer", "settled"),
    [
        (ModelError(kind="RateLimitError"), [(1, Decimal(0))]),
        # Nobody knows what it cost: the reservation stays.
        (ModelError(kind="APITimeoutError", may_be_billed=True), []),
        (RuntimeError("the program is dying"), []),
        (answered(None), []),
    ],
)
def test_what_becomes_of_the_reservation(answer, settled) -> None:
    book, claude = Book(), Claude(answer)
    try:
        Metered(claude, book, "design", LIMITS).complete(None)
    except type(answer):
        pass
    assert (len(book.reserved), book.settled) == (1, settled)


def test_too_small_a_token_budget_reserves_nothing() -> None:
    book = Book()
    with pytest.raises(TokenBudgetTooSmall):
        Metered(Claude(None, tokens=0), book, "run", LIMITS).complete(None)
    assert book.reserved == []


def test_a_model_without_a_known_price_is_refused_at_once() -> None:
    claude = Claude(None)
    claude.pin = ModelPin(provider="anthropic", model="claude-new")
    with pytest.raises(ValueError):
        Metered(claude, Book(), "run", LIMITS)


def test_the_worker_always_meters_both_models() -> None:
    import inspect

    from praxis import worker

    source = inspect.getsource(worker.main)
    assert source.count("Metered(") == 2
    assert "work(conn, model, tools, stop, designer)" in source
    assert spending.highest_price("claude-sonnet-5-6") == 10
