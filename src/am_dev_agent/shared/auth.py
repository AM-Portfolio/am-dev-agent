"""JWT auth (dev bypass, shared secret, or issuer keys by JWKS). Same role names as Jarvis for BFF passthrough."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from am_dev_agent.shared.config import bypass_auth

_bearer = HTTPBearer(auto_error=False)

_READ_ROLES = frozenset(
    {
        "jarvis-viewer",
        "jarvis-operator",
        "jarvis-approver",
        "jarvis-admin",
        "jarvis-prod-approver",
        "am-admin",
        "am-ops",
        "am-viewer",
        "dev-agent-reader",
        "dev-agent-operator",
    }
)
_MUTATE_ROLES = frozenset(
    {
        "jarvis-operator",
        "jarvis-approver",
        "jarvis-admin",
        "am-admin",
        "am-ops",
        "dev-agent-operator",
    }
)
_ADMIN_ROLES = frozenset({"jarvis-admin", "am-admin"})
# Who may decide a design. The same set as Jarvis.
_APPROVE_ROLES = frozenset({"jarvis-approver", "jarvis-admin", "jarvis-prod-approver", "am-admin"})


@dataclass(frozen=True, slots=True)
class UserContext:
    user_id: str
    roles: tuple[str, ...]
    person: bool = True  # False for a machine's token, whatever its subject looks like


def caller_identity(user: UserContext) -> str:
    """"human:<user>" for a person; agent, bot and service ids stay as they are."""
    uid = (user.user_id or "").strip()
    lower = uid.lower()
    if lower == "system" or lower.startswith(("agent", "bot", "svc:", "service:", "service-account")):
        return uid
    if not user.person:
        return f"service:{uid}"
    if lower.startswith("human:"):
        return uid
    return f"human:{uid}"


def is_approver(user: UserContext) -> bool:
    """A person who could approve a design."""
    return bool(set(user.roles) & _APPROVE_ROLES) and caller_identity(user).startswith("human:")


def _roles_from_claims(claims: dict) -> tuple[str, ...]:
    realm = claims.get("realm_access") or {}
    roles = realm.get("roles") if isinstance(realm, dict) else None
    if isinstance(roles, list):
        return tuple(str(r) for r in roles)
    raw = claims.get("roles") or []
    if isinstance(raw, list):
        return tuple(str(r) for r in raw)
    return ()


def _decode_unverified(token: str) -> dict:
    try:
        return jwt.decode(
            token,
            options={"verify_signature": False, "verify_aud": False},
            algorithms=["HS256", "RS256", "none"],
        )
    except jwt.PyJWTError:
        import base64
        import json

        parts = token.split(".")
        if len(parts) < 2:
            raise
        pad = "=" * (-len(parts[1]) % 4)
        raw = base64.urlsafe_b64decode(parts[1] + pad)
        claims = json.loads(raw.decode("utf-8"))
        if not isinstance(claims, dict):
            raise
        return claims


_JWKS_ALGORITHMS = ["RS256", "ES256"]  # never HS*: the public key is public


_REFRESH_EVERY_SEC = 30.0
# Roles a shared-secret token loses once the issuer's keys are configured.
_PRIVILEGED_ROLES = frozenset({"jarvis-approver", "jarvis-admin", "jarvis-prod-approver", "am-admin"})


class _ThrottledJWKClient(jwt.PyJWKClient):
    """An unknown key id forces a refetch, and anyone can send one: at most one per window."""

    _forced_at = float("-inf")
    _lock = threading.Lock()

    def get_signing_keys(self, refresh: bool = False) -> list[jwt.PyJWK]:
        if refresh:
            with self._lock:
                now = time.monotonic()
                refresh = now - self._forced_at >= _REFRESH_EVERY_SEC
                if refresh:
                    self._forced_at = now
        return super().get_signing_keys(refresh)


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    # The realm sits behind a proxy that answers Python's default agent with 403.
    return _ThrottledJWKClient(url, timeout=5, headers={"User-Agent": "am-dev-agent"})


def _without_privileges(roles: tuple[str, ...]) -> tuple[str, ...]:
    """Keep what the token could read or change; never approver or admin."""
    lost = set(roles) & _PRIVILEGED_ROLES
    if not lost:
        return roles
    stand_in = "jarvis-operator" if lost & _MUTATE_ROLES else "jarvis-viewer"
    kept = [r for r in roles if r not in _PRIVILEGED_ROLES and r != stand_in]
    return (*kept, stand_in)


def _is_hmac(token: str) -> bool:
    try:
        return str(jwt.get_unverified_header(token).get("alg", "")).startswith("HS")
    except jwt.PyJWTError:
        return False


def _invalid() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")


def _decode_jwks(token: str, url: str) -> dict:
    """Verify with the issuer's published keys. Anything doubtful is refused."""
    issuer = os.environ.get("DEV_AGENT_JWT_ISSUER", "").strip()
    if not issuer:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="JWT verification not configured",
        )
    try:
        key = _jwks_client(url).get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="signing keys unreachable"
        ) from exc
    except jwt.PyJWTError as exc:
        raise _invalid() from exc
    except Exception as exc:  # an answer that is not a key set
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="signing keys unreadable"
        ) from exc
    try:
        claims = jwt.decode(
            token,
            key.key,
            algorithms=_JWKS_ALGORITHMS,
            issuer=issuer,
            # Keycloak access tokens name other clients in aud; roles decide access.
            options={"require": ["exp"], "verify_aud": False},
        )
    except Exception as exc:
        raise _invalid() from exc
    listed = os.environ.get("DEV_AGENT_JWT_ALLOWED_AZP", "")
    allowed = {name.strip() for name in listed.split(",") if name.strip()}
    if allowed and claims.get("azp") not in allowed:
        raise _invalid()
    return claims


