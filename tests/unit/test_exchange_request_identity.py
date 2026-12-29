"""A verified bearer may only be reused inside one request and one UTC second."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import Request
from jose import jwt

from fd_paper_trading.auth import dependencies, security
from fd_paper_trading.auth.dependencies import RequestIdentity
from fd_paper_trading.config import Settings


@pytest.fixture
def auth(monkeypatch):
    settings = Settings(_env_file=None, jwt_secret="request-identity-test", jwt_algorithm="HS256",
                        jwt_expiry_minutes=1, jwt_issuer="request-identity-test")
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    owner, sid = uuid4(), uuid4()
    start = 1_800_000_000
    auth = SimpleNamespace(
        settings=settings, now=start + .25, identity=(owner, sid),
        app=SimpleNamespace(state=SimpleNamespace(exchange_instance=uuid4())),
        decode=Mock(wraps=jwt.decode),
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(auth.now, tz)

    # Drive the request check and real JOSE claim validation from the same clock.
    monkeypatch.setattr(dependencies, "time", SimpleNamespace(time=lambda: auth.now))
    monkeypatch.setattr(security, "datetime", Clock)
    monkeypatch.setattr(jwt, "datetime", Clock)
    monkeypatch.setattr(jwt, "decode", auth.decode)
    claims = dict(sub=str(owner), sid=str(sid), type="access", nbf=start - 10, exp=start + 10)
    auth.token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    auth.request = _request(auth.app, auth.token)
    return auth


def _request(app, token):
    headers = [] if token is None else [(b"authorization", f"Bearer {token}".encode())]
    return Request({"type": "http", "app": app, "headers": headers})


def test_verified_bearer_is_local_to_one_request(auth):
    proof = RequestIdentity(auth.request)
    assert proof.identity == auth.identity
    auth.now += .5
    assert proof.valid(auth.request)
    assert auth.decode.call_count == 1

    other = _request(auth.app, auth.token)
    assert not proof.valid(other)
    fresh = RequestIdentity(other)
    assert fresh.identity == auth.identity
    assert fresh.valid(other)
    assert auth.decode.call_count == 2


@pytest.mark.parametrize("change", ["token", "instance"])
def test_changed_request_context_invalidates_proof(auth, change):
    proof = RequestIdentity(auth.request)
    assert proof.identity == auth.identity
    if change == "instance":
        auth.app.state.exchange_instance = uuid4()
    else:
        # Even a second valid token for the same principal cannot replace this bearer.
        owner, sid = auth.identity
        token = security.create_access_token(owner, settings=auth.settings, session_id=sid)
        auth.request.scope["headers"][:] = _request(auth.app, token).scope["headers"]
        assert dependencies.jwt_identity(token, auth.app.state.exchange_instance) == auth.identity
    assert not proof.valid(auth.request)


@pytest.mark.parametrize(("key", "value"), [("jwt_secret", "rotated-test-key"), ("jwt_algorithm", "HS512")])
def test_signer_change_in_same_second_forces_verification(auth, key, value):
    proof = RequestIdentity(auth.request)
    assert proof.identity == auth.identity
    setattr(auth.settings, key, value)
    assert not proof.valid(auth.request)
    assert auth.decode.call_count == 2


@pytest.mark.parametrize(("seconds", "valid"), [(1, True), (-1, True), (11, False), (-11, False)])
def test_clock_change_rechecks_signature_and_time_claims(auth, seconds, valid):
    proof = RequestIdentity(auth.request)
    assert proof.identity == auth.identity
    auth.now += seconds
    assert proof.valid(auth.request) is valid
    assert auth.decode.call_count == 2


@pytest.mark.parametrize("token", [None, "invalid"])
def test_missing_or_invalid_bearer_never_produces_a_proof(auth, token):
    request = _request(auth.app, token)
    proof = RequestIdentity(request)
    assert proof.identity is None
    assert not proof.valid(request)
