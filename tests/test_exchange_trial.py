"""End-to-end trial admission with real row locks and a local mail sink."""
import asyncio
import base64
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from fd_paper_trading.api.app import create_app
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import access, account_lifecycle, real_funding, trial, trial_bootstrap, tron_nile
from fd_paper_trading.paper_exchange.identity_review import IdentityReview
from fd_paper_trading.paper_exchange.models import Trade, Wallet
from fd_paper_trading.paper_exchange.rules import option_payout
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.paper_exchange.trial_mail import TrialSettings
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from fd_paper_trading.persistence.base import init_db
from fd_paper_trading.rate_limit import RateLimiter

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


async def test_timed_options_use_reviewed_rate_and_settle_once_on_expiry(customer):
    site = customer
    endpoint = "/exchange/options/terms"
    admin_endpoint = "/exchange/admin/options/terms"
    orders = "/exchange/orders"
    stamp = [1_766_966_400]
    clock = lambda: stamp[0]
    site.app.state.exchange_clock = clock
    before = await site.client.get(endpoint)
    assert before.status_code == 200 and before.headers["cache-control"] == "no-store"
    terms = before.json()
    assert terms == {"revision": 0, "durations": [120, 300, 600, 1200, 1800],
                     "rates": {str(seconds): None for seconds in (120, 300, 600, 1200, 1800)}}

    tape = site.app.state.exchange_tape
    symbol = "BTCUSDT"
    entry = tape.frame(symbol, stamp[0]).mark
    closing = tape.frame(symbol, stamp[0] + 120).mark
    payload = {"request_id": str(uuid4()), "symbol": symbol, "product": "options",
               "side": "PUT" if closing < entry else "CALL", "duration": 120, "stake_usdt": "100.25",
               "return_bps": 1500, "quoted_at": stamp[0]}
    assert (await site.client.post(orders, headers=site.member, json=payload)).status_code == 409
    rates = {**terms["rates"], "120": 1500, "300": 2500, "600": 3000}
    update = {"revision": 0, "rates": rates}
    assert (await site.client.put(admin_endpoint, headers=site.member, json=update)).status_code == 403
    edited = await site.client.put(admin_endpoint, headers=site.admin, json=update)
    assert edited.status_code == 200 and edited.json()["revision"] == 1, edited.text
    assert (await site.client.post(orders, headers=site.member,
                                  json={**payload, "return_bps": 1000})).status_code == 409
    assert (await site.client.post(orders, headers=site.member,
                                  json={**payload, "duration": 1800})).status_code == 409

    booked = await site.client.post(orders, headers=site.member, json=payload)
    assert booked.status_code == 200 and booked.json()["event"] == "PREMIUM", booked.text
    ident = UUID(booked.json()["id"])
    amended = await site.client.put(admin_endpoint, headers=site.admin, json={"revision": 1, "rates": {**rates, "120": 3000}})
    assert amended.status_code == 200 and amended.json()["revision"] == 2, amended.text
    assert (await site.client.put(admin_endpoint, headers=site.admin, json=update)).status_code == 409
    retry = await site.client.post(orders, headers=site.member, json=payload)
    assert retry.status_code == 200 and retry.json()["replayed"] is True, retry.text

    async def settle():
        async with site.factory() as db:
            wallet, _, live = await Exchange(db, UUID(site.uid), clock, tape).synchronize()
            trade = await db.get(Trade, ident)
            result = wallet.available, len(live), trade.status, trade.realized_pnl
            assert trade.plan["timed_return_bps"] == 1500
            assert option_payout(trade, entry) == Decimal("100.25")
            adverse = entry + 1 if payload["side"] == "PUT" else entry - 1
            assert option_payout(trade, adverse) == 0
            await db.commit()
            return result

    stamp[0] += 118
    assert await settle() == (Decimal("9899.75"), 1, "ACTIVE", None)
    stamp[0] += 2
    profit = Decimal("15.0375") if closing != entry else Decimal(0)
    assert await settle() == (Decimal("10000") + profit, 0, "EXPIRED", profit)
    assert await settle() == (Decimal("10000") + profit, 0, "EXPIRED", profit)


