"""Order endpoints: place, cancel, and query orders under /api/v1/orders."""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...execution import OrderRejected, PaperExecutionService
from ...live.gate import LiveGateError, assert_live_allowed
from ...persistence.models import Account, Order, User
from ...persistence.repositories import (
    AccountRepository,
    FillRepository,
    OrderRepository,
)
from ..errors import APIError
from ..schemas import FillOut, OrderCreate, OrderModify, OrderOut

router = APIRouter(tags=["orders"])


def _execution_service(request: Request) -> PaperExecutionService:
    return request.app.state.execution_service


async def _paper_order(session: AsyncSession, order_id: uuid.UUID, user_id: uuid.UUID) -> Order:
    order = await OrderRepository(session).get_for_user(order_id, user_id)
    if order is None:
        raise APIError("not_found", "Order not found", 404)
    if not order.is_paper:
        raise APIError("paper_only", "Manage this order at its venue and verify the result", 400)
    return order


async def _broadcast_order(request: Request, user_id: uuid.UUID, order) -> None:
    """Push an ``order`` event (carrying fills) to the owning user over /ws.

    v1 fills are applied synchronously inside ``place_order``, so broadcasting
    the final order after the transaction commits delivers both status and fill
    information. No-op when the realtime manager is absent (e.g. tests).
    """
    manager = getattr(request.app.state, "realtime", None)
    if manager is None:
        return
    payload = OrderOut.model_validate(order).model_dump(mode="json")
    await manager.broadcast_to_user(user_id, {"type": "order", "order": payload})


@router.post("/orders", response_model=OrderOut, status_code=202)
async def place_order(
    payload: OrderCreate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    exec_service: PaperExecutionService = Depends(_execution_service),
) -> OrderOut:
    # FOR UPDATE serializes concurrent orders on the same account (the ledger
    # read-modify-writes cash/positions); no eager loads needed here.
    account = await AccountRepository(session).get_for_user(
        payload.account_id, user.id, for_update=True, eager=False
    )
    if account is None:
        raise APIError("not_found", "Account not found", 404)
    if request.app.state.paper_only and payload.execution_mode != "paper":
        raise APIError("paper_only", "Only simulated orders are available", 400)
    if payload.execution_mode == "live":
        settings = getattr(request.app.state, "settings", None)
        if getattr(settings, "live_kill_switch", False):
            raise APIError(
                "live_kill_switched",
                "Global live kill-switch is engaged",
                400,
            )
        try:
            assert_live_allowed(account)
        except LiveGateError as exc:
            raise APIError(exc.code, str(exc), 400) from exc
        # The gate passed, but this deployment has no live runtime installed.
        # Say so instead of silently treating the order as paper.
        raise APIError(
            "live_runtime_unavailable",
            "Live execution runtime is not installed in this deployment",
            400,
        )
    try:
        order, created = await exec_service.submit_order(
            session,
            account,
            payload.symbol,
            payload.side,
            payload.order_type,
            payload.quantity,
            payload.limit_price,
            payload.client_order_id,
            stop_price=payload.stop_price,
            execution_mode=payload.execution_mode,
        )
    except OrderRejected as exc:
        status_code = {"rate_limited": 429, "idempotency_conflict": 409}.get(exc.code, 400)
        raise APIError(exc.code, exc.message, status_code) from exc
    await session.commit()
    if not created:
        # The lookup already loaded the fills. A retry has no new market
        # observation that would justify evaluating other orders again.
        return order
    # Re-fetch so fills are eager-loaded for the response (fills were added via
    # FK after the order was created, so the in-memory collection is not populated).
    order_id = order.id
    session.expire(order)
    order = await OrderRepository(session).get_for_user(order_id, user.id)
    assert order is not None
    # A new quote just arrived for this symbol: evaluate this account's resting
    # stops against it (design: 触发评估挂在"新报价到达"时点). Runs after commit
    # so any fills it produces commit in their own transaction.
    # expire_on_commit=False leaves the account object holding the pre-commit
    # cash; re-read it under the same row lock the sweeper uses so a fill
    # committed by another request between the two transactions is not lost.
    account = await session.get(
        Account, account.id, with_for_update=True, populate_existing=True
    )
    try:
        await exec_service.evaluate_open_stops(session, account, symbol=payload.symbol)
        await session.commit()
    except OrderRejected:
        await session.rollback()
    await _broadcast_order(request, user.id, order)
    return order


@router.delete("/orders/{order_id}", response_model=OrderOut)
async def cancel_order(
    order_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    exec_service: PaperExecutionService = Depends(_execution_service),
) -> OrderOut:
    order = await _paper_order(session, order_id, user.id)
    try:
        await exec_service.cancel_order(session, order)
    except OrderRejected as exc:
        raise APIError(exc.code, exc.message, 400) from exc
    await session.commit()
    await _broadcast_order(request, user.id, order)
    return order


