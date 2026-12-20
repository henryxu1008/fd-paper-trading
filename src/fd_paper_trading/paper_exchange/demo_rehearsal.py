"""OKX Demo-only acceptance. Only a fresh, explicitly approved review can initiate a test order."""
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, select

from ..api.errors import APIError
from . import access, connections, demo_probe, vault_runtime as vault
from .demo_records import DemoRun, latest
from .execution import TERMINAL
from .sandbox import SandboxError

BLOCKERS = {"auth", "restricted", "clock", "spec", "stale", "limit", "permissions", "mode", "funds", "site"}


def conflict():
    return APIError("sandbox_conflict", "Refresh the original OKX Demo review", 409)


async def preview(db, state, uid, sid, symbol=None):
    """Release the interactive lock for network I/O. Issue at most one preview per owner."""
    conn = connections._connection(uid, "okx")
    # A failed refresh must also revoke the previous preview. Reserve an
    # unexecutable generation so a slower response cannot undo a newer check.
    await db.execute(delete(DemoRun).where(DemoRun.user_id == uid, DemoRun.started_at.is_(None)))
    if conn and conn.enabled:
        run = DemoRun(user_id=uid, session_id=sid, binding=conn.binding, proposal={})
        db.add(run)
    await db.commit()
    report = {"market": None, "review_id": None}
    try:
        market = await demo_probe.probe(conn.client.adapter if conn else connections.demo_adapter(uid, "okx"), symbol)
        report["market"] = market
        if not conn:
            return dict(report, stage="missing")
        await conn.client.demo_account(Decimal(market["value"]))
        if not conn.enabled:
            return dict(report, stage="disabled")
    except SandboxError as exc:
        return dict(report, stage=exc.code if exc.code in BLOCKERS else "unavailable")

    owner = await access.locked_user(db, uid)
    if not owner or not owner.is_active or not await access.valid(db, state.exchange_instance, uid, sid):
        raise APIError("unauthorized", "Session expired", 401)
    current = connections._connection(uid, "okx")
    if (not current or not current.enabled or current.binding != conn.binding
            or current.client.stream_key() != conn.client.stream_key()
            or current.client.adapter != conn.client.adapter):
        raise conflict()
    last = await latest(db, uid)
    if last and last["result"] == "pending":
        return dict(report, stage="pending")
    if not market["checked_at"] <= access.now() < market["expires_at"]:
        return dict(report, stage="stale")
    run = await db.get(DemoRun, (uid, run.request_id), populate_existing=True)
    if not run or run.started_at is not None:
        raise conflict()
    run.proposal = {**market, "account_version": conn.client.stream_key()}
    await db.commit()
    return dict(report, stage="ready", review_id=run.request_id)


async def _settle(orders, request_id):
    # A cancellation ACK is never a terminal receipt. Query first, even after
    # a crash or a lost placement response. Never call place from recovery.
    row = await orders.lookup(str(request_id))
    if row["status"] in ("open", "partial"):
        row = await orders.cancel(request_id)
        if row["status"] not in TERMINAL:
            await orders.lookup(str(request_id))


async def _result(db, uid, request_id):
    run = await db.get(DemoRun, (uid, request_id), populate_existing=True)
    order = await db.get(connections.SandboxOrder, (uid, request_id), populate_existing=True)
    return run.public(order)


async def execute(db, uid, sid, request_id, *, resume):
    """Caller has verified the password and holds the owner lock."""
    run = await db.get(DemoRun, (uid, request_id))
    if not run:
        raise conflict()
    if run.started_at is not None and (not resume or run.finished_at is not None):
        return await _result(db, uid, request_id)
    orders = connections.SandboxOrders(db, uid, "okx")
    if not resume:
        if (not run.proposal or run.invalidated or run.session_id != sid
                or not run.proposal["checked_at"] <= access.now() < run.proposal["expires_at"]
                or Decimal(run.proposal["value"]) > demo_probe.MAX_USDT):
            raise conflict()
        previous = await latest(db, uid)
        if previous and (previous["result"] == "pending" or previous["started_at"] >= access.now()):
            raise conflict()
        placed = await orders.rehearse(run)
        if placed["status"] in TERMINAL:
            return await _result(db, uid, request_id)
    elif not run.started_at:
        raise conflict()
    try:
        await _settle(orders, request_id)
    except APIError as exc:
        if exc.code not in ("sandbox_busy", "sandbox_not_found", "sandbox_unavailable", "sandbox_terminal"):
            raise
        # Keep the original ID available to the browser and the recovery worker.
        await db.rollback()
    return await _result(db, uid, request_id)


async def recover(state):
    """A restart can finish the authorized cancellation, never initiate a placement."""
    count = failed = 0
    for uid in vault.demo_owners("okx"):
        processed, errors = await _recover_owner(state, uid)
        count += processed
        failed += errors
    return count, failed


async def _recover_owner(state, uid: UUID):
    async with state.db.session_factory() as db:
        now = access.now()
        run = await db.scalar(select(DemoRun).where(
            DemoRun.user_id == uid, DemoRun.started_at.is_not(None), DemoRun.finished_at.is_(None),
            DemoRun.retry_at <= now,
        ).with_for_update(skip_locked=True))
        if not run or not state.exchange_runtime.leader:
            return 0, 0
        request_id, binding = run.request_id, run.binding
        run.retry_at = now + (60 if now - run.started_at < 3600 else 900)
        await db.commit()
        conn = connections._connection(uid, "okx")
        if not conn or conn.binding != binding:
            return 1, 1
        try:
            await _settle(connections.SandboxOrders(db, uid, "okx"), request_id)
            result = await _result(db, uid, request_id)
            return 1, int(result["result"] == "pending")
        except APIError:
            return 1, 1