@pytest.mark.parametrize("decision,reason", [("approved", "materials_checked"), ("rejected", "identity_mismatch")])
async def test_identity_review_permissions_resubmission_and_idempotency(customer, decision, reason):
    site = customer
    owner = "/exchange/identity-review"
    queue = "/exchange/admin/identity-reviews"
    target = f"{queue}/{site.uid}"
    headers = {"headers": site.member}
    admin = {"headers": site.admin}
    image = Path(__file__).resolve().parents[1] / "web/src/exchange/pwa/getkr.jpg"
    upload = {"revision": 0, "cpf": "000.000.001-91", "front": base64.b64encode(image.read_bytes()).decode()}
    assert (await site.client.get(queue, **headers)).status_code == 403
    assert (await site.client.post(owner, **headers, json=upload)).status_code == 503
    site.app.state.exchange_identity_key = Fernet.generate_key().decode()
    invalid = await site.client.post(owner, **headers, json={**upload, "cpf": "000.000.001-92"})
    assert invalid.status_code == 422 and upload["front"] not in invalid.text
    pending = await site.client.post(owner, **headers, json=upload)
    assert pending.status_code == 200 and pending.json()["status"] == "pending"
    assert pending.json()["materials_available"] is True and "cpf" not in pending.json()
    assert (await site.client.post(owner, **headers, json=upload)).json() == pending.json()
    revision = pending.json()["revision"]
    materials = target + "/materials"
    assert (await site.client.get(materials, **headers, params={"revision": revision})).status_code == 403
    view = await site.client.get(materials, **admin, params={"revision": revision})
    assert view.status_code == 200 and view.headers["cache-control"] == "no-store"
    assert view.json() == {"cpf": "00000000191", "front": upload["front"], "back": None}
    supplement = dict(decision="needs_documents", reason="document_missing", revision=revision,
                      request_id=str(uuid4()))
    assert (await site.client.post(target, **headers, json=supplement)).status_code == 403
    assert (await site.client.post(target, **admin, json={**supplement, "reason": "materials_checked"})).status_code == 422
    result = await site.client.post(target, **admin, json=supplement)
    assert result.status_code == 200
    latest = (await site.client.get(owner, **headers)).json()
    assert latest["status"] == "needs_documents" and latest["reason"] == "document_missing"
    assert "reviewer" not in latest and latest["materials_available"] is False
    assert (await site.client.post(owner, **headers, json={**upload, "revision": revision})).status_code == 409
    revised = {"revision": latest["revision"], "front": upload["front"], "legal_name": "João Exemplo",
               "document_type": "passport", "document_number": "EXAMPLE123", "selfie": upload["front"]}
    assert (await site.client.post(owner, **headers, json={**revised, "document_type": "identity_card"})).status_code == 422
    resubmitted = (await site.client.post(owner, **headers, json=revised)).json()
    assert resubmitted["status"] == "pending" and resubmitted["reason"] is None
    assert revised["legal_name"] not in str(resubmitted)
    command = dict(decision=decision, reason=reason, revision=resubmitted["revision"],
                   request_id=str(uuid4()))
    assert (await site.client.post(target, **admin, json={**command, "revision": revision})).status_code == 409
    if decision == "approved":
        assert (await site.client.post(target, **admin, json=command)).status_code == 409
    view = await site.client.get(materials, **admin, params={"revision": resubmitted["revision"]})
    assert view.status_code == 200 and view.json() == {k: v for k, v in revised.items() if k != "revision"} | {"back": None}
    saved = (await site.client.post(target, **admin, json=command)).json()
    assert saved["replayed"] is False
    assert (await site.client.post(target, **admin, json=command)).json() == {**saved, "replayed": True}
    rows = (await site.client.get(queue, **admin, params={"status": decision, "q": CUSTOMER})).json()["items"]
    assert len(rows) == 1 and rows[0]["reviewer"] == ADMIN and rows[0]["status"] == decision
    assert "cpf" not in rows[0] and rows[0]["materials_available"] is False
    async with site.factory() as db:
        assert await db.scalar(select(IdentityReview.sealed_material).where(IdentityReview.user_id == UUID(site.uid))) is None
    audit = (await site.client.get("/exchange/admin/audit", **admin, params={"action": "identity_review"})).json()
    assert [row["reason"] for row in audit["items"]] == [reason, "document_missing"]


