"""Shared fixtures: SQLite database, signed test tokens and a mocked Keycloak (respx)."""

import os
import tempfile
import time
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="taborapp-test-"))
ISSUER = "http://keycloak.test/auth/realms/taborapp"
MEMBER_URL = "http://member-service.test"
os.environ.update(
    {
        "DATABASE_URL": f"sqlite+aiosqlite:///{(_TMP / 'test.db').as_posix()}",
        "OIDC_ISSUER_URL": ISSUER,
        "OIDC_AUDIENCE": "taborapp-api",
        "FEATURES_FILE": str(_TMP / "features.yaml"),
        "MEMBER_SERVICE_URL": MEMBER_URL,
        "SERVICE_CLIENT_SECRET": "test-secret",
        "RETRY_ATTEMPTS": "2",
        "CB_FAIL_MAX": "3",
        "CB_RESET_SECONDS": "30",
        "HTTP_TIMEOUT_MS": "500",
    }
)

import jwt  # noqa: E402
import pytest  # noqa: E402
import respx  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.infrastructure.db import Base, get_engine  # noqa: E402
from app.infrastructure.member_client import (  # noqa: E402
    get_member_directory,
    get_service_token_provider,
)
from app.main import app  # noqa: E402

KID = "test-key"
_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_JWK = {**jwt.algorithms.RSAAlgorithm.to_jwk(_PRIVATE_KEY.public_key(), as_dict=True),
        "kid": KID, "use": "sig", "alg": "RS256"}


def make_token(
    sub: str = "user-1",
    roles: tuple[str, ...] = ("clan",),
    *,
    first_name: str = "Žiga",
    last_name: str = "Čuš",
    email: str = "ziga@example.com",
    audience: str = "taborapp-api",
    expires_in: int = 300,
) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER, "aud": audience, "sub": sub, "iat": now, "exp": now + expires_in,
        "email": email, "given_name": first_name, "family_name": last_name,
        "realm_access": {"roles": list(roles)},
    }
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})


def auth(sub: str = "user-1", roles: tuple[str, ...] = ("clan",), **kwargs: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(sub, roles, **kwargs)}"}


ADMIN = {"sub": "admin-1", "roles": ("admin",), "first_name": "Ada", "last_name": "Admin",
         "email": "admin@example.com"}


@pytest.fixture(autouse=True)
async def _database():
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    get_member_directory.cache_clear()
    get_service_token_provider.cache_clear()
    yield


@pytest.fixture(autouse=True)
def mock_http():
    """All outgoing HTTP is mocked; the JWKS endpoint is always available."""
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{ISSUER}/protocol/openid-connect/certs").respond(json={"keys": [_JWK]})
        yield router


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
