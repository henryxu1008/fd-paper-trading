"""Real PostgreSQL journal projections, owner isolation, restarts and mismatch detection."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update

from fd_paper_trading.paper_exchange import accounting
from fd_paper_trading.paper_exchange.accounting import Accounting, Reconciliation, Statement, inspect_wallet
from fd_paper_trading.paper_exchange.assets import move
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.models import Balance, Entry, Holding, Trade, Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_risk import Samples
from test_paper_exchange import BASE, NOW, command, manage, order, submit, user, venue, wallet

PATH = BASE + "/accounting"


async def read(v, *, force=False, ok=True, auth=None):
    if force:
        response = await v.client.post(PATH + "/reconcile", headers=auth or v.auth)
    else:
        response = await v.client.get(PATH, headers=auth or v.auth)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["ok"] is ok, result["issues"]
    assert bool(result["issue_count"]) is not ok
    return result


async def test_owner_isolation_utc_close_and_read_only_restart(venue):
    v = venue
    other = await user(v.client)
    first = await wallet(v)
    uid = UUID(first["user"]["id"])
    for path in ("", "/days", "/entries/1"):
        assert (await v.client.get(PATH + path)).status_code == 401
    assert (await v.client.post(PATH + "/reconcile")).status_code == 401
    assert (await read(v, auth=other))["sequence"] == 0
    assert (await v.client.get(PATH + "/entries/1", headers=other)).status_code == 404
    await command(v, "/assets", operation="deposit", amount="200")
    await command(v, "/assets", operation="transfer_in", amount="60")
    await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="JPY", amount="100", quoted_at=NOW)
    # Automatic reconciliation runs without a browser and never changes balances.
    assert await v.app.state.exchange_accounting.sweep() == 1
    async with v.app.state.db.session_factory() as db:
        current = await db.get(Reconciliation, uid)
        assert current.report["ok"] and current.sequence == 4
    a, b = await asyncio.gather(read(v), read(v))
    assert a == b and len(a["days"]) == 1
    day = a["days"][0]
    assert day["day"] == datetime.fromtimestamp(NOW, UTC).date().isoformat()
    assert day["entries"] == 4 and day["first_sequence"] == 1 and day["last_sequence"] == 4
    assert day["opening"] == "0" and day["closing"] == day["change"] == "9960"
    assert day["flow"] == "200" and not day["closed"]
    assert day["snapshot"] == a["snapshot"]
    assert a["snapshot"]["currencies"] == [{"asset": "JPY", "amount": "15000"}]
    assert a["snapshot"]["funding"] == "140"
    line = (await v.client.get(PATH + "/entries/4", headers=v.auth)).json()
    assert line["kind"] == "CONVERT" and line["to_asset"] == "JPY"
    assert (await v.client.get(PATH + "/entries/4", headers=other)).status_code == 404
    v.clock.now += DAY
    await command(v, "/assets", operation="withdraw", amount="50")
    v.app.state.exchange_accounting = Accounting(v.app)
    d2, d1 = (await read(v, force=True))["days"]
    assert d2["opening"] == d1["closing"] and d1["closed"] and not d2["closed"]
    assert d2["snapshot"]["funding"] == "90" and d2["flow"] == "-50"
    page = PATH + "/days?before=" + d2["day"]
    assert (await v.client.get(page, headers=v.auth)).json()["days"] == [d1]
    assert (await v.client.get(page, headers=other)).json()["days"] == []
    async with v.app.state.db.session_factory() as db:
        assert (await inspect_wallet(db, await db.get(Wallet, uid)))["ok"]
        assert await db.scalar(select(func.count()).select_from(Statement).where(Statement.user_id == uid)) == 2
    assert (await wallet(v))["sequence"] == 5


async def test_manual_orders_plans_partial_closes_and_funding(venue):
    v = venue
    await submit(v, order())
    await submit(v, order(side="SELL", quantity="0.003", limit_price="999999"))
    await submit(v, order(quantity="1", limit_price="10", symbol="LTCUSDT"))
    plan = await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    opened = await submit(v, order(product="futures", side="SHORT", leverage=2))
    path = "/" + opened["id"]
    await submit(v, manage(amount="10"), path + "/margin")
    await submit(v, order(product="options", side="PUT", duration=60, quantity="1"))
    before = await wallet(v)
    first = await read(v)
    s = first["snapshot"]
    assert s["holdings"][0]["locked"] == "0.003"
    assert Decimal(s["reserved"]) == Decimal(before["reserved"]) > 0
    assert len(s["orders"]) == 2 and len(s["positions"]) == 2
    assert Decimal(s["margin"]) > 0 and Decimal(s["premium"]) > 0
    assert s["plans"][0]["id"] == plan["id"] and Decimal(s["copy_cash"]) > 0
    await command(v, "/copies/" + plan["id"], operation="stop")
    await submit(v, manage(quantity="0.003"), path + "/close")
    second = await read(v)
    assert not second["snapshot"]["plans"]
    assert second["snapshot"] == (await read(v, force=True))["snapshot"]
    v.clock.now = next(x for x in before["active"] if x["id"] == opened["id"])["plan"]["next_funding"]
    async with v.app.state.db.session_factory.begin() as db:
        await Exchange(db, UUID(before["user"]["id"]), v.app.state.exchange_clock).synchronize()
    after = await read(v)
    assert after["snapshot"]["premium"] == "0"
    assert after["snapshot"]["positions"][0]["quantity"] == "0.007"
    await submit(v, manage(quoted_at=v.clock.now), path + "/close")
    assert (await read(v, force=True))["snapshot"]["positions"] == []


async def test_late_partial_fill_is_booked_today_and_does_not_rewrite_yesterday(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    pending = await submit(v, order(oco=True, limit_price="95", stop_price="106", quantity="2"))
    yesterday = (await read(v))["days"][0]
    tape.publish(1, 90, depth=1)
    v.clock.now += DAY
    await tape.settle()
    current = await read(v)
    today, closed = current["days"]
    assert closed == dict(yesterday, closed=True)
    assert today["entries"] == 1 and today["snapshot"]["orders"][0]["quantity"] == "1"
    event = (await v.client.get(PATH + "/entries/3", headers=v.auth)).json()
    assert event["time"] == NOW + 1 and event["booked_at"] == v.clock.now
    await submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel")
    assert (await read(v, force=True))["snapshot"]["reserved"] == "0"


async def test_integrity_errors_link_to_source_and_do_not_repair_or_replace_verified_day(venue):
    v = venue
    await submit(v, order())
    await submit(v, order(quantity="1", limit_price="10"))
    await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="JPY", amount="100", quoted_at=NOW)
    uid = UUID((await wallet(v))["user"]["id"])
    clean = await read(v)
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Entry).where(Entry.user_id == uid, Entry.sequence == 2)
                         .values(balance=Entry.balance + 1))
        await db.execute(update(Wallet).where(Wallet.user_id == uid).values(available=Wallet.available + 2))
        await db.execute(update(Trade).where(Trade.user_id == uid, Trade.status == "PENDING")
                         .values(collateral=Trade.collateral + 3))
        await db.execute(update(Holding).where(Holding.user_id == uid).values(locked="0.001"))
        await db.execute(update(Balance).where(Balance.user_id == uid).values(amount=Balance.amount - 1))
    bad = await read(v, force=True, ok=False)
    assert bad["days"] == clean["days"]
    issues = {i["code"]: i for i in bad["issues"]}
    assert {"balance", "available", "reserved", "spot_locked", "currency"} <= issues.keys()
    assert issues["balance"]["sequence"] == 2 and issues["reserved"]["sequence"] == 3
    assert issues["currency"]["key"] == "JPY" and issues["currency"]["sequence"] == 4
    assert Decimal(issues["available"]["actual"]) - Decimal(issues["available"]["expected"]) == 2
    async with v.app.state.db.session_factory.begin() as db:
        assert (await db.get(Wallet, uid)).sequence == clean["sequence"]
        await db.execute(delete(Entry).where(Entry.user_id == uid, Entry.sequence == 3))
    broken = await read(v, force=True, ok=False)
    assert any(i["code"] == "sequence" and i["expected"] == "3" for i in broken["issues"])


async def test_reset_and_corrupt_closed_statement(venue):
    v = venue
    await command(v, "/assets", operation="deposit", amount="100")
    await command(v, "/assets", operation="transfer_in", amount="30")
    await command(v, "/assets", operation="reset", expected_sequence=3, confirm="RESET")
    a = await read(v)
    assert a["snapshot"]["funding"] == a["snapshot"]["net_flow"] == "0"
    assert a["snapshot"]["available"] == "10000"
    uid = UUID((await wallet(v))["user"]["id"])
    v.clock.now += DAY
    await read(v)
    async with v.app.state.db.session_factory.begin() as db:
        stmt = await db.scalar(select(Statement).where(Statement.user_id == uid))
        stmt.payload = {**stmt.payload, "fees": "999"}
    report = await read(v, force=True, ok=False)
    assert report["issues"][0]["code"] == "statement"
    assert report["days"][0]["fees"] == "999"
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Statement).where(Statement.user_id == uid).values(payload=[]))
    report = await read(v, force=True, ok=False)
    assert report["issues"][0]["code"] == "statement" and report["days"] == []


async def test_incremental_difference_recovers_original_sequence_and_catches_price_changes(venue):
    v = venue
    await submit(v, order())
    await submit(v, order(product="futures", side="LONG", leverage=2))
    uid = UUID((await wallet(v))["user"]["id"])
    clean = await read(v)
    await command(v, "/assets", operation="deposit", amount="10")
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Holding).where(Holding.user_id == uid).values(quantity=Holding.quantity + 1))
        await db.execute(update(Trade).where(Trade.user_id == uid, Trade.product == "futures")
                         .values(entry_price=Trade.entry_price + 1))
    report = await read(v, ok=False)
    assert report["days"] == clean["days"]
    issues = {row["code"]: row["sequence"] for row in report["issues"]}
    assert issues["spot_quantity"] == 2 and issues["entry_price"] == 3


async def test_failed_midnight_audit_does_not_seal_incomplete_data_and_allows_late_commit(venue):
    v = venue
    uid = UUID((await wallet(v))["user"]["id"])
    day0 = (await read(v))["days"][0]
    await command(v, "/assets", operation="deposit", amount="10")
    v.clock.now += DAY
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Wallet).where(Wallet.user_id == uid).values(funding=0))
    assert (await read(v, ok=False))["days"] == [day0]
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Wallet).where(Wallet.user_id == uid).values(funding=10))
    verified = (await read(v, force=True))["days"][0]
    assert verified["entries"] == 2 and verified["closed"]
    # A D0 posting committing after the first D1 audit extends the verified prefix.
    v.clock.now -= 1 + v.clock.now % DAY
    await command(v, "/assets", operation="deposit", amount="20")
    v.clock.now += 1
    result = (await read(v, force=True))["days"][0]
    assert result["day"] == day0["day"] and result["entries"] == 3 and result["flow"] == "30"


async def test_reconciliation_and_wallet_write_use_separate_consistent_snapshots(venue, monkeypatch):
    v = venue
    await wallet(v)
    reading, resume = asyncio.Event(), asyncio.Event()
    actual = accounting._actual
    attempts = []

    async def paused(session, wallet):
        attempts.append(wallet.sequence)
        reading.set()
        await resume.wait()
        return await actual(session, wallet)

    monkeypatch.setattr(accounting, "_actual", paused)
    async with asyncio.timeout(10):
        async with asyncio.TaskGroup() as group:
            review = group.create_task(read(v, force=True))
            await reading.wait()
            await command(v, "/assets", operation="deposit", amount="10")
            resume.set()
    report = review.result()
    assert attempts == [1, 2]  # Concurrent update during the FK check retries the whole transaction.
    assert report["sequence"] == 2 and report["snapshot"]["funding"] == "10"
    assert report == await read(v)


async def test_v1_completed_spot_execution_without_detail_uses_original_trade(venue):
    v = venue
    await submit(v, order())
    await submit(v, order(side="SELL", quantity="0.003"))
    uid = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Entry).where(Entry.user_id == uid).values(detail=None))
    legacy = await read(v, force=True)
    assert legacy["unverified_pnl"] == 2
    snapshot = legacy["snapshot"]
    assert snapshot["holdings"][0]["quantity"] == "0.007"


@pytest.mark.parametrize("product,field,code", [
    ("spot", "realized_pnl", "realized_pnl"),
    ("copy", "realized_pnl", "realized_pnl"),
    ("liquidation", "realized_pnl", "realized_pnl"),
    ("futures", "realized_pnl", "realized_pnl"),
    ("futures", "funding", "funding_allocated"),
    ("options", "realized_pnl", "realized_pnl"),
])
async def test_full_audit_recalculates_fill_even_when_statement_and_cash_match(venue, product, field, code):
    v = venue
    if product != "copy":  # The copy leader also needs the synthetic bar history.
        tape = Samples(v)
        tape.publish(0, 1000)
    if product == "spot":
        await submit(v, order())
        await submit(v, order(side="SELL", quantity="0.003"))
    elif product == "copy":
        plan = await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
        await command(v, "/copies/" + plan["id"], operation="stop")
    elif product == "liquidation":
        await submit(v, order(product="futures", side="LONG", leverage=10, quantity="2", margin_mode="isolated"))
        tape.publish(1, 800)
        await tape.settle()
    elif product == "futures":
        opened = await submit(v, order(product=product, side="SHORT", leverage=2))
        due = (await wallet(v))["active"][0]["plan"]["next_funding"]
        tape.publish(due - NOW, 1001)
        await tape.settle()
        await read(v)  # save a checkpoint with accrued funding
        path = "/" + opened["id"] + "/close"
        await submit(v, manage(quantity="0.003", quoted_at=due), path)
        await read(v)
        await submit(v, manage(quoted_at=due), path)
    else:
        await submit(v, order(product=product, side="CALL", duration=60, quantity="1"))
        tape.publish(60, 1020)
        await tape.settle()
    good = await read(v, force=True)
    assert good["unverified_pnl"] is None and "settlement" not in good
    async with v.app.state.db.session_factory.begin() as db:
        kinds = ["SELL", "COPY_SELL", "LIQUIDATED", "PARTIAL_CLOSE", "EXPIRED"]
        entry = (await db.scalars(select(Entry).where(Entry.kind.in_(kinds)))).one()
        original, seq = Decimal(entry.detail[field]), entry.sequence
        entry.detail = {**entry.detail, field: str(original + 1)}
    bad = await read(v, force=True, ok=False)
    assert bad["days"] == good["days"] and bad["snapshot"] == good["snapshot"]
    [issue] = bad["issues"]
    assert (issue["code"], issue["sequence"]) == (code, seq)
    assert Decimal(issue["expected"]) == original and Decimal(issue["actual"]) == original + 1


async def test_multibatch_replay_cursor_and_periodic_full_history_check(venue):
    v = venue
    uid = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory.begin() as db:
        exchange = Exchange(db, uid, v.app.state.exchange_clock)
        account, _ = await exchange._lock()
        for i in range(528):
            v.clock.now = NOW + (i // 16) * DAY
            await move(exchange, account, {"operation": "deposit", "amount": "1.25"}, v.clock.now)
    result = await read(v)
    days = result["days"]
    assert result["sequence"] == 529 and result["snapshot"]["funding"] == "660"
    assert len(days) == 31 and days[0]["entries"] == 16
    more = await v.client.get(PATH + "/days?before=" + days[-1]["day"], headers=v.auth)
    older = more.json()["days"]
    assert len(older) == 2 and older[0]["day"] < days[-1]["day"] and older[-1]["first_sequence"] == 1
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Entry).where(Entry.user_id == uid, Entry.sequence == 42).values(balance=0))
    v.clock.now += accounting.FULL_INTERVAL
    await v.app.state.exchange_accounting.report(uid, background=True)
    report = await read(v, ok=False)
    assert report["issues"][0]["sequence"] == 42 and report["issues"][0]["code"] == "balance"
