"""Manual trial invitations on disposable PostgreSQL, with no external delivery."""
import asyncio
import re
from dataclasses import replace
from uuid import UUID

from sqlalchemy import select

from fd_paper_trading.paper_exchange import access, account_lifecycle, trial
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from test_exchange_trial import (
    ADMIN, CUSTOMER, INVITES, PASSWORD, PROGRESS, REQUEST, SECURITY, VERIFY,
    configured, customer, invite, login, register, site, staff,
)

MANUAL = INVITES + "/manual"
OTHER = "second@example.com"
DAY = 86400


def seats(v, limit):
    v.app.state.trial = replace(v.app.state.trial, limit=limit)


async def generate(v, **fields):
    return await v.client.post(MANUAL, headers=v.admin, json={"count": 1, **VERIFY, **fields})


async def issue(v, **fields):
    before = len(v.mail)
    response = await generate(v, **fields)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    assert len(v.mail) == before
    rows = response.json()["items"]
    assert len(rows) == len({r["code"] for r in rows}) == fields.get("count", 1)
    assert len({r["id"] for r in rows}) == len(rows)
    for item in rows:
        assert re.fullmatch("[0-9a-f]{32}", item["code"])
        assert item["delivery"] == "manual" and item["status"] == "pending"
        assert item["initial_usdt"] == fields.get("initial_usdt", 10000)
    return rows


async def directory(v, batch=None):
    result = await v.client.get(INVITES, headers=v.admin, params={"batch": batch} if batch else {})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert all("code" not in row and "digest" not in row for row in result.json()["items"])
    return result.json()


def failed(result, status, code):
    assert result.status_code == status and result.json()["error"]["code"] == code


async def test_manual_requires_full_admin_and_current_password_and_rejects_invalid_batches(customer):
    v = customer
    seats(v, 60)
    payload = dict(VERIFY, count=1)
    assert (await v.client.post(MANUAL, json=payload)).status_code == 401
    assert (await v.client.post(MANUAL, headers=v.member, json=payload)).status_code == 403
    assert (await generate(v, current_password="wrong")).status_code == 403
    assert (await v.client.post(MANUAL, headers=v.admin, json={"count": 1})).status_code == 422
    before = await directory(v)
    for field, values in [
        ("count", [0, 51, 1.5, True]), ("initial_usdt", [0, 1000001, 1.5, True]),
        ("valid_days", [0, 31, 1.5, True]), ("batch", ["a/b", "x" * 41]),
        ("code", ["caller-supplied"]),
    ]:
        for value in values:
            invalid = await generate(v, **{field: value})
            assert invalid.status_code == 422 and PASSWORD not in invalid.text
    for emails in [[OTHER], [OTHER, OTHER.upper()]]:
        failed(await generate(v, count=2, emails=emails), 422, "trial_invalid_batch")
    failed(await generate(v, count=2, emails=[OTHER, CUSTOMER]), 409, "trial_already_registered")
    assert await directory(v) == before
    # Largest allowed batch still consists of independent single-use credentials.
    rows = await issue(v, count=50, initial_usdt=1000000, valid_days=30)
    assert all(row["email"] is None for row in rows)
    assert (await directory(v))["pending"] == 50


