"""Trial data subject lifecycle, using a disposable database and an in-memory mail sink."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import access, privacy_support, trial_privacy
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from fd_paper_trading.paper_exchange.social_models import Item, Profile
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from fd_paper_trading.persistence.models import User
from test_exchange_support_trial import DESK, act, question
from test_exchange_trial import (
    ADMIN, CUSTOMER, INVITES, PASSWORD, PROGRESS, REQUEST, SECURITY, VERIFY,
    configured, customer, invite, login, register, site, staff,
)

BASE = "/exchange/privacy"
CLOSE = BASE + "/close"
EXPORT = BASE + "/export"
CONFIRM = dict(VERIFY, confirm_email=CUSTOMER)


async def test_only_trial_owner_with_step_up_can_export(customer):
    v, uid = customer, UUID(customer.uid)
    assert v.app.state.db.engine.sync_engine.hide_parameters
    with v.app.state.workspace_limits.exports.claim(uid):
        limited = await v.client.post(EXPORT, headers=v.member, json=VERIFY)
        assert limited.status_code == 429
    assert (await v.client.get(BASE)).status_code == 401
    response = await v.client.get(BASE, headers=v.member)
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == dict(user_id=v.uid, retention_days=30, blockers=[], factor_required=False)
    assert (await v.client.get(BASE, headers=v.admin)).json()["blockers"] == ["staff_role"]
    denied = await v.client.post(CLOSE, headers=v.admin, json=dict(VERIFY, confirm_email=ADMIN))
    assert denied.status_code == 409
    assert (await v.client.post(EXPORT, headers=v.member, json=dict(current_password="wrong"))).status_code == 403
    assert (await v.client.post(EXPORT, headers=v.member, json=dict(VERIFY, user_id=v.uid))).status_code == 422
    mismatch = await v.client.post(CLOSE, headers=v.member, json=dict(VERIFY, confirm_email=ADMIN))
    assert mismatch.json()["error"]["code"] == "privacy_email_mismatch"
    exported = await v.client.post(EXPORT, headers=v.member, json=VERIFY)
    assert exported.headers["x-export-owner"] == v.uid
    assert exported.headers["cache-control"] == "no-store"
    assert exported.headers["content-disposition"].startswith("attachment")
    assert exported.json()["email"] == CUSTOMER and exported.json()["ledger"] == []
    for excluded in (ADMIN, PASSWORD, "digest", "password_hash", "sealed_seed", v.mail[-1][1]):
        assert excluded not in exported.text
    async with v.factory() as db:
        assert not await db.get(Wallet, uid)
        assert await db.scalar(select(access.SecurityEvent.id).where(
            access.SecurityEvent.action == "privacy_export", access.SecurityEvent.user_id == uid))


async def test_factor_consumed_once_and_blocked_closure_rolls_back(customer):
    from cryptography.fernet import Fernet
    from passlib.totp import TOTP

    v = customer
    v.app.state.exchange_factor_key = Fernet.generate_key().decode()
    base = SECURITY + "/authenticator/"
    start = await v.client.post(base + "start", headers=v.member, json=VERIFY)
    code = TOTP.from_uri(start.json()["uri"]).generate(access.now()).token
    enabled = await v.client.post(base + "enable", headers=v.member, json={"code": code})
    first, second = enabled.json()["codes"][:2]
    assert (await v.client.get(BASE, headers=v.member)).json()["factor_required"]
    for path, data in ((CLOSE, CONFIRM), (EXPORT, VERIFY)):
        denied = await v.client.post(path, headers=v.member, json=data)
        assert denied.json()["error"]["code"] == "factor_required"
    result = await v.client.post(EXPORT, headers=v.member, json=dict(VERIFY, factor=first))
    assert result.status_code == 200 and second not in result.text
    denied = await v.client.post(CLOSE, headers=v.member, json=dict(CONFIRM, factor=first))
    assert denied.json()["error"]["code"] == "invalid_factor"
    bad = await v.client.post(CLOSE, headers=v.member, json=dict(CONFIRM, factor=second, confirm_email=ADMIN))
    assert bad.status_code == 409
    assert (await v.client.post(CLOSE, headers=v.member, json=dict(CONFIRM, factor=second))).status_code == 204


async def test_closure_guards_transactions_releases_seat_and_never_inherits_data(customer):
    v, uid = customer, UUID(customer.uid)
    client = v.client
    other = await login(v, CUSTOMER)
    quote = (await client.get("/exchange/markets?symbol=BTCUSDT")).json()["time"]
    order = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02", limit_price="100",
                 post_only=True, request_id=str(uuid4()), quoted_at=quote)
    order_id = (await client.post("/exchange/orders", headers=v.member, json=order)).json()["id"]
    assert (await client.get(BASE, headers=v.member)).json()["blockers"] == ["active_orders"]
    blocked = await client.post(CLOSE, headers=v.member, json=CONFIRM)
    assert blocked.json()["error"]["code"] == "privacy_blocked"
    assert (await client.post(f"/exchange/orders/{order_id}/cancel", headers=v.member,
                              json=dict(request_id=str(uuid4())))).status_code == 200
    async with v.factory.begin() as db:
        db.add(Profile(user_id=uid))
        await db.flush()
        db.add(Item(user_id=uid, text="My post", created_at=access.now()))
    assert (await client.post(REQUEST, json={"email": CUSTOMER})).status_code == 202
    payload = (await client.post(EXPORT, headers=v.member, json=VERIFY)).json()
    assert payload["orders"][0]["id"] == order_id and payload["posts"][0]["text"] == "My post"
    assert isinstance(payload["ledger"][0]["amount"], str)
    results = await asyncio.gather(*(client.post(CLOSE, headers=auth, json=CONFIRM) for auth in (v.member, other)))
    assert sorted(r.status_code for r in results) == [204, 401]
    assert (await client.get(BASE, headers=v.member)).status_code == 401
    assert (await client.get(PROGRESS, headers=other)).status_code == 401
    restore = dict(action="enable", reason="Restore access", password=PASSWORD, request_id=str(uuid4()))
    assert (await client.post("/exchange/admin/users/" + v.uid, headers=v.admin, json=restore)).status_code == 404
    async with v.factory() as db:
        assert not await db.scalar(select(User.id).where(User.email == CUSTOMER))
        assert not await db.scalar(select(TrialChallenge.id).where(TrialChallenge.email == CUSTOMER))
        assert not await db.scalar(select(access.AdminAudit.id).where(access.AdminAudit.target == CUSTOMER))
        assert not await db.scalar(select(Item.id).where(Item.text == "My post"))
        assert await db.scalar(select(Entry.sequence).where(Entry.user_id == uid, Entry.trade_id == UUID(order_id)))
    directory = await client.get(INVITES, headers=v.admin)
    assert directory.json()["registered"] == 1 and directory.json()["batches"][0]["first_order"] == 1
    assert CUSTOMER not in directory.text and "removed.invalid" not in directory.text
    assert (await invite(v, CUSTOMER)).status_code == 201
    fresh = await register(v, CUSTOMER, v.mail[-1][1])
    assert fresh.status_code == 201 and fresh.json()["id"] != v.uid
    assert not (await client.get(PROGRESS, headers=await login(v, CUSTOMER))).json()["funded_at"]


async def test_support_retirement_and_credentials_are_atomic(customer, monkeypatch):
    v = customer
    ticket = await question(v)
    await act(v, ticket, v.admin, "reply", text="A public answer")
    await v.client.post(DESK, headers=v.admin, json=dict(
        category="other", title="Not yours", text="Other text", request_id=str(uuid4())))
    result = await v.client.post(EXPORT, headers=v.member, json=VERIFY)
    assert [m["comment"] for m in result.json()["ticket_messages"]] == ["Customer notes", "A public answer"]
    assert "Not yours" not in result.text
    original = privacy_support.erase

    async def fail(*args, **kw):
        await original(*args, **kw)
        raise RuntimeError("Test rollback")

    with monkeypatch.context() as patch:
        patch.setattr(privacy_support, "erase", fail)
        with pytest.raises(RuntimeError, match="Test rollback"):
            await v.client.post(CLOSE, headers=v.member, json=CONFIRM)
    path = f"{DESK}/{ticket['id']}"
    assert "Customer notes" in (await v.client.get(path, headers=v.member)).text
    assert (await v.client.post(CLOSE, headers=v.member, json=CONFIRM)).status_code == 204
    assert (await v.client.get(path + "?staff=true", headers=v.admin)).status_code == 404
    async with v.factory() as db:
        assert not await db.scalar(text("SELECT count(*) FROM fd_support.helpdesk_followup "
                                        "WHERE comment IN ('Customer notes','A public answer')"))
        assert await db.scalar(text("SELECT count(*) FROM fd_support.helpdesk_followup WHERE comment='Other text'"))


async def test_retention_uses_wall_clock_and_keeps_registered_members(customer, monkeypatch):
    v = customer
    ticket = await question(v)
    await act(v, ticket, v.member, "close", staff=False)
    await question(v, "other")
    assert (await v.client.post(REQUEST, json={"email": CUSTOMER})).status_code == 202
    runtime = v.app.state.exchange_runtime
    assert "privacy_retention" in runtime.cycles
    assert await runtime._invoke("privacy_retention", 10**10) == (0, 0)
    cutoff = access.now() + 31 * 86400
    monkeypatch.setattr(access, "now", lambda: cutoff)
    assert await runtime._invoke("privacy_retention", 0) == (2, 0)
    assert await runtime._invoke("privacy_retention", 0) == (0, 0)
    async with v.factory() as db:
        assert not await db.scalar(select(TrialChallenge.id).where(TrialChallenge.purpose == "reset"))
        assert await db.scalar(select(TrialChallenge.id).where(TrialChallenge.email == CUSTOMER))
        assert await db.scalar(text("SELECT count(*) FROM fd_support.helpdesk_ticket WHERE title='Private receipt'")) == 1


async def test_invitation_cutoff_idempotent_and_skips_concurrent_redemption(staff, monkeypatch):
    v = staff
    when = access.now()
    monkeypatch.setattr(access, "now", lambda: when)
    issued = await invite(v, CUSTOMER)
    path = INVITES + "/" + issued.json()["id"] + "/revoke"
    assert (await v.client.post(path, headers=v.admin, json=VERIFY)).status_code == 204
    when += 30 * 86400 - 1
    async with v.factory.begin() as db:
        assert await trial_privacy.purge(db) == 0
    when += 1
    async with v.factory.begin() as locked:
        assert await locked.scalar(select(TrialChallenge.id).where(TrialChallenge.email == CUSTOMER).with_for_update())
        async with v.factory.begin() as db:
            assert await trial_privacy.purge(db) == 0
    async with v.factory.begin() as db:
        assert await trial_privacy.purge(db) == 1
    async with v.factory.begin() as db:
        assert await trial_privacy.purge(db) == 0
        assert not await db.scalar(select(access.AdminAudit.id).where(access.AdminAudit.target == CUSTOMER))
        assert not await db.scalar(select(TrialChallenge.id).where(TrialChallenge.email == CUSTOMER))


async def test_paused_sleeve_blocks_closure(customer):
    from fd_paper_trading.paper_exchange.models import CopyPlan

    v = customer
    assert (await v.client.get("/exchange/portfolio", headers=v.member)).status_code == 200
    async with v.factory.begin() as db:
        db.add(CopyPlan(user_id=UUID(v.uid), id=uuid4(), leader="trial", symbol="BTCUSDT", status="PAUSED",
                        budget=100, cash=100, quantity=0, avg_price=0, cost_basis=0, realized_pnl=0,
                        fees=0, fills=0, started_at=access.now(), last_bar=access.now()))
    assert (await v.client.get(BASE, headers=v.member)).json()["blockers"] == ["active_plans"]
    assert (await v.client.post(CLOSE, headers=v.member, json=CONFIRM)).status_code == 409


def test_trial_runtime_never_formats_request_paths_or_exception_text():
    import logging
    import sys

    from fd_paper_trading.paper_exchange.trial_logging import TrialLog

    scrub = TrialLog()
    for name in ("uvicorn.error", "uvicorn.access", "sqlalchemy.engine"):
        try:
            raise ValueError(CUSTOMER)
        except ValueError:
            record = logging.LogRecord(name, logging.ERROR, __file__, 1, "GET /?q=%s", (CUSTOMER,), sys.exc_info())
        record.exc_text = CUSTOMER
        if name == "uvicorn.access":
            assert not scrub.filter(record)
        else:
            assert scrub.filter(record)
            assert logging.Formatter().format(record) == "Trial runtime ValueError"
