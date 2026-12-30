"""Keycloak tokens are verified by JWKS; anything doubtful is refused."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from am_dev_agent.adapters.workflow.engine import is_human
from am_dev_agent.shared import auth

PREFIX = "DEV_AGENT"

RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER = "https://kc.test/realms/dev"


def _jwk(algorithm, key, kid: str, alg: str) -> dict:
    return {**json.loads(algorithm.to_jwk(key.public_key())), "kid": kid, "use": "sig", "alg": alg}


DOCUMENT = json.dumps(
    {"keys": [_jwk(RSAAlgorithm, RSA_KEY, "rsa-1", "RS256"), _jwk(ECAlgorithm, EC_KEY, "ec-1", "ES256")]}
).encode()


HITS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:
        HITS.append(self.path)
        body = b"not json" if self.path.startswith("/garbage") else DOCUMENT
        self.send_response(500 if self.path.startswith("/broken") else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def jwks_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def token(key=RSA_KEY, alg: str = "RS256", kid: str | None = "rsa-1", **claims) -> str:
    body = {"sub": "alice", "exp": int(time.time()) + 300, "iss": ISSUER,
            "realm_access": {"roles": ["jarvis-approver"]}, **claims}
    body = {k: v for k, v in body.items() if v is not None}
    return jwt.encode(body, key, algorithm=alg, headers={"kid": kid} if kid else None)


def _reject(tok: str) -> int:
    with pytest.raises(HTTPException) as caught:
        auth.decode_token(tok)
    return caught.value.status_code


@pytest.fixture(autouse=True)
def _env(monkeypatch, jwks_server):
    for name in ("BYPASS_AUTH", "JWT_SECRET", "JWT_ISSUER", "JWT_ALLOWED_AZP"):
        monkeypatch.delenv(f"{PREFIX}_{name}", raising=False)
    monkeypatch.setenv(f"{PREFIX}_JWKS_URL", f"{jwks_server}/certs")
    monkeypatch.setenv(f"{PREFIX}_JWT_ISSUER", ISSUER)


@pytest.mark.parametrize("key,alg,kid", [(RSA_KEY, "RS256", "rsa-1"), (EC_KEY, "ES256", "ec-1")])
def test_token_signed_by_a_published_key_is_accepted(key, alg, kid):
    user = auth.decode_token(token(key, alg, kid, aud="account"))
    assert user.user_id == "alice" and user.roles == ("jarvis-approver",)


@pytest.mark.parametrize(
    "tok",
    [
        token(exp=int(time.time()) - 60),
        token(exp=None),
        token(key=OTHER_KEY),
        token(key=OTHER_KEY, kid="unknown"),
        token(kid=None),
        token(key="k" * 48, alg="HS256"),
        token(key="", alg="none"),
        "not-a-token",
    ],
    ids=["expired", "no-exp", "wrong-key", "unknown-kid", "no-kid", "hs256", "unsigned", "garbage"],
)
def test_token_is_refused(tok):
    assert _reject(tok) == 401


def test_issuer_is_checked_when_set(monkeypatch):
    monkeypatch.setenv(f"{PREFIX}_JWT_ISSUER", ISSUER)
    assert auth.decode_token(token()).user_id == "alice"
    assert _reject(token(iss="https://evil.test")) == 401
    assert _reject(token(iss=None)) == 401


@pytest.mark.parametrize("url", ["http://127.0.0.1:9/certs", "{server}/broken", "{server}/garbage"])
def test_unreadable_jwks_never_accepts(monkeypatch, jwks_server, url):
    monkeypatch.setenv(f"{PREFIX}_JWKS_URL", url.format(server=jwks_server))
    assert _reject(token()) == 503


def test_shared_secret_still_works_beside_jwks(monkeypatch):
    secret = "s" * 48
    monkeypatch.setenv(f"{PREFIX}_JWT_SECRET", secret)
    assert auth.decode_token(token(key=secret, alg="HS256")).user_id == "alice"
    assert auth.decode_token(token()).user_id == "alice"
    assert _reject(token(key="x" * 48, alg="HS256")) == 401
    # a token meant for the JWKS path never falls back to the secret
    assert _reject(token(key=OTHER_KEY)) == 401


def test_nothing_configured_is_503(monkeypatch):
    monkeypatch.delenv(f"{PREFIX}_JWKS_URL")
    assert _reject(token()) == 503


def test_a_service_account_is_not_a_person():
    user = auth.decode_token(token(preferred_username="service-account-ci"))
    assert not is_human(auth.caller_identity(user))
    person = auth.decode_token(token(preferred_username="alice"))
    assert auth.caller_identity(person) == "human:alice"


def test_the_issuer_must_be_set_with_the_keys(monkeypatch):
    monkeypatch.delenv(f"{PREFIX}_JWT_ISSUER")
    assert _reject(token()) == 503


@pytest.mark.parametrize("role,left", [
    ("jarvis-approver", "jarvis-operator"), ("jarvis-admin", "jarvis-operator"),
    ("am-admin", "jarvis-operator"), ("jarvis-prod-approver", "jarvis-viewer"),
    ("jarvis-operator", "jarvis-operator"), ("jarvis-viewer", "jarvis-viewer"),
])
def test_a_shared_secret_token_is_never_approver_or_admin(monkeypatch, role, left):
    secret = "s" * 48
    monkeypatch.setenv(f"{PREFIX}_JWT_SECRET", secret)
    user = auth.decode_token(token(key=secret, alg="HS256", realm_access={"roles": [role]}))
    assert user.roles == (left,)


def test_shared_secret_roles_are_untouched_without_jwks(monkeypatch):
    secret = "s" * 48
    monkeypatch.setenv(f"{PREFIX}_JWT_SECRET", secret)
    monkeypatch.delenv(f"{PREFIX}_JWKS_URL")
    assert auth.decode_token(token(key=secret, alg="HS256")).roles == ("jarvis-approver",)


def test_unknown_key_ids_force_one_refresh_per_window(monkeypatch, jwks_server):
    monkeypatch.setenv(f"{PREFIX}_JWKS_URL", f"{jwks_server}/counted")
    auth.decode_token(token())
    HITS.clear()
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    for i in range(5):
        assert _reject(token(kid=f"nope-{i}")) == 401
    assert len(HITS) == 1
    now[0] += 31
    assert _reject(token(kid="nope-again")) == 401
    assert len(HITS) == 2
    assert auth.decode_token(token()).user_id == "alice"


@pytest.mark.parametrize("claims", [
    {"preferred_username": "alice", "client_id": "ci"},
    {"preferred_username": "alice", "clientId": "ci"},
    {},
    {"preferred_username": ""},
], ids=["client_id", "clientId", "no-username", "empty-username"])
def test_a_client_token_is_not_a_person(claims):
    assert not is_human(auth.caller_identity(auth.decode_token(token(**claims))))


def test_a_client_claim_on_a_shared_secret_token_is_not_a_person(monkeypatch):
    secret = "s" * 48
    monkeypatch.setenv(f"{PREFIX}_JWT_SECRET", secret)
    monkeypatch.delenv(f"{PREFIX}_JWKS_URL")
    machine = auth.decode_token(token(key=secret, alg="HS256", client_id="ci"))
    assert not is_human(auth.caller_identity(machine))
    person = auth.decode_token(token(key=secret, alg="HS256"))
    assert auth.caller_identity(person) == "human:alice"


@pytest.mark.parametrize("azp", ["web", "cli"])
def test_a_listed_client_is_accepted(monkeypatch, azp):
    monkeypatch.setenv(f"{PREFIX}_JWT_ALLOWED_AZP", " web , cli,")
    assert auth.decode_token(token(azp=azp)).user_id == "alice"


@pytest.mark.parametrize("azp", ["other", "", "we", None])
def test_an_unlisted_client_is_refused(monkeypatch, azp):
    monkeypatch.setenv(f"{PREFIX}_JWT_ALLOWED_AZP", "web,cli")
    assert _reject(token(azp=azp)) == 401


@pytest.mark.parametrize("value", [None, "", " , "])
def test_any_client_is_accepted_when_no_list_is_set(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv(f"{PREFIX}_JWT_ALLOWED_AZP", value)
    assert auth.decode_token(token(azp="anyone")).user_id == "alice"
    assert auth.decode_token(token()).user_id == "alice"


def test_the_client_list_does_not_apply_to_shared_secret_tokens(monkeypatch):
    secret = "s" * 48
    monkeypatch.setenv(f"{PREFIX}_JWT_SECRET", secret)
    monkeypatch.setenv(f"{PREFIX}_JWT_ALLOWED_AZP", "web")
    assert auth.decode_token(token(key=secret, alg="HS256")).user_id == "alice"