async def test_real_usdt_separate_cash_review_and_verified_transfers(customer):
    from fd_paper_trading.persistence.models import User

    site = customer
    site.app.state.access_limiter = RateLimiter(rate=100, burst=100)
    member, admin = {"headers": site.member}, {"headers": site.admin}
    funding = "/exchange/funding/real"
    review = "/exchange/admin/funding/real"
    receiving = "TA4Wt1DUCqz6YegbnsmqsWC5uUfbdBqPxm"
    destination = "TG1YyTqihYBVjbzaoEm5gUdiZDNwHndhRg"
    deposit_hash, withdrawal_hash = "a" * 64, "b" * 64
    amount = real_funding.amount_atomic
    verify = {"current_password": PASSWORD}
    spending = {"request_id": str(uuid4()), "destination": destination, "amount": "10"}

    class CustodyFixture:
        name = "isolated-test"
        network = real_funding.NETWORK
        contract = real_funding.CONTRACT
        deposit = None
        payout = None

        async def deposit_address(self, request_id):
            return receiving

        async def allowed_destination(self, address):
            return address == destination

        async def confirmed_deposit(self, tx_id, index):
            return self.deposit

        async def confirmed_payout(self, request_id, tx_id, index):
            return self.payout if request_id == self.payout_request else None

    assert (await site.client.get(funding, **member)).json() == {"enabled": False, "trading": False}
    assert (await site.client.post(funding + "/withdrawals", **member, json=spending)).status_code == 404
    adapter = CustodyFixture()
    site.app.state.real_custody = adapter
    assert (await site.client.get(funding, **member)).json() == {"enabled": False, "trading": False}
    site.app.state.real_funding_open = True
    assert (await site.client.post(funding + "/withdrawals", **member, json=spending)).status_code == 403
    assert (await site.client.get(review, **member)).status_code == 403
    site.app.state.exchange_identity_key = Fernet.generate_key().decode()
    image = Path(__file__).resolve().parents[1] / "web/src/exchange/pwa/getkr.jpg"
    pending = await site.client.post("/exchange/identity-review", **member, json={
        "revision": 0, "legal_name": "Test Account", "document_type": "passport",
        "document_number": "TEST123", "front": base64.b64encode(image.read_bytes()).decode(),
    })
    assert pending.status_code == 200
    rev = pending.json()["revision"]
    identity = "/exchange/admin/identity-reviews/" + site.uid
    assert (await site.client.get(identity + "/materials", **admin, params={"revision": rev})).status_code == 200
    assert (await site.client.post(identity, **admin, json={"revision": rev, "decision": "approved",
        "reason": "materials_checked", "request_id": str(uuid4())})).status_code == 200
    assert (await site.client.get("/exchange/portfolio", **member)).json()["available"] == "10000.00000000"
    assert (await site.client.post(funding + "/withdrawals", **member, json=spending)).status_code == 409
    async with site.factory() as db:
        user = await db.get(User, UUID(site.uid))
        with pytest.raises(APIError, match="Insufficient real USDT balance"):
            await real_funding.reserve_order(db, user, uuid4(), amount("1"), "broker-fixture")

    ticket = await site.client.post("/exchange/support", **member, json={
        "request_id": str(uuid4()), "title": "USDT · 充值咨询", "category": "assets", "text": "Test deposit request",
    })
    assert ticket.status_code == 200
    application = {**verify, "ticket": ticket.json()["id"], "request_id": str(uuid4()), "amount": "100"}
    opened = await site.client.post(review + "/deposits", **admin, json=application)
    assert opened.status_code == 200 and opened.json()["address"] == receiving
    assert (await site.client.post(review + "/deposits", **admin, json=application)).json() == opened.json()
    deposit = f"{review}/deposit/{opened.json()['id']}/reconcile"
    proof = {**verify, "tx_id": deposit_hash, "log_index": 0}
    assert (await site.client.post(deposit, **admin, json=proof)).status_code == 409
    adapter.deposit = real_funding.Transfer("tron-nile", real_funding.CONTRACT, deposit_hash, 0, receiving, amount("100"))
    assert (await site.client.post(deposit, **admin, json=proof)).status_code == 409
    assert (await site.client.get(funding, **member)).json()["available"] == "0.000000"
    adapter.deposit = real_funding.Transfer(real_funding.NETWORK, real_funding.CONTRACT, deposit_hash, 0, receiving, amount("100"))
    assert (await site.client.post(deposit, **admin, json=proof)).json()["state"] == "credited"
    assert (await site.client.post(deposit, **admin, json=proof)).json()["state"] == "credited"

    async with site.factory() as db:
        owner = await db.get(User, UUID(site.uid))
        order_id = uuid4()
        await real_funding.reserve_order(db, owner, order_id, amount("25"), "broker-fixture")
        await db.commit()
    real = (await site.client.get(funding, **member)).json()
    assert (real["available"], real["held"]) == ("75.000000", "25.000000")
    async with site.factory() as db:
        await real_funding.finish_order(db, order_id, "broker-fixture", amount("20"))
        await db.commit()

    pending = await site.client.post(funding + "/withdrawals", **member, json=spending)
    assert pending.status_code == 200 and pending.json()["state"] == "pending"
    withdrawal = review + "/withdrawals/" + pending.json()["id"]
    rejected = {**verify, "decision": "rejected", "reason": "Test rejection"}
    assert (await site.client.post(withdrawal + "/review", **admin, json=rejected)).json()["state"] == "rejected"
    assert (await site.client.get(funding, **member)).json()["available"] == "80.000000"
    spending["request_id"] = str(uuid4())
    pending = await site.client.post(funding + "/withdrawals", **member, json=spending)
    ident = pending.json()["id"]
    withdrawal = review + "/withdrawals/" + ident
    decision = {**verify, "decision": "approved", "reason": "Test approval"}
    assert (await site.client.post(withdrawal + "/review", **admin, json=decision)).json()["state"] == "approved"
    real = (await site.client.get(funding, **member)).json()
    assert (real["available"], real["held"]) == ("70.000000", "10.000000")
    adapter.payout_request = UUID(ident)
    adapter.payout = real_funding.Transfer(real_funding.NETWORK, real_funding.CONTRACT, withdrawal_hash, 0, destination, amount("10"))
    payout = f"{review}/withdrawal/{ident}/reconcile"
    paid = {**verify, "tx_id": withdrawal_hash, "log_index": 0}
    assert (await site.client.post(payout, **admin, json=paid)).json()["state"] == "paid"
    assert (await site.client.post(payout, **admin, json=paid)).json()["state"] == "paid"
    real = (await site.client.get(funding, **member)).json()
    assert (real["available"], real["held"], real["trading"]) == ("70.000000", "0.000000", False)
    assert any(row["tx_id"] == withdrawal_hash and row["state"] == "paid" for row in real["items"])
    assert "real_funds" in (await site.client.get("/exchange/privacy", **member)).json()["blockers"]

    attempts = await asyncio.gather(*(site.client.post(funding + "/withdrawals", **member, json={
        **spending, "request_id": str(uuid4()), "amount": "60",
    }) for _ in range(2)))
    assert sorted(response.status_code for response in attempts) == [200, 409]
    assert (await site.client.get("/exchange/portfolio", **member)).json()["available"] == "10000.00000000"


