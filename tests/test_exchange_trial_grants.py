"""A manual invitation determines the one wallet grant, including replay and resets."""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update

from fd_paper_trading.paper_exchange.accounting import inspect_wallet
from fd_paper_trading.paper_exchange.models import Entry, EquityPoint, TrialChallenge, Wallet
from test_exchange_manual_invitations import issue
from test_exchange_trial import CUSTOMER, PROGRESS, configured, customer, login, register, site, staff
from test_paper_exchange import NOW, manage, order


async def enroll(v, grant):
    [invitation] = await issue(v, initial_usdt=grant)
    signup = await register(v, CUSTOMER, invitation["code"])
    assert signup.status_code == 201
    v.app.state.exchange_clock = lambda: NOW
    v.member = await login(v, CUSTOMER)
    return UUID(signup.json()["id"])


async def request(v, path, body=None):
    response = await v.client.request("GET" if body is None else "POST", "/exchange/" + path,
                                      headers=v.member, json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def test_concurrent_trial_enrollment_reset_and_incremental_audit(staff):
    uid = await enroll(staff, 7345)
    before = (await staff.client.get(PROGRESS, headers=staff.member)).json()
    assert before["grant"] == "7345" and before["funded_at"] is None
    pages = await asyncio.gather(*(request(staff, "portfolio") for _ in range(6)))
    for page in pages:
        assert page["sequence"] == 1 and page["grant"] == "7345"
        assert Decimal(page["equity"]) == Decimal(page["available"]) == 7345
        assert Decimal(page["pnl"]) == Decimal(page["net_flow"]) == 0
    admin = await staff.client.get("/exchange/portfolio", headers=staff.admin)
    assert admin.json()["grant"] == "10000" and Decimal(admin.json()["equity"]) == 10000
    assert (await request(staff, "accounting"))["ok"]
    for operation in ("deposit", "transfer_in"):
        await request(staff, "assets", dict(operation=operation, amount="50", request_id=str(uuid4())))
    funded = await request(staff, "portfolio")
    assert Decimal(funded["available"]) == 7395 and Decimal(funded["pnl"]) == 0
    await request(staff, "assets", dict(operation="reset", expected_sequence=funded["sequence"],
                                        confirm="RESET", request_id=str(uuid4())))
    reset = await request(staff, "portfolio")
    assert Decimal(reset["equity"]) == Decimal(reset["available"]) == 7345
    assert Decimal(reset["pnl"]) == Decimal(reset["net_flow"]) == 0
    for report in (await request(staff, "accounting"), await request(staff, "accounting/reconcile", {})):
        assert report["ok"] and report["snapshot"]["available"] == "7345"
    async with staff.factory() as db:
        rows = (await db.execute(select(Entry.kind, Entry.amount).where(Entry.user_id == uid)
                                 .order_by(Entry.sequence))).all()
        assert rows == [("GRANT", 7345), ("DEPOSIT", 0), ("TRANSFER_IN", 50), ("RESET", -50)]
        point = await db.get(EquityPoint, (uid, NOW // 3600))
        assert point.equity == 7345 and point.pnl == 0


async def test_trial_first_order_and_daily_drawdown_use_actual_starting_capital(staff):
    await enroll(staff, 2500)
    opened = await request(staff, "orders", order(product="futures", side="LONG", leverage=5))
    assert opened["sequence"] == 2
    await request(staff, f"orders/{opened['id']}/close", manage())
    page = await request(staff, "portfolio")
    summary = (await request(staff, "review"))["summary"]
    net = Decimal(page["equity"]) - 2500
    assert net == Decimal(page["pnl"]) == Decimal(summary["realized_pnl"]) < 0
    assert Decimal(summary["max_drawdown"]) == -net / 2500 * 100
    assert (await request(staff, "accounting"))["ok"]


async def test_trial_ledger_rejects_a_substituted_grant_or_checkpoint_baseline(staff):
    uid = await enroll(staff, 1)
    assert Decimal((await request(staff, "portfolio"))["equity"]) == 1
    assert (await request(staff, "accounting"))["ok"]
    async with staff.factory() as db:
        # A balanced but unauthorized GRANT must still fail full reconciliation.
        await db.execute(update(Entry).where(Entry.user_id == uid).values(amount=10000, balance=10000))
        await db.execute(update(Wallet).where(Wallet.user_id == uid).values(available=10000))
        audit = await inspect_wallet(db, await db.get(Wallet, uid))
        assert not audit["ok"]
        assert any(row["code"] == "balance" and row["expected"] == "1" and row["actual"] == "10000"
                   for row in audit["issues"])
        await db.rollback()
    # A previously verified snapshot must not mask a changed wallet baseline.
    async with staff.factory.begin() as db:
        await db.execute(update(Wallet).where(Wallet.user_id == uid).values(initial_usdt=10000))
    assert not (await request(staff, "accounting"))["ok"]


async def test_trial_missing_consumed_invitation_cannot_receive_default_grant(customer):
    uid = UUID(customer.uid)
    async with customer.factory.begin() as db:
        await db.execute(delete(TrialChallenge).where(TrialChallenge.user_id == uid))
    response = await customer.client.get("/exchange/portfolio", headers=customer.member)
    assert response.status_code == 401
    async with customer.factory() as db:
        assert await db.get(Wallet, uid) is None
        assert not await db.scalar(select(Entry.sequence).where(Entry.user_id == uid))
