"""JWT validation against Keycloak (OIDC).

NOTE: this module is intentionally duplicated in all four TaborApp services
(member, event, product, order). Keep the copies identical.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import get_settings
from app.core.errors import ApiError

_bearer = HTTPBearer(auto_error=False, description="Dostopni žeton Keycloak (realm taborapp)")


@dataclass(frozen=True)
class CurrentUser:
    sub: str
    email: str | None
    first_name: str | None
    last_name: str | None
    roles: frozenset[str]
    token: str

    def has_role(self, role: str) -> bool:
        return role in self.roles

    @property
    def full_name(self) -> str:
        name = " ".join(p for p in (self.first_name, self.last_name) if p)
        return name or self.email or self.sub


class JWKSCache:
    """Caches the realm signing keys; refreshes when an unknown `kid` shows up."""

    def __init__(self, url: str, min_refresh_seconds: float = 10.0) -> None:
        self._url = url
        self._min_refresh = min_refresh_seconds
        self._keys: dict[str, Any] = {}
        self._last_refresh = 0.0
        self._lock = asyncio.Lock()

    async def get_key(self, kid: str) -> Any:
        if kid not in self._keys:
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            raise ApiError(401, "unauthorized", "Žeton je podpisan z neznanim ključem.")
        return key

    async def _refresh(self) -> None:
        async with self._lock:
            if self._keys and time.monotonic() - self._last_refresh < self._min_refresh:
                return
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.get(self._url)
                    resp.raise_for_status()
                    jwks = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise ApiError(
                    503, "identity_provider_unavailable", "Ponudnik identitete trenutno ni dosegljiv."
                ) from exc
            keys: dict[str, Any] = {}
            for jwk in jwks.get("keys", []):
                if jwk.get("kty") == "RSA" and jwk.get("use", "sig") == "sig" and "kid" in jwk:
                    keys[jwk["kid"]] = jwt.PyJWK(jwk).key
            self._keys = keys
            self._last_refresh = time.monotonic()


_jwks: JWKSCache | None = None


def get_jwks_cache() -> JWKSCache:
    global _jwks
    if _jwks is None:
        _jwks = JWKSCache(get_settings().jwks_url)
    return _jwks


async def decode_token(token: str) -> CurrentUser:
    settings = get_settings()
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise ApiError(401, "unauthorized", "Neveljaven dostopni žeton.") from exc
    kid = header.get("kid")
    if not kid or header.get("alg") != "RS256":
        raise ApiError(401, "unauthorized", "Neveljaven dostopni žeton.")
    key = await get_jwks_cache().get_key(kid)
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=settings.oidc_audience,
            issuer=settings.oidc_issuer_url.rstrip("/"),
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(401, "token_expired", "Dostopni žeton je potekel.") from exc
    except jwt.PyJWTError as exc:
        raise ApiError(401, "unauthorized", "Neveljaven dostopni žeton.") from exc
    roles = (claims.get("realm_access") or {}).get("roles") or []
    return CurrentUser(
        sub=claims["sub"],
        email=claims.get("email"),
        first_name=claims.get("given_name"),
        last_name=claims.get("family_name"),
        roles=frozenset(roles),
        token=token,
    )


async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> CurrentUser | None:
    if credentials is None:
        return None
    return await decode_token(credentials.credentials)


async def get_current_user(user: CurrentUser | None = Depends(get_optional_user)) -> CurrentUser:
    if user is None:
        raise ApiError(401, "unauthorized", "Za to dejanje se morate prijaviti.")
    return user


def require_role(*roles: str) -> Callable[..., Awaitable[CurrentUser]]:
    """Dependency factory: the user must hold at least one of the given realm roles."""

    async def dependency(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not any(user.has_role(r) for r in roles):
            raise ApiError(403, "forbidden", "Nimate pravic za to dejanje.")
        return user

    return dependency