async def test_nile_deposits_require_review_and_credit_confirmed_logs_once(customer, monkeypatch):
    site = customer
    member, admin = {"headers": site.member}, {"headers": site.admin}
    endpoint, queue = "/exchange/funding/nile", "/exchange/admin/funding/nile"
    assert (await site.client.get(endpoint, **member)).json() == {"enabled": False}
    assert (await site.client.post(endpoint + "/address", **member)).status_code == 404

    # Public address test vectors. The gateway is replaced by deterministic receipts.
    contract, address = "TG1YyTqihYBVjbzaoEm5gUdiZDNwHndhRg", "TA4Wt1DUCqz6YegbnsmqsWC5uUfbdBqPxm"
    site.app.state.funding_nile = tron_nile.NileSettings.read({
        "FD_TRON_NILE_ENABLED": "1", "FD_TRON_NILE_TEST_TOKEN": contract, "FD_TRON_NILE_ADDRESSES": address,
    })
    assert (await site.client.post(endpoint + "/address", **member)).status_code == 403
    assert (await site.client.get(queue, **member)).status_code == 403

    site.app.state.exchange_identity_key = Fernet.generate_key().decode()
    image = Path(__file__).resolve().parents[1] / "web/src/exchange/pwa/getkr.jpg"
    review = await site.client.post("/exchange/identity-review", **member, json={
        "revision": 0, "cpf": "000.000.001-91", "front": base64.b64encode(image.read_bytes()).decode(),
    })
    assert review.status_code == 200, review.text
    revision = review.json()["revision"]
    target = f"/exchange/admin/identity-reviews/{site.uid}"
    assert (await site.client.get(target + "/materials", **admin, params={"revision": revision})).status_code == 200
    result = await site.client.post(target, **admin, json={
        "decision": "approved", "reason": "materials_checked", "revision": revision, "request_id": str(uuid4()),
    })
    assert result.status_code == 200, result.text

    portfolio = await site.client.get("/exchange/portfolio", **member)
    assert portfolio.status_code == 200, portfolio.text
    wallet = select(Wallet.available, Wallet.sequence).where(Wallet.user_id == UUID(site.uid))
    async with site.factory() as db:
        original_balance = (await db.execute(wallet)).one()
    for _ in range(2):
        assert (await site.client.post(endpoint + "/address", **member)).json() == {"address": address}

    tx_id = "ab" * 32
    contract_hex, address_hex = tron_nile.address_hex(contract), tron_nile.address_hex(address)
    payload = {}

    def event(token, sender, recipient, amount):
        return {"address": token, "topics": [tron_nile.TRANSFER, sender.zfill(64), recipient.zfill(64)],
                "data": f"{amount:064x}"}

    async def verify(settings, requested, destination):
        assert settings.contract == contract and destination == address
        return tron_nile.parse_receipt(payload, requested, contract_hex, address_hex)

    monkeypatch.setattr(tron_nile, "verify", verify)
    submit = {**member, "json": {"tx_id": tx_id.upper()}}

    async def claim(state, amount="0.000000"):
        response = await site.client.post(endpoint + "/claims", **submit)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert (response.json()["state"], response.json()["amount"]) == (state, amount)

    await claim("pending")
    payload.update(id=tx_id, blockNumber=100, receipt={"result": "REVERT"})
    await claim("failed")
    payload.update(receipt={"result": "SUCCESS"}, log=[
        event("22" * 20, "11" * 20, address_hex, 99),
        event(contract_hex, "11" * 20, "33" * 20, 99),
        event(contract_hex, address_hex, address_hex, 99),
        event(contract_hex, "0" * 40, address_hex, 99),
    ])
    await claim("unmatched")
    payload["log"].append(event(contract_hex, "11" * 20, address_hex, 1_000_023))
    payload["log"].append(event(contract_hex, "22" * 20, address_hex, 40))
    await asyncio.gather(claim("credited", "1.000063"), claim("credited", "1.000063"))
    assert (await site.client.get(endpoint, **member)).json()["balance"] == "1.000063"
    assert (await site.client.get(queue, **admin)).json()["total_credited"] == "1.000063"
    reconciled = (await site.client.get(f"{queue}/{site.uid}/{tx_id}", **admin)).json()
    assert reconciled == {"chain_state": "credited", "chain_amount": "1.000063", "ledger_amount": "1.000063",
                          "matches": True}
    async with site.factory() as db:
        assert (await db.execute(wallet)).one() == original_balance

    await check_nile_withdrawals(site, monkeypatch, contract, address, original_balance, wallet)


