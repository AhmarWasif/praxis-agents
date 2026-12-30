"""Checks before a hosted program starts: it has what it needs, and nothing it
must not have. A secret in the wrong place stops the program instead of waiting
to be found.
"""

import os
import re
import tempfile
from collections.abc import Mapping, MutableMapping
from typing import Literal
from urllib.parse import unquote, urlsplit

Program = Literal["api", "worker", "demo"]

_DATABASE = {"PRAXIS_DATABASE_URL"}
_NEEDS: dict[Program, set[str]] = {
    "api": {
        *_DATABASE,
        "PRAXIS_GATEWAY_KEYS",
        "PRAXIS_AUTH_URL",
        "PRAXIS_OWNER_ID",
    },
    "worker": {*_DATABASE, "ANTHROPIC_API_KEY"},
    "demo": {*_DATABASE, "PRAXIS_GATEWAY_KEYS"},
}
# Any variable that looks like a secret and is not one of the program's own.
_SECRET = re.compile(r"ANTHROPIC|CLAUDE|GITHUB|SUPABASE|_TOKEN|_KEY|PASSWORD")
# Set by the host itself, or a limit on tokens rather than a token.
_NO_SECRET = re.compile(r"^RAILWAY_(?!.*TOKEN)|^GPG_KEY$|_OUTPUT_TOKENS$")
_NEVER = ("PRAXIS_DEVELOPER_MODE", "PRAXIS_ALLOW_LIVE_WRITES")


class WrongSetup(Exception):
    """Holds names of variables, never their values."""


def hosted(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get("PRAXIS_HOSTED") == "1"


def check_setup(
    program: Program, environ: Mapping[str, str] = os.environ
) -> None:
    """Raises ``WrongSetup``."""
    needs = _NEEDS[program]
    if missing := sorted(n for n in needs if not environ.get(n, "").strip()):
        raise WrongSetup("missing: " + ", ".join(missing))
    extra = sorted(
        name
        for name, value in environ.items()
        if value.strip()
        and name not in needs
        and (
            name in _NEVER
            or (_SECRET.search(name) and not _NO_SECRET.search(name))
        )
    )
    if extra:
        raise WrongSetup("must not be set here: " + ", ".join(extra))
    if environ.get("PRAXIS_TOOL_MODE", "sandbox") != "sandbox":
        raise WrongSetup("PRAXIS_TOOL_MODE must be sandbox")
    login = unquote(urlsplit(environ["PRAXIS_DATABASE_URL"]).username or "")
    # The pooler adds the project to the name of the role.
    if login.partition(".")[0] != f"praxis_{program}":
        raise WrongSetup(
            f"PRAXIS_DATABASE_URL must be the login of praxis_{program}"
        )


def write_certificate(environ: MutableMapping[str, str] = os.environ) -> None:
    """A host stores text, the database driver wants a file."""
    text = environ.get("PRAXIS_DATABASE_CA_PEM", "").strip()
    if text and not environ.get("PRAXIS_DATABASE_CA_CERT"):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".crt", delete=False
        ) as file:
            file.write(text + "\n")
        environ["PRAXIS_DATABASE_CA_CERT"] = file.name


def prepare(program: Program) -> None:
    check_setup(program)
    write_certificate()