async def test_bound_batch_code_visibility_unverified_email_and_privacy(staff, caplog):
    v = staff
    seats(v, 3)
    first, second = await issue(v, count=2, emails=[CUSTOMER.upper(), OTHER], batch=" 首批_A ",
                                valid_days=7, initial_usdt=12345)
    assert [first["email"], second["email"]] == [CUSTOMER, OTHER]
    assert first["batch"] == second["batch"] == "首批_a"
    listed = await directory(v, "首批_a")
    assert listed["email_delivery"] is False and listed["pending"] == 2
    assert {row["id"] for row in listed["items"]} == {first["id"], second["id"]}
    assert all(row["delivery"] == "manual" and row["initial_usdt"] == 12345 for row in listed["items"])
    assert all(row["expires_at"] - row["created_at"] == 7 * DAY for row in listed["items"])
    failed(await register(v, OTHER, first["code"]), 400, "trial_invalid_code")
    created = await register(v, CUSTOMER, first["code"].upper())
    assert created.status_code == 201 and not created.json()["is_admin"]
    failed(await register(v, CUSTOMER, first["code"]), 400, "trial_invalid_code")
    member = await login(v, CUSTOMER)
    progress = await v.client.get(PROGRESS, headers=member)
    assert progress.json()["grant"] == "12345" and progress.json()["email_verified"] is False
    security = await v.client.get(SECURITY, headers=member)
    assert security.json()["email_verified"] is False and security.json()["email_delivery"] is False
    events = {row["action"] for row in security.json()["events"]}
    assert "trial_manual_join" in events and "trial_verified" not in events
    reset = await v.client.post(REQUEST, json={"email": CUSTOMER})
    unknown = await v.client.post(REQUEST, json={"email": "unknown@example.com"})
    assert reset.status_code == unknown.status_code == 202 and reset.text == unknown.text
    assert len(v.mail) == 1  # Only the original operator bootstrap.
    exported = await v.client.post("/exchange/privacy/export", headers=member, json=VERIFY)
    assert exported.status_code == 200 and OTHER not in exported.text
    async with v.factory() as db:
        assert not await db.scalar(select(TrialChallenge.id).where(TrialChallenge.purpose == "reset"))
        audit = (await db.execute(select(access.AdminAudit.target, access.AdminAudit.action,
                                         access.AdminAudit.reason, access.AdminAudit.intent))).all()
        for item in (first, second):
            row = await db.get(TrialChallenge, UUID(item["id"]))
            assert row.digest == trial._digest(item["code"]) and row.digest != item["code"]
            exposed = (str(listed) + caplog.text + str(audit) + created.text + exported.text
                       + security.text + progress.text)
            assert item["code"] not in exposed and row.digest not in exposed
    closed = await v.client.post("/exchange/privacy/close", headers=member, json=dict(VERIFY, confirm_email=CUSTOMER))
    assert closed.status_code == 204
    after = await directory(v)
    assert CUSTOMER not in str(after) and after["registered"] == 1 and after["pending"] == 1
    async with v.factory() as db:
        audit = (await db.execute(select(access.AdminAudit.target, access.AdminAudit.intent))).all()
        assert CUSTOMER not in str(audit)


async def test_open_invite_racing_two_recipients_binds_only_the_winner(staff):
    v = staff
    item, = await issue(v, emails=[])
    assert item["email"] is None
    results = await asyncio.gather(*(register(v, address, item["code"]) for address in (CUSTOMER, OTHER)))
    assert sorted(r.status_code for r in results) == [201, 400]
    winner = next(r.json() for r in results if r.status_code == 201)
    listed = await directory(v)
    row = next(r for r in listed["items"] if r["id"] == item["id"])
    assert row["email"] == winner["email"] and row["status"] == "used"
    assert listed["registered"] == 2 and listed["pending"] == 0
    assert listed["batches"][0]["invited"] == 1 and listed["batches"][0]["pending"] == 0
    assert len(v.mail) == 1


async def test_two_open_codes_racing_one_recipient_do_not_burn_the_other_code(staff):
    v = staff
    seats(v, 3)
    rows = await issue(v, count=2)
    results = await asyncio.gather(*(register(v, CUSTOMER, row["code"]) for row in rows))
    assert sorted(r.status_code for r in results) == [201, 409]
    unused = next(row for row, response in zip(rows, results) if response.status_code == 409)
    assert (await directory(v))["pending"] == 1
    assert (await register(v, OTHER, unused["code"])).status_code == 201
    assert (await directory(v))["registered"] == 3


async def test_two_issuers_reserve_whole_batches_and_mail_counts_unbound_seats(customer):
    v = customer
    seats(v, 5)
    # Different operators must contend for venue capacity independently of
    # the per-user interactive lock taken by the API.
    async with v.factory() as db:
        await account_lifecycle.set_admin(db, CUSTOMER, True)
    another = await login(v, CUSTOMER)
    results = await asyncio.gather(*(v.client.post(MANUAL, headers=auth, json=dict(VERIFY, count=2, batch=batch))
                                     for auth, batch in [(v.admin, "alpha"), (another, "beta")]))
    assert sorted(r.status_code for r in results) == [201, 409]
    failed(next(r for r in results if r.status_code != 201), 409, "trial_capacity")
    listing = await directory(v)
    assert listing["pending"] == 2 and listing["registered"] == 2
    assert len({row["batch"] for row in listing["items"] if row["delivery"] == "manual"}) == 1
    assert (await invite(v, OTHER)).status_code == 201
    failed(await invite(v, "one-too-many@example.com"), 409, "trial_capacity")
    assert (await directory(v))["pending"] == 3


