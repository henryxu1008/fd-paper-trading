"""End-to-end trial admission with real row locks and a local mail sink."""
import asyncio
import re
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from fd_paper_trading.api.app import create_app
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import access, account_lifecycle, trial, trial_bootstrap
from fd_paper_trading.paper_exchange.trial_mail import TrialSettings
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from fd_paper_trading.persistence.base import init_db

ADMIN = "admin@example.com"
CUSTOMER = "trader@example.com"
PASSWORD = "practice-trial-2026"
INVITES = "/exchange/admin/trial/invitations"
SECURITY = "/exchange/security"
REGISTER = "/auth/register"
REQUEST = "/auth/trial/request-reset"
RESET = "/auth/trial/reset"
VERIFY = {"current_password": PASSWORD}


@pytest.fixture
def configured(monkeypatch):
    for name, value in dict(ENABLED="1", SMTP_MODE="local", SMTP_HOST="127.0.0.1", SMTP_PORT="1025",
                            FROM="noreply@example.com", LIMIT="2").items():
        monkeypatch.setenv("FD_TRIAL_" + name, value)


@pytest.fixture
async def site(empty_exchange_database_url, monkeypatch, configured):
    mail = []
    monkeypatch.setattr(TrialSettings, "send", lambda _, email, code, purpose: mail.append((email, code, purpose)))
    app = create_app(database_url=empty_exchange_database_url, paper_exchange=True, paper_only=True)
    try:
        await init_db(app.state.db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1") as client:
            yield SimpleNamespace(app=app, mail=mail, client=client, dsn=empty_exchange_database_url,
                                  factory=app.state.db.session_factory)
    finally:
        await app.state.order_reads.close()
        await app.state.exchange_lab.close()
        await app.state.db.engine.dispose()


async def login(site, email, password=PASSWORD):
    result = await site.client.post("/auth/login", json={"email": email, "password": password})
    assert result.status_code == 200, result.text
    return {"Authorization": "Bearer " + result.json()["access_token"]}


async def register(site, email, code):
    return await site.client.post(REGISTER, json=dict(email=email, password=PASSWORD, trial_code=code))


async def invite(site, email):
    return await site.client.post(INVITES, headers=site.admin, json={**VERIFY, "email": email})


@pytest.fixture
async def staff(site):
    await trial_bootstrap.issue(site.dsn, ADMIN)
    result = await register(site, ADMIN, site.mail[-1][1])
    assert result.status_code == 201 and result.json()["is_admin"] is False
    async with site.factory() as db:
        await account_lifecycle.set_admin(db, ADMIN, True)
    site.admin = await login(site, ADMIN)
    return site


@pytest.fixture
async def customer(staff):
    assert (await invite(staff, CUSTOMER)).status_code == 201
    result = await register(staff, CUSTOMER, staff.mail[-1][1])
    assert result.status_code == 201
    staff.uid = result.json()["id"]
    staff.member = await login(staff, CUSTOMER.upper())
    return staff


async def test_alternate_asgi_launcher_cannot_serve_the_trial_as_open_registration(site, monkeypatch):
    monkeypatch.delenv("FD_TRIAL_ENABLED")
    app = create_app(database_url=site.dsn, paper_only=True)
    try:
        with pytest.raises(RuntimeError, match="trial mode mismatch"):
            async with app.router.lifespan_context(app):
                pytest.fail("An open-registration API started against the trial database")
    finally:
        await app.state.db.engine.dispose()


async def test_only_the_last_bootstrap_recipient_can_register_once(site):
    client = site.client
    mode = await client.get("/auth/trial")
    assert mode.json() == {"enabled": True} and mode.headers["cache-control"] == "no-store"
    for path in ("/tokens", "/accounts", "/exchange/venues", "/exchange/connections", "/exchange/developer"):
        assert (await client.get(path)).status_code == 404
    assert (await register(site, ADMIN, None)).status_code == 403
    await trial_bootstrap.issue(site.dsn, CUSTOMER)
    old = site.mail[-1][1]
    await trial_bootstrap.issue(site.dsn, ADMIN.upper())
    email, code, purpose = site.mail[-1]
    assert (email, purpose) == (ADMIN, "invite") and re.fullmatch("[0-9a-f]{32}", code)
    for recipient, wrong in ((CUSTOMER, code), (CUSTOMER, old), (ADMIN, old)):
        assert (await register(site, recipient, wrong)).json()["error"]["code"] == "trial_invalid_code"
    payload = dict(email=ADMIN, password=PASSWORD, trial_code=code)
    assert (await client.post(REGISTER, json={**payload, "referral_code": "a"*12})).status_code == 403
    assert (await client.post(REGISTER, json={**payload, "password": "tooShort"})).status_code == 400
    results = await asyncio.gather(register(site, ADMIN.upper(), code.upper()), register(site, ADMIN, code))
    assert sorted(r.status_code for r in results) == [201, 400]
    created = next(r for r in results if r.status_code == 201)
    assert not created.json()["is_admin"] and created.json()["email"] == ADMIN
    assert code not in created.text
    with pytest.raises(APIError, match="first signup"):
        await trial_bootstrap.issue(site.dsn, CUSTOMER)
    auth = await login(site, ADMIN)
    assert (await client.get(INVITES, headers=auth)).status_code == 403
    async with site.factory() as db:
        row = await db.scalar(select(TrialChallenge).where(TrialChallenge.email == ADMIN))
        assert code not in row.digest and row.consumed_at and str(row.user_id) == created.json()["id"]
        assert await db.scalar(select(access.SecurityEvent.id).where(access.SecurityEvent.action == "trial_verified"))


async def test_invitation_capacity_rotation_revocation_and_audit(staff):
    client = staff.client
    denied = await client.post(INVITES, headers=staff.admin, json=dict(email=CUSTOMER, current_password="wrong"))
    assert denied.status_code == 403
    assert (await invite(staff, ADMIN)).status_code == 409
    results = await asyncio.gather(invite(staff, CUSTOMER), invite(staff, "other@example.com"))
    assert sorted(r.status_code for r in results) == [201, 409]
    email, old, _ = staff.mail[-1]
    created = next(r.json() for r in results if r.status_code == 201)
    response = await invite(staff, email)
    new = staff.mail[-1][1]
    assert response.status_code == 201 and new not in response.text
    assert response.json()["id"] != created["id"]
    assert (await register(staff, email, old)).status_code == 400
    listing = await client.get(INVITES, headers=staff.admin)
    data = listing.json()
    assert (data["limit"], data["registered"], data["pending"]) == (2, 1, 1)
    assert new not in listing.text and "digest" not in listing.text
    for ident, expected in [(created["id"], 409), (response.json()["id"], 204)]:
        revoke = await client.post(f"{INVITES}/{ident}/revoke", headers=staff.admin, json=VERIFY)
        assert revoke.status_code == expected
    assert (await register(staff, email, new)).status_code == 400
    async with staff.factory() as db:
        actions = list(await db.scalars(select(access.AdminAudit.action).where(access.AdminAudit.target == email)))
        assert sorted(actions) == ["trial_invite", "trial_invite", "trial_revoke"]


async def test_email_recovery_consumed_once_and_ends_sessions(customer):
    site = customer
    client = site.client
    assert (await client.get(INVITES, headers=site.member)).status_code == 403
    assert (await client.post(INVITES, headers=site.member, json={**VERIFY, "email": ADMIN})).status_code == 403
    recovery = await client.post(SECURITY + "/recovery", headers=site.member, json=VERIFY)
    assert recovery.status_code == 200
    before = len(site.mail)
    replies = [await client.post(REQUEST, json={"email": address}) for address in
               ("unknown@example.com", "invalid", CUSTOMER.upper(), CUSTOMER)]
    assert all(r.status_code == 202 and r.text == replies[0].text for r in replies)
    assert len(site.mail) == before + 1
    email, code, purpose = site.mail[-1]
    assert (email, purpose) == (CUSTOMER, "reset") and code not in replies[0].text
    payload = dict(email=CUSTOMER, code=code, new_password="new-password-for-trial")
    assert (await client.post(RESET, json={**payload, "email": ADMIN})).status_code == 400
    assert (await client.post(RESET, json={**payload, "code": site.mail[-2][1]})).status_code == 400
    results = await asyncio.gather(*(client.post(RESET, json=payload) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [204, 400]
    assert (await client.get(SECURITY, headers=site.member)).status_code == 401
    assert (await client.post("/auth/login", json=dict(email=email, password=PASSWORD))).status_code == 401
    auth = await login(site, email, payload["new_password"])
    status = (await client.get(SECURITY, headers=auth)).json()
    assert not status["recovery_enabled"] and len(status["sessions"]) == 1
    assert "password_recovered" in {event["action"] for event in status["events"]}
    assert (await client.get(SECURITY, headers=site.admin)).status_code == 200


async def test_mailbox_recovery_preserves_authenticator(customer, monkeypatch):
    from cryptography.fernet import Fernet
    from passlib.totp import TOTP

    site = customer
    ts = access.now()
    monkeypatch.setattr(access, "now", lambda: ts)
    site.app.state.exchange_factor_key = Fernet.generate_key().decode()
    base = SECURITY + "/authenticator/"
    start = await site.client.post(base + "start", headers=site.member, json=VERIFY)
    key = TOTP.from_uri(start.json()["uri"])
    enabled = await site.client.post(base + "enable", headers=site.member, json={"code": key.generate(ts).token})
    assert enabled.status_code == 200
    assert (await site.client.post(REQUEST, json={"email": CUSTOMER})).status_code == 202
    reset = dict(email=CUSTOMER, code=site.mail[-1][1], new_password="new-password-for-trial")
    assert (await site.client.post(RESET, json=reset)).status_code == 204
    signin = dict(email=CUSTOMER, password=reset["new_password"])
    result = await site.client.post("/auth/login", json=signin)
    assert result.status_code == 403 and result.json()["error"]["code"] == "factor_required"
    ts += 30
    signin["factor"] = key.generate(ts).token
    assert (await site.client.post("/auth/login", json=signin)).status_code == 200


async def test_disabled_customer_cannot_reuse_old_sessions_or_pending_reset(customer):
    site = customer
    client = site.client
    assert (await client.post(REQUEST, json={"email": CUSTOMER})).status_code == 202
    count = len(site.mail)
    reset = dict(email=CUSTOMER, code=site.mail[-1][1], new_password="new-password-for-trial")
    for operation in ("disable", "enable"):
        action = dict(password=PASSWORD, reason="Customer access test", request_id=str(uuid4()), action=operation)
        result = await client.post("/exchange/admin/users/" + site.uid, headers=site.admin, json=action)
        assert result.status_code == 200, result.text
        assert (await client.get(SECURITY, headers=site.member)).status_code == 401
        assert (await client.post(RESET, json=reset)).status_code == 400
        if operation == "disable":
            assert (await client.post("/auth/login", json=dict(email=CUSTOMER, password=PASSWORD))).status_code == 403
            await trial.request_reset(site.factory, site.app.state.trial, CUSTOMER)
            assert len(site.mail) == count
            assert (await invite(site, "new@example.com")).status_code == 409
    await login(site, CUSTOMER)


async def test_challenges_expire_at_deadline_using_wall_time(staff, monkeypatch):
    origin = access.now()
    monkeypatch.setattr(access, "now", lambda: origin)
    assert (await invite(staff, CUSTOMER)).status_code == 201
    code = staff.mail[-1][1]
    assert (await staff.client.post(REQUEST, json={"email": ADMIN})).status_code == 202
    reset = dict(email=ADMIN, code=staff.mail[-1][1], new_password="new-password-for-trial")
    origin += trial.RESET_TTL
    assert (await staff.client.post(RESET, json=reset)).status_code == 400
    origin += trial.INVITE_TTL - trial.RESET_TTL
    assert (await register(staff, CUSTOMER, code)).status_code == 400
    async with staff.factory() as db:
        listing = await trial.invitations(db, staff.app.state.trial)
        assert listing["pending"] == 0 and {i["status"] for i in listing["items"]} == {"used", "expired"}


async def test_role_change_revokes_issuer_grants(staff):
    assert (await invite(staff, CUSTOMER)).status_code == 201
    code = staff.mail[-1][1]
    async with staff.factory() as db:
        await account_lifecycle.set_admin(db, ADMIN, False)
    assert (await register(staff, CUSTOMER, code)).status_code == 400
    assert (await staff.client.get(INVITES, headers=staff.admin)).status_code == 401


async def test_smtp_failure_closes_only_the_failed_challenge(staff, monkeypatch, caplog):
    def fail(_, email, code, purpose):
        staff.mail.append((email, code, purpose))
        raise OSError(f"mail sink failed {code}")

    with monkeypatch.context() as patch:
        patch.setattr(TrialSettings, "send", fail)
        response = await invite(staff, CUSTOMER)
        assert response.status_code == 503
        code = staff.mail[-1][1]
        assert code not in caplog.text + response.text
        assert (await register(staff, CUSTOMER, code)).status_code == 400
        request = await staff.client.post(REQUEST, json={"email": ADMIN})
        assert request.status_code == 202
        reset = dict(email=ADMIN, code=staff.mail[-1][1], new_password="new-password-for-trial")
        assert (await staff.client.post(RESET, json=reset)).status_code == 400
    assert (await invite(staff, "another@example.com")).status_code == 201


async def test_regular_local_registration_keeps_its_existing_contract(app, client):
    assert (await client.get("/api/v1/auth/trial")).json() == {"enabled": False}
    payload = {"email": CUSTOMER, "password": "eight888"}
    assert (await client.post("/api/v1" + REGISTER, json={**payload, "trial_code": "a"*32})).status_code == 403
    assert (await client.post("/api/v1" + REGISTER, json=payload)).status_code == 201
    # A built SPA may have a GET catch-all for this path.
    assert "/api/v1" + REQUEST not in app.openapi()["paths"]
    assert (await client.post("/api/v1" + REQUEST, json={"email": CUSTOMER})).status_code in (404, 405)


def test_only_synthetic_isolated_exchange_can_run_trial(configured, monkeypatch):
    for mode in ({}, {"paper_only": True}, dict(paper_only=True, paper_exchange=True, public_quotes=True)):
        with pytest.raises(ValueError, match="synthetic"):
            create_app(**mode)
    for name in ("FD_EXCHANGE_VAULT", "FD_VENUE_ACCOUNTS_FILE", "FD_SANDBOX_OKX_STREAM"):
        with monkeypatch.context() as env:
            env.setenv(name, "1")
            with pytest.raises(ValueError, match="synthetic"):
                create_app(paper_only=True, paper_exchange=True)


@pytest.mark.parametrize(("setting", "value"), [
    ("SMTP_HOST", "external.example.com"), ("SMTP_PORT", "0"), ("SMTP_MODE", "plain"),
    ("SMTP_MODE", "tls"), ("SMTP_PASSWORD_FILE", "not-allowed"), ("FROM", "not-email"),
    ("LIMIT", "0"), ("LIMIT", "501"),
])
def test_invalid_delivery_settings_fail_closed(configured, monkeypatch, setting, value):
    monkeypatch.setenv("FD_TRIAL_" + setting, value)
    with pytest.raises(ValueError, match="SMTP"):
        TrialSettings.read()


@pytest.mark.parametrize("mode", ["starttls", "tls"])
def test_external_transport_uses_verified_tls_and_a_file_secret(configured, mode, monkeypatch, tmp_path):
    import smtplib
    import ssl
    from unittest.mock import MagicMock

    secret = tmp_path / "password"
    secret.write_text("mock-mail-password\n")
    for key, value in dict(HOST="smtp.example.com", MODE=mode, USER="service", PASSWORD_FILE=str(secret)).items():
        monkeypatch.setenv("FD_TRIAL_SMTP_" + key, value)
    transport = MagicMock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", transport)
    monkeypatch.setattr(smtplib, "SMTP", transport)
    settings = TrialSettings.read()
    assert "mock-mail-password" not in repr(settings)
    settings.send(CUSTOMER, "a"*32, "reset")
    smtp = transport.return_value
    tls = smtp.starttls if mode == "starttls" else transport
    context = tls.call_args.kwargs["context"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    calls = [call[0] for call in smtp.method_calls]
    assert calls == (["starttls"] if mode == "starttls" else []) + ["login", "send_message"]
    smtp.login.assert_called_once_with("service", "mock-mail-password")
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == CUSTOMER and "a"*32 in message.get_content().splitlines()