@router.patch("/orders/{order_id}", response_model=OrderOut)
async def modify_order(
    order_id: uuid.UUID,
    payload: OrderModify,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    exec_service: PaperExecutionService = Depends(_execution_service),
) -> OrderOut:
    """Amend a resting order by cancel-and-replace (atomic; see service).

    The response carries ``replaces_order_id`` = the amended order's id, so the
    caller can follow the chain. History is intact: the original stays queryable
    in ``CANCELLED`` state.
    """
    order = await _paper_order(session, order_id, user.id)
    # An omitted execution_mode defaults to "paper" in the request. Preserve
    # the original execution path on replacement, including paper_live.
    original_mode = order.execution_mode or "paper"
    if "execution_mode" in payload.model_fields_set and payload.execution_mode != original_mode:
        raise APIError("execution_mode_conflict", "An amendment cannot change execution mode", 400)
    if request.app.state.paper_only and original_mode != "paper":
        raise APIError("paper_only", "Only simulated orders are available", 400)
    account = await AccountRepository(session).get_for_user(
        order.account_id, user.id, for_update=True, eager=False
    )
    if account is None:
        raise APIError("not_found", "Account not found", 404)
    try:
        new_order, created = await exec_service.submit_replacement(
            session,
            account,
            order,
            quantity=payload.quantity,
            limit_price=payload.limit_price,
            stop_price=payload.stop_price,
            client_order_id=payload.client_order_id,
        )
    except OrderRejected as exc:
        if exc.code == "rate_limited":
            status_code = 429
        elif exc.code in ("not_modifiable", "idempotency_conflict"):
            status_code = 409
        else:
            status_code = 400
        raise APIError(exc.code, exc.message, status_code) from exc
    new_id = new_order.id
    await session.commit()
    if not created:
        return new_order
    # Serialize the persisted precision and timestamps on the first response
    # as well as on retries (this session uses expire_on_commit=False).
    session.expire(new_order)
    old = await OrderRepository(session).get_for_user(order_id, user.id)
    refreshed = await OrderRepository(session).get_for_user(new_id, user.id)
    if old is not None:
        await _broadcast_order(request, user.id, old)
    assert refreshed is not None
    await _broadcast_order(request, user.id, refreshed)
    return refreshed


@router.get("/orders/{order_id}", response_model=OrderOut)
async def get_order(
    order_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> OrderOut:
    order = await OrderRepository(session).get_for_user(order_id, user.id)
    if order is None:
        raise APIError("not_found", "Order not found", 404)
    return order


@router.get("/accounts/{account_id}/fills", response_model=list[FillOut])
async def list_account_fills(
    account_id: uuid.UUID,
    limit: int = 100,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[FillOut]:
    """账户级成交流水（按时间倒序）。

    为什么单开一条：`GET /orders/{id}` 里已经带 `fills`，但那是**逐单**视角——
    答不了"这个账户这两天到底成交了什么、每笔什么价位"。`FillRepository.list_for_account`
    早就写好了，却一直没有调用方；这条把它接上，而不是另写一份查询。

    账户归属在仓储的 SQL 里判（`Account.user_id = :user_id`）：别人的账户 id
    在此处得到的是空列表，而不是 403——**不确认存在性**，与 orders 的 404 口径
    有意不同（此处不构成按 id 探测他人账户的信号）。
    """
    if limit < 1 or limit > 1000:
        raise APIError("invalid_limit", "limit must be between 1 and 1000", 400)
    rows = await FillRepository(session).list_for_account(account_id, user.id)
    return [FillOut.model_validate(f) for f in rows[:limit]]


@router.delete("/accounts/{account_id}/orders", response_model=list[OrderOut])
async def cancel_account_orders(
    account_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    exec_service: PaperExecutionService = Depends(_execution_service),
) -> list[OrderOut]:
    """Cancel non-terminal paper orders on the caller's own account.

    Owner-scoped like the fills listing: another user's account id yields an
    empty list, not a 403. Idempotent — a second call finds nothing active.
    """
    account = await AccountRepository(session).get_for_user(
        account_id, user.id, for_update=True, eager=False
    )
    if account is None:
        return []
    active = await OrderRepository(session).list_active_for_account(account_id, user.id)
    cancelled_ids: list[uuid.UUID] = []
    for order in active:
        if not order.is_paper:
            continue
        try:
            await exec_service.cancel_order(session, order)
            cancelled_ids.append(order.id)
        except OrderRejected:
            continue
    await session.commit()
    out: list[OrderOut] = []
    for oid in cancelled_ids:
        refreshed = await OrderRepository(session).get_for_user(oid, user.id)
        if refreshed is not None:
            await _broadcast_order(request, user.id, refreshed)
            out.append(OrderOut.model_validate(refreshed))
    return out
