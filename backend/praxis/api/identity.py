"""Proof of who asks, for the hosted API: a sign-in token of Supabase Auth.

The web app sends the token on, but its word is not enough. Everything is
checked here again, and there is exactly one person it may name.
"""

from typing import Any, Protocol
from uuid import UUID

import jwt
from starlette.datastructures import Headers

from praxis.api.access import Refused

# Only signatures made with a private key. With HS256, whoever can check a token
# could also make one, and a public key could be passed off as the secret.
ALGORITHMS = ["ES256", "RS256"]
AUDIENCE = "authenticated"
LEEWAY_SECONDS = 10


class Keys(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


def published_keys(auth_url: str) -> Keys:
    """Supabase's public keys, fetched when first needed and kept."""
    return jwt.PyJWKClient(
        f"{auth_url}/.well-known/jwks.json", lifespan=600, timeout=5
    )


class OwnerIdentity:
    def __init__(self, auth_url: str, owner_id: UUID, keys: Keys) -> None:
        self._issuer, self._owner, self._keys = auth_url, str(owner_id), keys

    def __call__(self, headers: Headers) -> str:
        kind, _, token = headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not token:
            raise Refused(401, "not_signed_in")
        try:
            key = self._keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=AUDIENCE,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise Refused(503, "sign_in_check_unavailable") from None
        except (jwt.PyJWTError, TypeError, ValueError):
            # The last two: a signature made with another kind of key.
            raise Refused(401, "not_signed_in") from None
        if (
            claims.get("role") != "authenticated"
            or claims.get("is_anonymous") is not False
            or claims["sub"] != self._owner
        ):
            raise Refused(403, "not_the_owner")
        return claims["sub"]
