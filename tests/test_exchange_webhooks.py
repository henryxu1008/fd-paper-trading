"""Exercise PostgreSQL cursor ownership and Standard Webhooks over a mocked loopback transport."""

import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from fd_paper_trading.paper_exchange import webhooks as hooks
from test_exchange_security import PASSWORD, SEC, api_token, profile
from test_paper_exchange import BASE, order, submit, user, venue, wallet

PATH = BASE + "/developer/webhooks"
URL = "http://127.0.0.1:39481/webhook"


@pytest.fixture
async def site(venue):
    venue.app.state.exchange_factor_key = Fernet.generate_key()
    owner = (await wallet(venue))["user"]
    try:
        yield venue
    finally:
        async with venue.app.state.db.session_factory.begin() as db:
            await hooks.revoke_all(db, UUID(owner["id"]))


async def create(v, *, status=201, password=PASSWORD, url=URL, request_id=None):
    result = await v.client.post(PATH, headers=v.auth, json={
        "password": password, "url": url, "request_id": request_id or str(uuid4()),
    })
    assert result.status_code == status
    if status == 201:
        assert "no-store" in result.headers["cache-control"]
        return result.json()
    assert "whsec_" not in result.text


async def show(v, auth=None):
    result = await v.client.get(PATH, headers=auth or v.auth)
    assert result.status_code == 200 and "whsec_" not in result.text
    assert "no-store" in result.headers["cache-control"]
    return result.json()


async def revoke(v, ident, *, auth=None, status=200):
    result = await v.client.post(f"{PATH}/{ident}/revoke", headers=auth or v.auth, json={"password": PASSWORD})
    assert result.status_code == status


def intercept(monkeypatch, receiver):
    client = httpx.AsyncClient

    def create_client(**options):
        assert not options["trust_env"] and not options["follow_redirects"]
        return client(transport=httpx.MockTransport(receiver), **options)

    monkeypatch.setattr(hooks.httpx, "AsyncClient", create_client)


def handshake(req, verifier):
    assert req.method == "OPTIONS" and str(req.url) == URL and not req.content
    assert "webhook-id" not in req.headers
    response = verifier.endpoint_verification_response(req.headers["webhook-challenge"])
    return httpx.Response(204, headers={"webhook-challenge-response": response})


async def test_subscription_rejects_other_destinations_and_credentials(site):
    v = site
    assert await show(v) == {"endpoint": URL, "enabled": True, "webhook": None}
    assert (await v.client.get(PATH)).status_code == 401
    token = await api_token(v, v.auth)
    assert (await v.client.get(PATH, headers=token)).status_code == 403
    await create(v, status=403, password="incorrect")
    for url in ("http://localhost:39481/webhook", URL + "?x=1", URL.replace("39481", "38981"),
                URL.replace("39481", "39482"), URL.replace("127.0.0.1", "example.invalid")):
        await create(v, status=422, url=url)
    v.app.state.exchange_factor_key = None
    assert not (await show(v))["enabled"]
    await create(v, status=503)


async def test_one_time_secret_receipt_revoke_and_isolation(site):
    v = site
    request_id = str(uuid4())
    data = await create(v, request_id=request_id)
    secret, hook = data["secret"], data["webhook"]
    assert secret.startswith("whsec_") and hook["url"] == URL and not hook["attempts"]
    assert (await show(v))["webhook"] == hook
    assert "whsec_" not in str(await profile(v, v.auth))
    async with v.app.state.db.session_factory() as db:
        row = await db.get(hooks.Subscription, UUID(hook["id"]))
        assert secret.encode() not in row.sealed
    await create(v, request_id=request_id, status=409)
    await create(v, status=409)
    stranger = await user(v.client)
    assert not (await show(v, stranger))["webhook"]
    await revoke(v, hook["id"], auth=stranger, status=404)
    await revoke(v, hook["id"])
    await revoke(v, hook["id"])
    assert not (await show(v))["webhook"]
    await create(v, request_id=request_id, status=409)
    assert (await create(v))["secret"] != secret
    await revoke(v, hook["id"])
    assert (await show(v))["webhook"]["id"] != hook["id"]


