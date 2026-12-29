"""One bounded local trading session. Release database resources before sending HTTP bytes."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
from typing import Literal

from fastapi import Request

from ...auth.dependencies import RequestIdentity, invalid_credentials, resolve_user
from ...paper_exchange import access
from ...paper_exchange.service import Exchange
from ..errors import APIError


def require_primary(state):
    runtime = state.exchange_runtime
    if runtime.retired or (runtime.scheduler and not runtime.leader):
        raise APIError("unavailable", "Scheduler unavailable", 503)


async def _principal(request, session, reading):
    state = request.app.state
    # Paced traffic often has only one active writer. Reuse the same
    # authorization + wallet lock projection as bursts on an elected API.
    if state.exchange_runtime.leader or state.workspace_limits.placements.borrowed_tokens > 1:
        proof = RequestIdentity(request)
        identity = proof.identity
        if identity:
            result = await access.trading_owner(session, state.exchange_instance, *identity, reading=reading)
            if not result or not proof.valid(request):
                raise invalid_credentials()
            request.state.exchange_session_id = identity[1]
            return result
    return await resolve_user(request, session, identity_only=not reading), None


@asynccontextmanager
async def _command_session(state):
    session = state.db.session_factory()
    try:
        bus = getattr(state, "replication", None)
        session.info["stage_spot_owner"] = bus.stage_spot_owner if bus is not None else None
        yield session
    finally:
        # A committed session has already returned its connection. Avoid
        # queuing a new close task behind the rest of a burst in that case.
        # Preserve shielded rollback for all pending transactions.
        if session.in_transaction():
            await asyncio.shield(session.close())
        else:
            await session.close()


@asynccontextmanager
async def trading_session(request: Request, operation: Literal["order", "cancel", "portfolio", "replace"]):
    state = request.app.state
    phase = state.telemetry.phase
    reading = operation == "portfolio"
    placing = operation == "order"
    timed = operation != "replace"
    wait = phase(f"{operation}.admission") if timed else None
    async with state.workspace_limits.trading(operation=operation, phase=wait):
        async with _command_session(state) as session:
            with phase(f"{operation}.auth") if timed else nullcontext():
                user, locked = await _principal(request, session, reading)
                require_primary(state)
                if not reading:
                    access.check_order_quota(state, user.id)
            exchange = Exchange(session, user.id, state.exchange_clock, state.exchange_tape,
                                phase=phase if placing else nullcontext, locked=None if reading else locked)
            with phase(f"{operation}.execute") if timed and not placing else nullcontext():
                yield exchange, user, locked if reading else None