async def check_nile_withdrawals(site, monkeypatch, contract, address, original_balance, wallet):
    member, admin = {"headers": site.member}, {"headers": site.admin}
    endpoint = "/exchange/funding/nile/withdrawals"
    queue = "/exchange/admin/funding/nile/withdrawals"
    payout, destination = "TG6rrQgTkf3e85cYzqtD2q8fYuJDdM99Rx", "TGCAjMXComunWZEXCT1LPBdcYbDVuyexBv"
    site.app.state.access_limiter = RateLimiter(rate=0.2, burst=50)
    assert (await site.client.get(endpoint, **member)).json() == {"enabled": False}
    site.app.state.funding_nile = tron_nile.NileSettings.read({
        "FD_TRON_NILE_ENABLED": "1", "FD_TRON_NILE_TEST_TOKEN": contract, "FD_TRON_NILE_ADDRESSES": address,
        "FD_TRON_NILE_PAYOUT_ADDRESS": payout,
    })
    assert (await site.client.get(queue, **member)).status_code == 403

    def application(amount):
        return {"request_id": str(uuid4()), "destination": destination, "amount": amount}

    async def request(data):
        return await site.client.post(endpoint, **member, json=data)

    async def balances(available, frozen, paid="0.000000"):
        response = await site.client.get(endpoint, **member)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert [response.json()[key] for key in ("available", "frozen", "paid")] == [available, frozen, paid]

    await balances("1.000063", "0.000000")
    assert (await request({**application("0.700000"), "destination": address})).status_code == 422
    first, second = application("0.700000"), application("0.700000")
    responses = await asyncio.gather(request(first), request(second))
    assert sorted(result.status_code for result in responses) == [200, 409], [result.text for result in responses]
    accepted = next(index for index, result in enumerate(responses) if result.status_code == 200)
    record = responses[accepted].json()
    assert (await request([first, second][accepted])).json() == record
    await balances("0.300063", "0.700000")
    review_url = f"{queue}/{record['id']}/review"
    rejection = {"decision": "rejected", "reason": "Wrong test wallet"}
    assert (await site.client.post(review_url, **member, json=rejection)).status_code == 403
    assert (await site.client.post(review_url, **admin, json={"decision": "rejected"})).status_code == 422
    rejected = await site.client.post(review_url, **admin, json=rejection)
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "rejected"
    await balances("1.000063", "0.000000")

    result = await request(application("0.400023"))
    assert result.status_code == 200, result.text
    withdrawal_url = f"{queue}/{result.json()['id']}"
    tx_id = "cd" * 32
    proof = {"tx_id": tx_id}
    assert (await site.client.post(withdrawal_url + "/payout", **admin, json=proof)).status_code == 409
    approved = await site.client.post(withdrawal_url + "/review", **admin, json={"decision": "approved"})
    assert approved.status_code == 200 and approved.json()["state"] == "approved", approved.text
    assert (await site.client.post(withdrawal_url + "/review", **admin, json=rejection)).status_code == 409
    rows = (await site.client.get(queue, **admin, params={"state": "approved"})).json()["items"]
    assert [row["id"] for row in rows] == [result.json()["id"]] and rows[0]["payout_address"] == payout

    receipt = {}
    contract_hex, sender_hex, destination_hex = [tron_nile.address_hex(value) for value in (contract, payout, destination)]

    async def verify(settings, requested, address, *, source=None):
        assert settings.contract == contract and source == payout and address == destination
        return tron_nile.parse_receipt(receipt, requested, contract_hex, destination_hex, source=sender_hex)

    monkeypatch.setattr(tron_nile, "verify", verify)
    pending = await site.client.post(withdrawal_url + "/payout", **admin, json=proof)
    assert pending.status_code == 200 and pending.json()["state"] == "confirming", pending.text
    await balances("0.600040", "0.400023")
    assert (await site.client.post(withdrawal_url + "/payout", **admin, json={"tx_id": "ef" * 32})).status_code == 409

    receipt.update(id=tx_id, blockNumber=120, blockTimeStamp=(approved.json()["reviewed_at"] + 2) * 1000,
                   receipt={"result": "SUCCESS"}, log=[
        {"address": contract_hex, "topics": [tron_nile.TRANSFER, ("11" * 20).zfill(64), destination_hex.zfill(64)],
         "data": f"{400_023:064x}"},
    ])
    mismatch = await site.client.post(withdrawal_url + "/payout", **admin, json=proof)
    assert mismatch.status_code == 200 and mismatch.json()["state"] == "mismatch", mismatch.text
    await balances("0.600040", "0.400023")
    receipt["log"][0]["topics"][1] = sender_hex.zfill(64)
    # Use a second, matching TxID after the mismatched proof has been recorded.
    proof = {"tx_id": "ef" * 32}
    receipt["id"] = proof["tx_id"]
    receipt["log"][0]["data"] = f"{400_022:064x}"
    assert (await site.client.post(withdrawal_url + "/payout", **admin, json=proof)).status_code == 409
    receipt["log"][0]["data"] = f"{400_023:064x}"
    paid = await site.client.post(withdrawal_url + "/payout", **admin, json=proof)
    assert paid.status_code == 200 and paid.json()["state"] == "paid", paid.text
    assert (await site.client.post(withdrawal_url + "/payout", **admin, json=proof)).json() == paid.json()
    await balances("0.600040", "0.000000", "0.400023")

    other = await request(application("0.400023"))
    assert other.status_code == 200, other.text
    other_url = f"{queue}/{other.json()['id']}"
    assert (await site.client.post(other_url + "/review", **admin, json={"decision": "approved"})).status_code == 200
    assert (await site.client.post(other_url + "/payout", **admin, json=proof)).status_code == 409
    await balances("0.200017", "0.400023", "0.400023")
    async with site.factory() as db:
        assert (await db.execute(wallet)).one() == original_balance