async def test_pending_addresses_cannot_be_taken_by_another_channel_or_a_batch(staff):
    v = staff
    seats(v, 8)
    bound, = await issue(v, emails=[CUSTOMER])
    failed(await invite(v, CUSTOMER.upper()), 409, "trial_invite_conflict")
    assert (await invite(v, OTHER)).status_code == 201
    original = v.mail[-1][1]
    open_code, = await issue(v)
    before = await directory(v)
    for address in (CUSTOMER, OTHER):
        failed(await generate(v, emails=["fresh@example.com", address], count=2), 409, "trial_invite_conflict")
        failed(await register(v, address, open_code["code"]), 409, "trial_invite_conflict")
    assert await directory(v) == before
    assert (await register(v, CUSTOMER, bound["code"])).status_code == 201
    assert (await register(v, OTHER, original)).status_code == 201
    assert (await register(v, "fresh@example.com", open_code["code"])).status_code == 201
    assert len(v.mail) == 2


async def test_unbound_revocation_and_expiry_release_capacity_at_exact_deadline(staff, monkeypatch):
    v = staff
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    first, = await issue(v)
    assert first["expires_at"] == now + DAY
    revoke = f"{INVITES}/{first['id']}/revoke"
    assert (await v.client.post(revoke, headers=v.admin, json=VERIFY)).status_code == 204
    assert (await v.client.post(revoke, headers=v.admin, json=VERIFY)).status_code == 409
    failed(await register(v, CUSTOMER, first["code"]), 400, "trial_invalid_code")
    next_code, = await issue(v, valid_days=3, initial_usdt=1)
    assert next_code["expires_at"] == now + 3 * DAY
    async with v.factory() as db:
        now += 3 * DAY - 1
        assert (await trial.invitations(db, v.app.state.trial))["pending"] == 1
        now += 1
        listing = await trial.invitations(db, v.app.state.trial)
        assert listing["pending"] == 0 and {item["status"] for item in listing["items"]} == {
            "used", "revoked", "expired",
        }
    failed(await register(v, CUSTOMER, next_code["code"]), 400, "trial_invalid_code")
    v.admin = await login(v, ADMIN)
    fresh, = await issue(v)
    assert (await register(v, CUSTOMER, fresh["code"])).status_code == 201


async def test_revoke_between_precheck_and_claim_invalidates_in_flight_registration(staff, monkeypatch):
    v = staff
    item, = await issue(v)
    original = trial.claim

    async def revoke_before_claim(*args, **kwargs):
        # A registration can still be hashing the password when the operator
        # revokes a forwarded link. The post-hash check must see that commit.
        pending = v.client.post(f"{INVITES}/{item['id']}/revoke", headers=v.admin, json=VERIFY)
        assert (await asyncio.wait_for(pending, timeout=10)).status_code == 204
        return await original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(trial, "claim", revoke_before_claim)
        failed(await register(v, CUSTOMER, item["code"]), 400, "trial_invalid_code")
    listing = await directory(v)
    assert listing["registered"] == 1 and listing["pending"] == 0
    assert next(r for r in listing["items"] if r["id"] == item["id"])["status"] == "revoked"


async def test_issuer_demotion_invalidates_bound_and_unbound_manual_invites(staff):
    v = staff
    seats(v, 3)
    bound, = await issue(v, emails=[CUSTOMER])
    unbound, = await issue(v)
    async with v.factory() as db:
        await account_lifecycle.set_admin(db, ADMIN, False)
    assert (await generate(v)).status_code == 401
    for recipient, item in ((CUSTOMER, bound), (OTHER, unbound)):
        failed(await register(v, recipient, item["code"]), 400, "trial_invalid_code")
