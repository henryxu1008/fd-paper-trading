"""Exercise developer grants and real wallet locking on the disposable venue."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.api.routes.ws import stream_identity
from fd_paper_trading.auth.security import hash_api_token
from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange import access, developer
from fd_paper_trading.paper_exchange.developer import DeveloperKey
from test_exchange_security import PASSWORD, api_token, login, profile, role
from test_paper_exchange import BASE, NOW, order, submit, user, venue, wallet

API = BASE + "/developer"


def payload(scope="read", **fields):
    return dict(name="Paper SDK", password=PASSWORD, days=7, scope=scope, request_id=str(uuid4())) | fields


def auth(grant):
    return {"Authorization": "Bearer " + grant["secret"]}


async def api(v, headers, path, body=None, *, status=200):
    if body is None:
        result = await v.client.get(API + path, headers=headers)
    else:
        result = await v.client.post(API + path, headers=headers, json=body)
    assert result.status_code == status, (path, result.status_code)
    if status == 200:
        assert "no-store" in result.headers["cache-control"]
    return result.json()


async def test_password_one_time_disclosure_and_creation_retry(venue, caplog):
    v = venue
    data = payload()
    for body in (payload(scope="live"), payload(days=1000), payload(name="   "), payload(user_id=str(uuid4()))):
        await api(v, v.auth, "/keys", body, status=422)
    await api(v, v.auth, "/keys", payload(password="incorrect"), status=403)
    one, two = await asyncio.gather(*(api(v, v.auth, "/keys", data) for _ in range(2)))
    shown, retry = sorted([one, two], key=lambda k: k["replayed"])
    key, secret = shown["key"], shown["secret"]
    assert secret.startswith("fdp_") and secret.startswith(key["prefix"]) and len(key["prefix"]) == 12
    assert retry == dict(key=key, secret=None, replayed=True)
    assert key["expires_at"] - key["created_at"] == 7 * 86400
    await api(v, v.auth, "/keys", data | {"scope": "trade"}, status=409)
    listed = await api(v, v.auth, "/keys")
    assert listed["keys"] == [key]
    async with v.app.state.db.session_factory() as db:
        saved = await db.get(DeveloperKey, UUID(key["id"]))
        assert saved.digest == hash_api_token(secret) and secret not in str(vars(saved))
    await api(v, auth(shown), "/portfolio")
    events = (await profile(v, v.auth))["events"]
    assert sum(row["action"] == "developer_create" for row in events) == 1
    traces = list(v.app.state.telemetry.recent.rows)
    for value in (secret, hash_api_token(secret), PASSWORD):
        assert value not in str((listed, events, traces, caplog.text))


async def test_legacy_credentials_and_developer_keys_are_not_interchangeable(venue):
    v = venue
    legacy = await api_token(v, v.auth)
    grant = await api(v, v.auth, "/keys", payload("trade"))
    key = auth(grant)
    for headers in ({}, legacy, v.auth, {"Authorization": "Bearer fdp_invalid"}):
        await api(v, headers, "/portfolio", status=401)
        await api(v, headers, "/orders", order(), status=401)
    await api(v, legacy, "/keys", status=403)
    await api(v, legacy, "/keys", payload(), status=403)
    await api(v, key, "/keys", status=401)
    await api(v, key, "/keys", payload(), status=401)
    await api(v, [*key.items(), *v.auth.items()], "/orders", status=401)
    assert not await stream_identity(SimpleNamespace(app=v.app), grant["secret"])
    for path in ("/portfolio", "/history", "/orders", "/security", "/admin/users", "/assistant"):
        assert (await v.client.get(BASE + path, headers=key)).status_code == 401
    assert (await v.client.post(BASE + "/orders", headers=key, json=order())).status_code == 401
    assert (await v.client.post(BASE + "/assets", headers=key, json={})).status_code == 401


async def test_read_grant_has_no_commands_or_identity_and_history_scope_is_fixed(venue):
    v = venue
    other = await user(v.client)
    other_order = await submit(v, order(), auth=other)
    mine = await submit(v, order(limit_price="20000"))
    key = auth(await api(v, v.auth, "/keys", payload()))
    before = await wallet(v)
    quote = await api(v, key, "/markets?symbol=BTCUSDT&limit=3")
    assert quote["time"] == NOW and len(quote["detail"]["candles"]) == 3
    positions = await api(v, key, "/portfolio")
    assert positions["available"] == before["available"] and positions["active"] == before["active"]
    assert not {"user", "copies", "inbox", "history"} & positions.keys()
    detail = await api(v, key, "/orders/" + mine["id"])
    assert detail["status"] == "PENDING"
    page = await api(v, key, "/orders?symbol=BTCUSDT&status=PENDING")
    assert page == {"items": [detail], "before": None}
    await api(v, key, "/orders?user_id=another", status=422)
    await api(v, key, "/orders/" + other_order["id"], status=404)
    await api(v, key, "/orders", order(), status=403)
    await api(v, key, f"/orders/{mine['id']}/cancel", {"request_id": str(uuid4())}, status=403)
    await api(v, key, f"/orders/{mine['id']}/close", {"request_id": str(uuid4()), "quoted_at": NOW}, status=403)
    assert before == await wallet(v)


async def test_developer_authorization_waits_for_admission_and_uses_its_own_principal(venue):
    v, state = venue, venue.app.state
    key = auth(await api(v, v.auth, "/keys", payload("trade")))
    intent = order()
    slots = state.workspace_limits.placements
    slots.total_tokens = 1
    async with asyncio.timeout(5):
        async with slots:
            blocked = asyncio.create_task(api(v, key, "/orders", intent))
            while slots.statistics().tasks_waiting == 0:
                await asyncio.sleep(.01)
        original = await blocked
    assert not original["replayed"] and slots.borrowed_tokens == 0
    assert await submit(v, intent) == dict(original, replayed=True)
    assert await api(v, key, "/orders", intent) == dict(original, replayed=True)
    assert state.order_reads.recovered == 1  # only the interactive retry used the batch
    async with asyncio.timeout(5):
        async with slots:
            waiting = asyncio.create_task(api(v, key, "/orders", order(), status=503))
            while slots.statistics().tasks_waiting == 0:
                await asyncio.sleep(.01)
            state.exchange_runtime.retired = True
        assert (await waiting)["error"]["code"] == "unavailable"
    state.exchange_runtime.retired = False
    assert (await wallet(v))["sequence"] == 2


async def test_trade_grant_reuses_owner_ledger_validation_and_execution(venue):
    v = venue
    grant = await api(v, v.auth, "/keys", payload("trade"))
    headers = auth(grant)
    intent = order(limit_price="20000")
    await api(v, headers, "/orders", order(execution_mode="live"), status=422)
    await api(v, headers, "/orders", order(quoted_at=NOW - 20), status=409)
    placed = await asyncio.gather(*(api(v, headers, "/orders", intent) for _ in range(3)))
    assert sum(not row["replayed"] for row in placed) == 1
    assert (await submit(v, intent))["replayed"]
    assert len((await wallet(v))["active"]) == 1
    conflict = await api(v, headers, "/orders", intent | {"quantity": "0.02"}, status=409)
    assert conflict["error"]["code"] == "idempotency_conflict"
    path = "/orders/" + placed[0]["id"]
    body = {"request_id": str(uuid4())}
    other_key = auth(await api(v, await user(v.client), "/keys", payload("trade")))
    await api(v, other_key, path + "/cancel", body, status=404)
    assert (await api(v, headers, path))["status"] == "PENDING"
    assert not (await api(v, headers, path + "/cancel", body))["replayed"]
    assert (await api(v, headers, path + "/cancel", body))["replayed"]
    assert (await api(v, headers, path))["status"] == "CANCELLED"
    position = await api(v, headers, "/orders", order(product="futures", side="LONG", leverage=2))
    target = "/orders/" + position["id"]
    close = {"request_id": str(uuid4()), "quoted_at": NOW}
    await api(v, headers, target + "/close", close)
    assert (await api(v, headers, target + "/close", close))["replayed"]
    assert (await api(v, headers, target))["status"] == "CLOSED"


@pytest.mark.parametrize("options", [{}, {"time_in_force": "GTC"}, {"product": "futures", "side": "LONG", "leverage": 2}])
async def test_partial_limit_receipt_identifies_the_order_and_keeps_child_fills(venue, options):
    v = venue
    key = auth(await api(v, v.auth, "/keys", payload("trade")))
    page = await api(v, key, "/markets?symbol=BTCUSDT")
    best = page["detail"]["book"]["asks"][0]
    filled = Decimal(str(best["quantity"]))
    intent = order(quantity=str(filled + Decimal("0.01")), limit_price=best["price"], **options)
    receipt = await api(v, key, "/orders", intent)
    assert receipt["execution"]["resting"] and not receipt["replayed"]
    assert receipt["id"] == receipt["execution"]["parent_id"]
    assert await api(v, key, "/orders", intent) == {**receipt, "replayed": True}
    path = "/orders/" + receipt["id"]
    details = await api(v, key, path)
    assert details["status"] == "PARTIAL" and details["id"] == receipt["id"]
    assert Decimal(details["remaining"]) == Decimal("0.01") and Decimal(details["filled"]) == filled
    assert (await api(v, key, "/orders"))["items"] == [details]
    child = next(entry["id"] for entry in details["entries"] if entry.get("parent_id"))
    assert child != receipt["id"]
    # Preserve the legacy browser receipt and do not mutate the captured ledger detail.
    browser = await submit(v, intent)
    assert browser["execution"] == receipt["execution"] and browser["replayed"]
    if options.get("time_in_force"):
        assert browser["id"] == receipt["id"] and "fill_id" not in receipt
    else:
        assert browser["id"] == receipt["fill_id"] == child
    assert await api(v, key, "/orders/" + child) == details
    other = auth(await api(v, await user(v.client), "/keys", payload()))
    await api(v, other, "/orders/" + child, status=404)
    cancel = await api(v, key, path + "/cancel", {"request_id": str(uuid4())})
    assert cancel["event"] == "CANCEL" and cancel["id"] == receipt["id"]
    assert (await api(v, key, "/orders/" + child))["status"] == "CANCELLED"
    assert Decimal((await wallet(v))["reserved"]) == 0
    if options.get("product") == "futures":
        await api(v, key, f"/orders/{child}/close", {"request_id": str(uuid4()), "quoted_at": NOW})
        assert not (await wallet(v))["active"]


async def test_key_limit_revocation_and_expiry_use_the_security_clock(venue):
    v = venue
    keys = [await api(v, v.auth, "/keys", payload()) for _ in range(5)]
    blocked = await api(v, v.auth, "/keys", payload(), status=409)
    assert blocked["error"]["code"] == "developer_limit"
    path = "/keys/" + keys[0]["key"]["id"] + "/revoke"
    other = await user(v.client)
    assert (await api(v, other, "/keys"))["keys"] == []
    await api(v, other, path, {"password": PASSWORD}, status=404)
    await api(v, v.auth, path, {"password": "wrong"}, status=403)
    assert (await api(v, auth(keys[0]), "/portfolio"))["equity"]
    revoked = await api(v, v.auth, path, {"password": PASSWORD})
    assert revoked["revoked_at"] and await api(v, v.auth, path, {"password": PASSWORD}) == revoked
    await api(v, auth(keys[0]), "/portfolio", status=401)
    await api(v, v.auth, "/keys", payload())
    async with v.app.state.db.session_factory.begin() as db:
        expired = await db.get(DeveloperKey, UUID(keys[1]["key"]["id"]))
        expired.created_at = access.now() - 100
        expired.expires_at = access.now()
    await api(v, auth(keys[1]), "/orders", status=401)
    assert (await profile(v, v.auth))["events"][1]["action"] == "developer_revoke"


async def test_account_revocation_covers_developer_grants_across_role_changes(venue):
    v = venue
    target = (await wallet(v))["user"]
    key = await api(v, v.auth, "/keys", payload("trade"))
    await role(v, target["email"])
    await api(v, auth(key), "/orders", order(), status=401)
    restored = await login(v, target["email"])
    assert (await api(v, restored, "/keys"))["keys"][0]["revoked_at"] is not None


async def test_token_buckets_apply_per_grant_owner_and_shared_order_lane(venue):
    v = venue
    first, second = [auth(await api(v, v.auth, "/keys", payload("trade"))) for _ in range(2)]
    v.app.state.developer_limiter = RateLimiter(rate=0.001, burst=1)
    await api(v, first, "/markets")
    await api(v, first, "/portfolio", status=429)
    await api(v, second, "/portfolio")
    v.app.state.developer_limiter = RateLimiter(rate=5, burst=15)
    v.app.state.developer_owner_limiter = RateLimiter(rate=0.001, burst=1)
    await api(v, first, "/portfolio")
    await api(v, second, "/portfolio", status=429)
    v.app.state.developer_owner_limiter = RateLimiter(rate=10, burst=30)
    v.app.state.exchange_limiter = RateLimiter(rate=0.001, burst=1)
    await api(v, first, "/orders", order())
    await submit(v, order(), status=429)
    await api(v, second, "/orders", order(), status=429)


async def test_trade_rechecks_authorization_if_revocation_had_the_owner_lock(venue, monkeypatch):
    v = venue
    key = await api(v, v.auth, "/keys", payload("trade"))
    pending = asyncio.Event()
    monkeypatch.setattr(v.app.state.developer_limiter, "allow", lambda _: pending.set() or True)
    before = await wallet(v)
    owner = UUID(before["user"]["id"])
    async with v.app.state.db.session_factory.begin() as db:
        await access.locked_user(db, owner)
        await developer.revoke_all(db, owner)
        task = asyncio.create_task(api(v, auth(key), "/orders", order(), status=401))
        await asyncio.wait_for(pending.wait(), timeout=5)
    await asyncio.wait_for(task, timeout=5)
    assert before == await wallet(v)