async def test_only_the_last_bootstrap_recipient_can_register_once(site):
    client = site.client
    mode = await client.get("/auth/trial")
    assert mode.json() == {"enabled": True, "public_signup": False}
    assert mode.headers["cache-control"] == "no-store"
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
    assert (await client.get("/api/v1/auth/trial")).json() == {"enabled": False, "public_signup": False}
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


PROGRESS = "/exchange/trial/progress"


async def test_batch_funnel_counts_people_and_progress_is_read_only(staff):
    from fd_paper_trading.paper_exchange.models import Entry, Wallet

    client = staff.client

    async def directory(batch=None):
        result = await client.get(INVITES, headers=staff.admin, params={"batch": batch} if batch else {})
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        return result.json()

    assert (await directory())["batches"] == []  # operator initialization is not a trial conversion
    assert (await client.get(PROGRESS)).status_code == 401
    body = {**VERIFY, "email": CUSTOMER}
    for invalid in ["a/b", "-no", "x"*41, ""]:
        assert (await client.post(INVITES, headers=staff.admin, json={**body, "batch": invalid})).status_code == 422
    sent = await client.post(INVITES, headers=staff.admin, json={**body, "batch": " 首批_A-1 "})
    assert sent.status_code == 201 and sent.json()["batch"] == "首批_a-1"
    first_code = staff.mail[-1][1]
    response = await client.post(INVITES, headers=staff.admin, json={**body, "batch": "b"})
    assert response.status_code == 409 and response.json()["error"]["code"] == "trial_batch_conflict"
    assert (await invite(staff, CUSTOMER)).json()["batch"] == "首批_a-1"
    assert (await register(staff, CUSTOMER, first_code)).status_code == 400
    funnel = dict(batch="首批_a-1", invited=1, pending=1, verified=0, logged_in=0, funded=0, first_order=0)
    listed = await directory("unrelated")
    assert listed["items"] == [] and listed["pending"] == 1 and listed["batches"] == [funnel]
    assert (await register(staff, CUSTOMER, staff.mail[-1][1])).status_code == 201
    assert (await directory())["batches"] == [dict(funnel, pending=0, verified=1)]
    headers = await login(staff, CUSTOMER)

    async def progress():
        res = await client.get(PROGRESS, headers=headers)
        assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
        assert CUSTOMER not in res.text and "batch" not in res.text
        return res.json()

    before = await progress()
    assert before["verified_at"] and before["login_at"]
    assert before["grant"] == "10000" and before["currency"] == "USDT"
    assert before["funded_at"] is None and before["first_order_at"] is None
    assert await progress() == before
    async with staff.factory() as db:
        assert not await db.scalar(select(Wallet.user_id))
    # Use the booking timestamp instead of a potentially earlier market tick.
    tick = staff.app.state.exchange_tape.tick
    at = (before["login_at"] // tick + 1) * tick + 1
    staff.app.state.exchange_clock = lambda: at
    results = await asyncio.gather(*(client.get("/exchange/portfolio", headers=headers) for _ in range(6)))
    assert all(r.status_code == 200 for r in results)
    async with staff.factory() as db:
        assert len((await db.scalars(select(Entry).where(Entry.kind == "GRANT"))).all()) == 1
    funded = await progress()
    assert funded["funded_at"] == at and not funded["first_order_at"]
    assert (await directory())["batches"] == [dict(funnel, pending=0, verified=1, logged_in=1, funded=1)]
    order = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02", limit_price="100",
                 post_only=True, request_id=str(uuid4()), quoted_at=staff.app.state.exchange_clock())
    orders = "/exchange/orders"
    # Wall-clock time is later than the current quote. This failed command
    # must neither advance the funnel nor mask a successful later placement.
    rejected = await client.post(orders, headers=headers, json=order)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "stale_price"
    assert await progress() == funded
    order["quoted_at"] = at - at % tick
    order["request_id"] = str(uuid4())
    results = await asyncio.gather(*(client.post(orders, headers=headers, json=order) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results if r.status_code != 200]
    assert sorted(r.json()["replayed"] for r in results) == [False, True]
    after = await progress()
    assert after["first_order_at"] == at and after["funded_at"] == funded["funded_at"]
    cancel = orders + "/" + results[0].json()["id"] + "/cancel"
    assert (await client.post(cancel, headers=headers, json={"request_id": str(uuid4())})).status_code == 200
    headers = await login(staff, CUSTOMER)
    assert await progress() == after
    listed = await directory("首批_A-1")
    assert listed["batches"] == [dict(funnel, pending=0, verified=1, logged_in=1, funded=1, first_order=1)]
    assert len(listed["items"]) == 1 and listed["items"][0]["first_order_at"] == after["first_order_at"]
    assert (await client.get(PROGRESS, headers=staff.admin)).json()["first_order_at"] is None
    assert (await client.get(INVITES, headers=headers, params={"batch": "首批_a-1"})).status_code == 403


async def test_trial_batch_reserves_capacity_globally_and_revoke_preserves_attribution(staff):
    client = staff.client
    invited = await client.post(INVITES, headers=staff.admin, json={**VERIFY, "email": CUSTOMER, "batch": "week1"})
    assert invited.status_code == 201
    revoke = INVITES + "/" + invited.json()["id"] + "/revoke"
    assert (await client.post(revoke, headers=staff.admin, json=VERIFY)).status_code == 204
    assert (await invite(staff, "next@example.com")).status_code == 201
    page = (await client.get(INVITES, headers=staff.admin, params={"batch": "week1"})).json()
    assert [row["email"] for row in page["items"]] == [CUSTOMER]
    assert page["items"][0]["status"] == "revoked"
    assert [(b["batch"], b["pending"]) for b in page["batches"]] == [("default", 1), ("week1", 0)]
    assert page["pending"] == 1 and page["registered"] == 1
    assert (await invite(staff, CUSTOMER)).status_code == 409