async def test_new_events_only_signature_retry_backoff_and_order(site, monkeypatch):
    v, state = site, site.app.state
    await submit(v, order())
    cursor = (await wallet(v))["sequence"]
    data = await create(v)
    verifier = Webhook(data["secret"])
    stamp = hooks.access.now()
    monkeypatch.setattr(hooks.access, "now", lambda: stamp)
    seen = []

    async def receiver(req):
        if req.method == "OPTIONS":
            return handshake(req, verifier)
        assert req.method == "POST" and str(req.url) == URL
        assert not req.headers.get("authorization")
        signed = verifier.verify(req.content, dict(req.headers))
        assert signed["id"] == req.headers["webhook-id"]
        assert signed["type"] == "ledger.entry" and signed["source"] == "local_synthetic"
        assert set(signed["data"]) == {"sequence", "kind", "occurred_at", "trade_id", "symbol", "product", "side"}
        with pytest.raises(WebhookVerificationError):
            verifier.verify(req.content + b"x", dict(req.headers))
        seen.append(req.content)
        return httpx.Response(503 if len(seen) == 1 else 204)

    intercept(monkeypatch, receiver)
    await submit(v, order(), auth=await user(v.client))
    assert await hooks.sweep(state) == (0, 0)
    await submit(v, order())
    await submit(v, order())
    assert await state.exchange_runtime._invoke("webhooks", 0) == (1, 1)
    info = (await show(v))["webhook"]
    assert info["attempts"] == 1 and info["last_status"] == 503
    assert info["next_attempt"] == stamp + 2 and info["last_event_at"] == stamp
    assert info["last_event_id"] == data["webhook"]["id"] + "." + str(cursor + 1)
    assert await hooks.sweep(state) == (0, 0)
    stamp += 2
    assert await hooks.sweep(state) == (1, 0)
    assert seen[0] == seen[1]
    assert await hooks.sweep(state) == (1, 0)
    assert seen[2] != seen[0]
    info = (await show(v))["webhook"]
    assert info["delivered"] == 2 and info["attempts"] == info["failed"] == 0
    assert info["last_status"] == 204 and info["next_attempt"] is None


async def test_no_event_on_failed_proof_or_redirect_and_exhaustion(site, monkeypatch):
    v, state = site, site.app.state
    await create(v)
    await submit(v, order())
    stamp = hooks.access.now()
    monkeypatch.setattr(hooks.access, "now", lambda: stamp)
    requests = []

    async def receiver(req):
        requests.append((req.method, str(req.url), req.content))
        if len(requests) == 1:
            return httpx.Response(307, headers={"Location": "http://127.0.0.1:38981/"})
        if len(requests) == 2:
            raise httpx.TimeoutException("simulated")
        return httpx.Response(204, headers={"webhook-challenge-response": "wrong"})

    intercept(monkeypatch, receiver)
    for delay in hooks.BACKOFF:
        assert await hooks.sweep(state) == (1, 1)
        assert await hooks.sweep(state) == (0, 0)
        stamp += delay
    assert await hooks.sweep(state) == (1, 1)
    info = (await show(v))["webhook"]
    assert info["failed"] == 1 and info["delivered"] == 0 and info["next_attempt"] is None
    assert requests == [("OPTIONS", URL, b"")] * 5


async def test_restart_recovers_lease_and_late_completion_cannot_advance_it(site, monkeypatch):
    v, state = site, site.app.state
    data = await create(v)
    await submit(v, order())
    stamp = hooks.access.now()
    monkeypatch.setattr(hooks.access, "now", lambda: stamp)
    claim, = await hooks._claim(state)
    assert await hooks._claim(state) == []
    stamp += hooks.LEASE_SECONDS
    active, = await hooks._claim(state)
    assert active != claim
    await hooks._finish(state, *claim, "late", 200)
    assert (await show(v))["webhook"]["delivered"] == 0
    verifier = Webhook(data["secret"])

    async def receiver(req):
        if req.method == "OPTIONS":
            return handshake(req, verifier)
        verifier.verify(req.content, dict(req.headers))
        return httpx.Response(200)

    intercept(monkeypatch, receiver)
    assert await hooks._deliver(state, *active)
    assert (await show(v))["webhook"]["delivered"] == 1


async def test_revoke_during_proof_prevents_dispatch_and_releases_locks(site, monkeypatch):
    v, state = site, site.app.state
    data = await create(v)
    await submit(v, order())
    challenge, finish = asyncio.Event(), asyncio.Event()
    requests = []

    async def receiver(req):
        requests.append(req.method)
        challenge.set()
        await finish.wait()
        return handshake(req, Webhook(data["secret"]))

    intercept(monkeypatch, receiver)
    running = asyncio.create_task(hooks.sweep(state))
    try:
        await asyncio.wait_for(challenge.wait(), 5)
        assert await hooks.sweep(state) == (0, 0)
        await revoke(v, data["webhook"]["id"])
    finally:
        finish.set()
        await running
    assert requests == ["OPTIONS"]
    assert not (await show(v))["webhook"]


async def test_recovery_requires_correct_key_and_password_change_revokes(site):
    from fd_paper_trading.paper_exchange.database_backup import BackupError, audit_webhook_secrets

    v, state = site, site.app.state
    data = await create(v)
    hook_id = UUID(data["webhook"]["id"])
    async with state.db.session_factory() as db:
        await audit_webhook_secrets(db, state.exchange_factor_key)
        for wrong in (None, Fernet.generate_key()):
            with pytest.raises(BackupError, match="webhook"):
                await audit_webhook_secrets(db, wrong)
    response = await v.client.post(SEC + "/password", headers=v.auth, json={
        "current_password": PASSWORD, "new_password": "new-password-123",
    })
    assert response.status_code == 204
    async with state.db.session_factory() as db:
        assert (await db.get(hooks.Subscription, hook_id)).sealed is None
        await audit_webhook_secrets(db, None)
