"""JWT auth (dev bypass + HS256). Same role names as Jarvis for BFF passthrough."""

from __future__ import annotations

import os
from dataclasses import dataclass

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


@dataclass(frozen=True, slots=True)
class UserContext:
    user_id: str
    roles: tuple[str, ...]


def caller_identity(user: UserContext) -> str:
    """"human:<user>" for a person; agent, bot and service ids stay as they are."""
    uid = (user.user_id or "").strip()
    lower = uid.lower()
    if lower == "system" or lower.startswith(("agent", "bot", "svc:", "service:", "service-account")):
        return uid
    if lower.startswith("human:"):
        return uid
    return f"human:{uid}"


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


def decode_token(token: str) -> UserContext:
    if bypass_auth():
        claims = _decode_unverified(token)
    else:
        secret = os.environ.get("DEV_AGENT_JWT_SECRET", "").strip()
        if not secret:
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
    return UserContext(user_id=user_id, roles=_roles_from_claims(claims))


async def require_user(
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
