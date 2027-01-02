"""Public paper registration shares trial admission and ledger limits on disposable PostgreSQL."""
import asyncio
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange.trial_mail import TrialSettings
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from fd_paper_trading.rate_limit import RateLimiter
from test_exchange_manual_invitations import OTHER, directory, failed, generate, issue, seats
from test_exchange_trial import (
    CUSTOMER, INVITES, PASSWORD, PROGRESS, REGISTER, REQUEST, SECURITY, VERIFY,
    configured, invite, login, register, site, staff,
)


@pytest.fixture(autouse=True)
def public_trial(configured, monkeypatch):
    monkeypatch.setenv("FD_TRIAL_PUBLIC_SIGNUP", "1")


def test_public_signup_switch_is_explicit(monkeypatch):
    assert TrialSettings.read().public_signup is True
    monkeypatch.setenv("FD_TRIAL_PUBLIC_SIGNUP", "0")
    assert TrialSettings.read().public_signup is False
    for invalid in ("", "true", " 1", "on"):
        monkeypatch.setenv("FD_TRIAL_PUBLIC_SIGNUP", invalid)
        with pytest.raises(ValueError, match="FD_TRIAL_PUBLIC_SIGNUP"):
            TrialSettings.read()


async def signup(v, email=CUSTOMER, **fields):
    return await v.client.post(REGISTER, json={"email": email, "password": PASSWORD, **fields})


async def test_public_admission_budget_applies_across_addresses(site):
    site.app.state.access_limiter = RateLimiter(rate=0, burst=1)
    assert (await signup(site)).status_code == 201
    failed(await signup(site, OTHER), 429, "rate_limited")


async def test_first_public_member_gets_one_standard_grant_without_mail_or_privileges(site, monkeypatch):
    client = site.client
    mode = await client.get("/auth/trial")
    assert mode.json() == {"enabled": True, "public_signup": True}
    assert mode.headers["cache-control"] == "no-store"
    monkeypatch.setattr("fd_paper_trading.api.routes.auth._admin_emails", lambda: {CUSTOMER})
    created = await signup(site, CUSTOMER.upper())
    assert created.status_code == 201 and created.json()["email"] == CUSTOMER
    assert created.json()["is_admin"] is False
    auth = await login(site, CUSTOMER)
    assert (await client.get(INVITES, headers=auth)).status_code == 403
    assert (await client.get("/exchange/venues", headers=auth)).status_code == 404
    progress = (await client.get(PROGRESS, headers=auth)).json()
    assert progress["login_at"] and progress["funded_at"] is None
    assert progress["grant"] == "10000" and progress["email_verified"] is False
    pages = await asyncio.gather(*(client.get("/exchange/portfolio", headers=auth) for _ in range(3)))
    for response in pages:
        wallet = response.json()
        assert wallet["sequence"] == 1 and wallet["grant"] == "10000"
        assert Decimal(wallet["equity"]) == Decimal(wallet["available"]) == 10000
        assert Decimal(wallet["pnl"]) == 0
    assert (await client.get(PROGRESS, headers=auth)).json()["funded_at"]
    assert (await client.get("/exchange/accounting", headers=auth)).json()["ok"]
    security = (await client.get(SECURITY, headers=auth)).json()
    assert security["email_verified"] is False
    events = {e["action"] for e in security["events"]}
    assert "trial_public_join" in events and "trial_verified" not in events
    async with site.factory() as db:
        row = (await db.scalars(select(TrialChallenge))).one()
        assert (row.purpose, row.delivery, row.issued_by) == ("signup", "public", None)
        assert row.consumed_at and str(row.user_id) == created.json()["id"]
    assert not site.mail


async def test_public_recovery_uses_saved_code_and_does_not_trust_the_address(staff):
    client = staff.client
    before = await directory(staff)
    assert (await signup(staff)).status_code == 201
    after = await directory(staff)
    assert after == {**before, "registered": before["registered"] + 1}
    auth = await login(staff, CUSTOMER)
    reset = await client.post(REQUEST, json={"email": CUSTOMER})
    unknown = await client.post(REQUEST, json={"email": OTHER})
    assert reset.status_code == unknown.status_code == 202 and reset.text == unknown.text
    assert len(staff.mail) == 1  # Operator bootstrap only.
    async with staff.factory() as db:
        assert not await db.scalar(select(TrialChallenge.id).where(TrialChallenge.purpose == "reset"))
    code = await client.post(SECURITY + "/recovery", headers=auth, json=VERIFY)
    payload = dict(email=CUSTOMER, code=code.json()["code"], new_password="fresh-public-password")
    assert (await client.post(SECURITY + "/recover", json=payload)).status_code == 204
    assert (await client.get(SECURITY, headers=auth)).status_code == 401
    fresh = await login(staff, CUSTOMER, payload["new_password"])
    assert (await client.get(SECURITY, headers=fresh)).json()["email_verified"] is False
    closed = await client.post("/exchange/privacy/close", headers=fresh,
                               json=dict(current_password=payload["new_password"], confirm_email=CUSTOMER))
    assert closed.status_code == 204 and await directory(staff) == before
    assert (await signup(staff)).status_code == 201


