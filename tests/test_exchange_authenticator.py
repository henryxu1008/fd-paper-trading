"""Exercise the same OTP gate used by the exchange and its classic workspace."""

import asyncio
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from passlib.totp import TOTP

from fd_paper_trading.paper_exchange import access
from fd_paper_trading.paper_exchange.authenticator import Authenticator
from test_exchange_security import PASSWORD, SEC, api_token, login, profile
from test_paper_exchange import venue, wallet

FACTOR = SEC + "/authenticator/"
VERIFY = {"current_password": PASSWORD}


@pytest.fixture
async def account(venue, monkeypatch):
    v = venue
    v.app.state.exchange_factor_key = Fernet.generate_key().decode()
    v.person = (await wallet(v))["user"]
    v.ts = access.now()
    monkeypatch.setattr(access, "now", lambda: v.ts)
    return v


async def start(v):
    response = await v.client.post(FACTOR + "start", headers=v.auth, json=VERIFY)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    key = TOTP.from_uri(data["uri"])
    assert key.base32_key == data["secret"]
    assert key.issuer == "FD Paper Local"
    return key


async def enable(v, key):
    response = await v.client.post(FACTOR + "enable", headers=v.auth, json={"code": key.generate(v.ts).token})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    codes = response.json()["codes"]
    assert len(set(codes)) == 8
    return codes


async def authenticate(v, code=None, password=PASSWORD):
    return await v.client.post("/api/v1/auth/login", json={
        "email": v.person["email"], "password": password, "factor": code,
    })


async def test_enrollment_requires_current_password_otp_session_and_unexpired_setup(account):
    v = account
    second = await login(v, v.person["email"])
    token = await api_token(v, v.auth)
    assert (await v.client.post(FACTOR + "start", headers=token, json=VERIFY)).status_code == 403
    wrong = await v.client.post(FACTOR + "start", headers=v.auth, json={"current_password": "bad"})
    assert wrong.status_code == 403 and "secret" not in wrong.text
    key = await start(v)
    assert not (await profile(v, second))["authenticator_enabled"]
    code = key.generate(v.ts).token
    assert (await v.client.post(FACTOR + "enable", headers=second, json={"code": code})).status_code == 409
    invalid = await v.client.post(FACTOR + "enable", headers=v.auth, json={"code": "not-a-code"})
    assert invalid.status_code == 422 and "not-a-code" not in invalid.text
    v.ts += 301
    expired = await v.client.post(FACTOR + "enable", headers=v.auth, json={"code": key.generate(v.ts).token})
    assert expired.status_code == 409
    assert (await authenticate(v)).status_code == 200
    key = await start(v)
    codes = await enable(v, key)
    await profile(v, second, 401)
    await profile(v, token, 401)
    info = await profile(v, v.auth)
    assert info["authenticator_enabled"] and info["backup_count"] == 8 and len(info["sessions"]) == 1
    assert key.base32_key not in str(info) and all(c not in str(info) for c in codes)
    assert (await v.client.post(FACTOR + "start", headers=v.auth, json=VERIFY)).status_code == 409
    async with v.app.state.db.session_factory() as db:
        row = await db.get(Authenticator, UUID(v.person["id"]))
        assert key.key not in row.sealed_seed
        assert all(c.replace("-", "") not in str(row.backup_digests) for c in codes)


async def test_each_otp_and_backup_consumed_once_at_session_issue(account):
    v = account
    key = await start(v)
    codes = await enable(v, key)
    wrong = await authenticate(v, password="wrong")
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_credentials"
    need = await authenticate(v)
    assert need.status_code == 403 and need.json()["error"]["code"] == "factor_required"
    assert "access_token" not in need.text
    assert (await authenticate(v, key.generate(v.ts).token)).status_code == 403
    v.ts += 90
    for code in [key.generate(v.ts).token, codes[0].lower().replace("-", "")]:
        responses = await asyncio.gather(authenticate(v, code), authenticate(v, code))
        assert sorted(r.status_code for r in responses) == [200, 403]
    info = await profile(v, v.auth)
    assert info["backup_count"] == 7 and len(info["sessions"]) == 3
    assert sum(e["action"] == "backup_used" for e in info["events"]) == 1


async def test_rotation_disable_and_key_loss_fail_closed(account):
    v = account
    key = await start(v)
    old = await enable(v, key)
    v.ts += 60
    op = {**VERIFY, "code": key.generate(v.ts).token}
    r = await v.client.post(FACTOR + "backups", headers=v.auth, json=op)
    assert r.status_code == 200
    new = r.json()["codes"]
    assert set(old).isdisjoint(new)
    assert (await authenticate(v, old[0])).status_code == 403
    assert (await v.client.post(FACTOR + "disable", headers=v.auth, json=op)).status_code == 403
    v.ts += 60
    original = v.app.state.exchange_factor_key
    for bad_key in [None, Fernet.generate_key()]:
        v.app.state.exchange_factor_key = bad_key
        assert (await authenticate(v)).status_code == 403
        assert (await authenticate(v, key.generate(v.ts).token)).status_code == 503
    assert (await authenticate(v, new[0])).status_code == 200
    v.app.state.exchange_factor_key = original
    assert (await authenticate(v, key.generate(v.ts).token)).status_code == 200
    r = await v.client.post(FACTOR + "disable", headers=v.auth, json={**VERIFY, "code": new[1]})
    assert r.status_code == 204
    info = await profile(v, v.auth)
    assert not info["authenticator_enabled"] and not info["backup_count"] and len(info["sessions"]) == 1
    assert (await authenticate(v)).status_code == 200


async def test_reset_password_and_server_restart_preserve_the_factor(account):
    v = account
    key = await start(v)
    codes = await enable(v, key)
    recovery = (await v.client.post(SEC + "/recovery", headers=v.auth, json=VERIFY)).json()["code"]
    new_password = "new-password-after-recovery"
    reset = await v.client.post(SEC + "/recover", json={
        "email": v.person["email"], "code": recovery, "new_password": new_password,
    })
    assert reset.status_code == 204
    v.app.state.exchange_instance = UUID(int=1)
    assert (await authenticate(v, password=new_password)).status_code == 403
    assert (await authenticate(v, recovery, new_password)).status_code == 403
    assert (await authenticate(v, codes[0], new_password)).status_code == 200
    v.ts += 60
    assert (await authenticate(v, key.generate(v.ts).token, new_password)).status_code == 200
