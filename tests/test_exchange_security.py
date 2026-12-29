"""Security invariants on the disposable local venue, including concurrent commands."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update

from fd_paper_trading.api.routes.ws import stream_identity
from fd_paper_trading.paper_exchange import access
from fd_paper_trading.paper_exchange.access import AdminAudit, Login, Recovery
from fd_paper_trading.paper_exchange.account_lifecycle import set_admin
from fd_paper_trading.paper_exchange.admin_cli import change
from test_paper_exchange import BASE, user, venue, wallet

SEC = BASE + "/security"
ADMIN = BASE + "/admin"
PASSWORD = "local-practice-123"


async def login(v, email, password=PASSWORD, status=200):
    response = await v.client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == status, response.text
    if status == 200:
        return {"Authorization": "Bearer " + response.json()["access_token"]}


async def profile(v, auth, status=200):
    r = await v.client.get(SEC, headers=auth)
    assert r.status_code == status, r.text
    if status == 200:
        assert "no-store" in r.headers["cache-control"]
        return r.json()


async def api_token(v, auth):
    result = await v.client.post("/api/v1/tokens", headers=auth, json={
        "name": "disposable", "current_password": PASSWORD,
    })
    assert "no-store" in result.headers["cache-control"]
    assert result.status_code == 201
    return {"Authorization": "Bearer " + result.json()["token"]}


async def role(v, email, grant=True):
    async with v.app.state.db.session_factory() as db:
        await set_admin(db, email, grant)


async def test_session_ownership_logout_and_stream_revocation(venue):
    v = venue
    email = (await wallet(v))["user"]["email"]
    assert (await v.client.post("/api/v1/tokens", headers=v.auth, json={"name": "bot"})).status_code == 403
    other = await login(v, email)
    stranger = await user(v.client)
    logins = (await profile(v, v.auth))["sessions"]
    assert len(logins) == 2 and sum(s["current"] for s in logins) == 1
    sid = next(s["id"] for s in logins if not s["current"])
    socket = SimpleNamespace(app=v.app, state=SimpleNamespace())
    token = other["Authorization"].split()[1]
    assert await stream_identity(socket, token)
    url = SEC + "/sessions/" + sid
    assert (await v.client.delete(url, headers=stranger)).status_code == 404
    assert (await v.client.delete(url, headers=other)).status_code == 404
    assert (await v.client.delete(url, headers=v.auth)).status_code == 204
    assert not await stream_identity(socket, token)
    await profile(v, other, 401)
    third = await login(v, email)
    assert (await v.client.post(SEC + "/revoke-others", headers=v.auth)).status_code == 204
    await profile(v, third, 401)
    assert len((await profile(v, v.auth))["sessions"]) == 1
    assert (await v.client.post(SEC + "/logout", headers=v.auth)).status_code == 204
    await profile(v, v.auth, 401)
    await profile(v, stranger)


@pytest.mark.parametrize("admit", [access.session_user, access.trading_owner])
async def test_simultaneous_activity_and_revocation_during_session_refresh(venue, monkeypatch, admit):
    state = venue.app.state
    uid = UUID((await wallet(venue))["user"]["id"])
    sid = UUID(next(s["id"] for s in (await profile(venue, venue.auth))["sessions"] if s["current"]))
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)

    async def age():
        async with state.db.session_factory.begin() as db:
            await db.execute(update(Login).where(Login.id == sid).values(last_seen=now - 60))

    await age()
    await asyncio.gather(*(wallet(venue) for _ in range(4)))
    async with state.db.session_factory() as db:
        assert (await db.get(Login, sid)).last_seen == now
    await age()
    async with state.db.session_factory() as db:
        commit = db.commit

        async def revoke_after_touch():
            await commit()
            async with state.db.session_factory.begin() as other:
                await other.execute(delete(Login).where(Login.id == sid))

        monkeypatch.setattr(db, "commit", revoke_after_touch)
        assert await admit(db, state.exchange_instance, uid, sid) is None
    await profile(venue, venue.auth, 401)


async def test_recovery_is_secret_single_use_and_revokes_sessions_and_tokens(venue):
    v = venue
    who = (await wallet(v))["user"]
    api_key = await api_token(v, v.auth)
    await profile(v, api_key, 403)
    assert (await v.client.post(SEC + "/recovery", headers=v.auth, json={"current_password": "wrong"})).status_code == 403

    async def generate():
        r = await v.client.post(SEC + "/recovery", headers=v.auth, json={"current_password": PASSWORD})
        assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
        return r.json()["code"]

    first = await generate()
    code = await generate()
    assert code != first and code not in str(await profile(v, v.auth))
    async with v.app.state.db.session_factory() as db:
        assert (await db.get(Recovery, UUID(who["id"]))).digest != code

    async def recover(email, key):
        return await v.client.post(SEC + "/recover", json={
            "email": email, "code": key, "new_password": "练习" * 13 + "A",
        })

    invalid = await recover(who["email"], first)
    assert invalid.status_code == 400 and invalid.json() == (await recover("missing@example.invalid", code)).json()
    pair = await asyncio.gather(*(recover(who["email"], code) for _ in range(2)))
    assert sorted(r.status_code for r in pair) == [204, 400]
    await profile(v, v.auth, 401)
    await profile(v, api_key, 401)
    await login(v, who["email"], status=401)
    await login(v, who["email"], "练习" * 13 + "B", 401)
    fresh = await login(v, who["email"], "练习" * 13 + "A")
    assert not (await profile(v, fresh))["recovery_enabled"]


async def test_password_change_enforces_reauthentication_and_revocation(venue):
    v = venue
    email = (await wallet(v))["user"]["email"]
    other = await login(v, email)
    token = await api_token(v, other)
    body = {"current_password": PASSWORD}
    assert (await v.client.post(SEC + "/recovery", headers=v.auth, json=body)).status_code == 200
    for current, new, expected in [("bad", "replacement-password", 403), (PASSWORD, "secret", 422),
                                   (PASSWORD, PASSWORD, 400), (PASSWORD, "password-new-456", 204)]:
        r = await v.client.post(SEC + "/password", headers=v.auth, json={"current_password": current, "new_password": new})
        assert r.status_code == expected and new not in r.text
    for auth in [other, token, v.auth]:
        await profile(v, auth, 401)
    fresh = await login(v, email, "password-new-456")
    data = await profile(v, fresh)
    assert not data["recovery_enabled"]
    assert "password_changed" in [e["action"] for e in data["events"]]


async def test_admin_permissions_auditing_and_access_lifecycle(venue):
    v = venue
    operator = (await wallet(v))["user"]
    target = await user(v.client)
    person = (await wallet(v, target))["user"]
    key = await api_token(v, target)
    url = ADMIN + "/users/" + person["id"]
    assert not person["is_admin"]
    assert (await v.client.get(ADMIN + "/users", headers=target)).status_code == 403
    await role(v, operator["email"])
    await profile(v, v.auth, 401)
    auth = await login(v, operator["email"])
    assert (await wallet(v, auth))["user"]["is_admin"]
    assert (await v.client.get(ADMIN + "/audit", headers=await api_token(v, auth))).status_code == 403
    assert (await v.client.get(ADMIN + "/audit", headers=target)).status_code == 403
    page = (await v.client.get(ADMIN + "/users", headers=auth, params={"q": person["email"]})).json()
    assert page["total"] == page["active"] == 1 and page["users"][0]["sessions"] == 1
    assert "password" not in str(page)
    assert (await v.client.get(ADMIN + "/users", headers=auth, params={"q": "%"})).json()["total"] == 0
    body = {"action": "disable", "password": PASSWORD, "reason": "test account", "request_id": str(uuid4())}
    assert (await v.client.post(url, headers=target, json=body)).status_code == 403
    assert (await v.client.post(url, headers=auth, json={**body, "password": "wrong"})).status_code == 403
    assert (await v.client.post(ADMIN + "/users/" + operator["id"], headers=auth, json=body)).status_code == 403
    assert (await v.client.post(url, headers=auth, json=body)).status_code == 200
    await profile(v, target, 401)
    await profile(v, key, 401)
    await login(v, person["email"], status=403)
    body.update(action="enable", request_id=str(uuid4()))
    assert (await v.client.post(url, headers=auth, json=body)).status_code == 200
    fresh = await login(v, person["email"])
    body.update(action="revoke", request_id=str(uuid4()))
    assert (await v.client.post(url, headers=auth, json=body)).status_code == 200
    await profile(v, fresh, 401)
    audit = await v.client.get(ADMIN + "/audit", headers=auth)
    assert [a["action"] for a in audit.json()["items"][:4]] == ["revoke", "enable", "disable", "grant_admin"]
    assert PASSWORD not in audit.text
    await role(v, operator["email"], False)
    await profile(v, auth, 401)
    assert (await v.client.get(ADMIN + "/audit", headers=await login(v, operator["email"]))).status_code == 403


async def test_adjustments_atomic_retries_and_insufficient_balance(venue):
    v = venue
    person = (await wallet(v))["user"]
    admin = (await wallet(v, await user(v.client)))["user"]
    await role(v, admin["email"])
    auth = await login(v, admin["email"])
    url = ADMIN + "/users/" + person["id"]
    body = {"action": "credit", "password": PASSWORD, "amount": "18.01000001",
            "reason": "training allowance", "request_id": str(uuid4())}

    async def post(**updates):
        return await v.client.post(url, json={**body, **updates}, headers=auth)

    for invalid in ["0", "1000001", "0.000000001", "-1", "NaN"]:
        assert (await post(amount=invalid)).status_code in (400, 422)
    results = await asyncio.gather(post(), post())
    assert {r.json()["replayed"] for r in results} == {True, False}
    assert (await post(amount="15")).status_code == 409
    assert (await post(action="debit", amount="19", request_id=str(uuid4()))).status_code == 400
    assert (await post(action="debit", amount="10", request_id=str(uuid4()))).status_code == 200
    data = await wallet(v)
    assert Decimal(data["funding_account"]) == Decimal("8.01000001") == Decimal(data["net_flow"])
    assert Decimal(data["pnl"]) == 0
    assert "training allowance" not in str(data) and data["history"]["entries"][0]["administrative"]
    async with v.app.state.db.session_factory() as db:
        audits = (await db.scalars(select(AdminAudit).where(AdminAudit.actor == admin["email"]))).all()
        assert len(audits) == 2


@pytest.mark.parametrize("url", ["", "sqlite+aiosqlite://", "postgresql+asyncpg://remote:5432/paper_trading_local",
                                "postgresql+asyncpg://localhost:5432/other"])
async def test_cli_rejects_unrelated_database(url):
    with pytest.raises(ValueError, match="loopback"):
        await change(url, "local@example.invalid", True, False)


async def test_duplicate_signup_cannot_grant_an_admin_and_limits_recovery(venue, monkeypatch):
    v = venue
    identity = {"email": f"{uuid4().hex}@example.invalid", "password": PASSWORD}
    monkeypatch.setattr("fd_paper_trading.api.routes.auth._admin_emails", lambda: {identity["email"]})
    responses = await asyncio.gather(*(
        v.client.post("/api/v1/auth/register", json=identity) for _ in range(2)
    ))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert not next(r.json()["is_admin"] for r in responses if r.status_code == 201)
    assert "/api/v1/groups" not in v.app.openapi()["paths"]
    result = await v.client.post("/api/v1/auth/login", json=identity)
    assert result.headers["cache-control"] == "no-store"
    assert "sid" not in result.json()
    invalid = {"email": identity["email"], "code": "invalid", "new_password": PASSWORD}
    responses = [await v.client.post(SEC + "/recover", json=invalid) for _ in range(11)]
    assert responses[-1].status_code == 429


async def test_venue_restart_and_legacy_password(venue):
    from fd_paper_trading.auth.security import hash_password
    from fd_paper_trading.persistence.repositories import UserRepository

    v = venue
    email = f"{uuid4().hex}@example.invalid"
    async with v.app.state.db.session_factory() as db:
        await UserRepository(db).create(email, hash_password(PASSWORD))
        await db.commit()
    previous = await login(v, email)
    v.app.state.exchange_instance = uuid4()
    await profile(v, previous, 401)
    current = await login(v, email)
    assert len((await profile(v, current))["sessions"]) == 1