async def test_public_signup_never_falls_back_from_rejected_invites_or_weak_passwords(staff):
    failed(await signup(staff, password="eight888"), 400, "trial_password")
    failed(await signup(staff, referral_code="a" * 12), 403, "trial_required")
    failed(await signup(staff, trial_code=""), 403, "trial_required")
    failed(await signup(staff, trial_code="b" * 32), 400, "trial_invalid_code")
    assert (await directory(staff))["registered"] == 1
    assert (await signup(staff)).status_code == 201
    staff.app.state.trial = replace(staff.app.state.trial, public_signup=False)
    failed(await signup(staff, OTHER), 403, "trial_required")
    auth = await login(staff, CUSTOMER)
    assert (await staff.client.get(PROGRESS, headers=auth)).json()["grant"] == "10000"


async def test_public_and_invite_admission_preserve_recipient_capacity_and_custom_grants(staff):
    seats(staff, 5)
    bound, = await issue(staff, emails=[CUSTOMER], initial_usdt=1234)
    unbound, = await issue(staff, initial_usdt=4321)
    assert (await invite(staff, OTHER)).status_code == 201
    mail_code = staff.mail[-1][1]
    before = await directory(staff)
    for email in (CUSTOMER.upper(), OTHER):
        failed(await signup(staff, email), 409, "trial_invite_conflict")
    assert await directory(staff) == before
    results = await asyncio.gather(signup(staff, "one@example.com"), signup(staff, "two@example.com"))
    assert sorted(r.status_code for r in results) == [201, 409]
    failed(next(r for r in results if r.status_code == 409), 409, "trial_capacity")
    assert await directory(staff) == {**before, "registered": 2}
    for email, code, grant in ((CUSTOMER, bound["code"], "1234"), ("third@example.com", unbound["code"], "4321"),
                               (OTHER, mail_code, "10000")):
        assert (await register(staff, email, code)).status_code == 201
        member = await login(staff, email)
        progress = (await staff.client.get(PROGRESS, headers=member)).json()
        assert progress["grant"] == grant and progress["email_verified"] is (email == OTHER)
    final = await directory(staff)
    assert final["registered"] == 5 and final["pending"] == 0
    assert sum(batch["invited"] for batch in final["batches"]) == 3


async def test_public_signup_and_invitation_issuance_serialize_on_last_seat(staff):
    joined, reserved = await asyncio.gather(signup(staff), generate(staff))
    assert sorted([joined.status_code, reserved.status_code]) == [201, 409]
    failed(joined if joined.status_code == 409 else reserved, 409, "trial_capacity")
    listing = await directory(staff)
    assert listing["registered"] + listing["pending"] == listing["limit"] == 2


async def test_concurrent_public_signup_reuses_neither_a_recipient_nor_a_grant(staff):
    seats(staff, 3)
    results = await asyncio.gather(signup(staff), signup(staff, CUSTOMER.upper()))
    assert sorted(r.status_code for r in results) == [201, 409]
    failed(next(r for r in results if r.status_code == 409), 409, "trial_already_registered")
    assert (await signup(staff, OTHER)).status_code == 201
    listing = await directory(staff)
    assert listing["registered"] == 3 and not listing["batches"]


async def test_unlimited_admission_across_public_manual_and_email(staff, monkeypatch):
    monkeypatch.setenv("FD_TRIAL_LIMIT", "unlimited")
    staff.app.state.trial = TrialSettings.read()
    codes = await issue(staff, count=31)
    assert (await signup(staff)).status_code == 201
    assert (await register(staff, OTHER, codes[0]["code"])).status_code == 201
    assert (await invite(staff, "new@example.com")).status_code == 201
    listing = await directory(staff)
    assert listing["limit"] is None
    assert listing["registered"] == 3 and listing["pending"] == 31


async def test_unlimited_pending_invites_remain_manageable_across_pages(staff):
    staff.app.state.trial = replace(staff.app.state.trial, limit=None)
    issued = await issue(staff, batch="pilot")
    issued += await issue(staff, count=50, batch="pilot")
    first = await directory(staff, "pilot")
    assert first["has_more"] and len(first["items"]) == 50
    response = await staff.client.get(INVITES, headers=staff.admin, params={"batch": "pilot", "page": 2})
    assert response.status_code == 200
    last = response.json()
    assert not last["has_more"] and last["pending"] == 51
    # Multiple batches may share the same timestamp. The ID breaks ties.
    assert len(last["items"]) == 1
    assert {row["id"] for row in first["items"] + last["items"]} == {row["id"] for row in issued}
    url = f"{INVITES}/{last['items'][0]['id']}/revoke"
    assert (await staff.client.post(url, headers=staff.admin, json=VERIFY)).status_code == 204
    assert (await directory(staff))["pending"] == 50