def decode_token(token: str) -> UserContext:
    jwks_url = os.environ.get("DEV_AGENT_JWKS_URL", "").strip()
    secret = os.environ.get("DEV_AGENT_JWT_SECRET", "").strip()
    if bypass_auth():
        claims = _decode_unverified(token)
    elif jwks_url and not _is_hmac(token):
        claims = _decode_jwks(token, jwks_url)
    else:
        if not secret:
            if jwks_url:
                raise _invalid()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="JWT verification not configured",
            )
        try:
            claims = jwt.decode(token, secret, algorithms=["HS256", "RS256"])
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token"
            ) from exc
    user_id = str(claims.get("sub") or claims.get("userId") or "").strip()
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="missing subject"
        )
    by_keys = bool(jwks_url) and not _is_hmac(token) and not bypass_auth()
    # A client's own token has a client id, or (a Keycloak service account) a UUID subject
    # and either no username or a "service-account-" one.
    name = str(claims.get("preferred_username") or "")
    person = not (
        claims.get("client_id")
        or claims.get("clientId")
        or name.startswith("service-account")
        or (by_keys and not name)
    )
    roles = _roles_from_claims(claims)
    if jwks_url and _is_hmac(token) and not bypass_auth():
        roles = _without_privileges(roles)
    return UserContext(user_id=user_id, roles=roles, person=person)


def require_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> UserContext:
    if creds is None or not creds.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="missing bearer token"
        )
    return decode_token(creds.credentials)


def require_read(user: UserContext = Depends(require_user)) -> UserContext:
    if not (set(user.roles) & _READ_ROLES):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="forbidden")
    return user


def require_mutate(user: UserContext = Depends(require_user)) -> UserContext:
    if not (set(user.roles) & _MUTATE_ROLES):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="forbidden")
    return user


def require_approve(user: UserContext = Depends(require_user)) -> UserContext:
    if not (set(user.roles) & _APPROVE_ROLES):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="only an approver may decide a design"
        )
    return user


def require_admin(user: UserContext = Depends(require_user)) -> UserContext:
    if not (set(user.roles) & _ADMIN_ROLES):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="only an admin may do this")
    return user
