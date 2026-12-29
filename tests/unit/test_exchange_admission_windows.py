"""Backpressure is per operation, but all commands still use one bounded pool."""
import asyncio
from types import SimpleNamespace

import pytest

from fd_paper_trading.paper_exchange.workspace import WorkspaceLimits


async def _wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0)


async def test_queued_writes_leave_room_for_cancels_and_reads_without_more_db_slots():
    limits = WorkspaceLimits(pool_size=30)
    order = []
    peak = 0

    async def request(operation, i):
        nonlocal peak
        async with limits.trading(operation=operation):
            peak = max(peak, limits.placements.borrowed_tokens)
            order.append((operation, i))
            await asyncio.sleep(0)

    with limits.with_readers():
        slots = limits.placements
        count = slots.total_tokens
        holders = [object() for _ in range(count)]
        for token in holders:
            slots.acquire_on_behalf_of_nowait(token)
        tasks = [asyncio.create_task(request("order", i)) for i in range(count * 9)]
        await _wait_for(lambda: limits.queued_placements == len(tasks))
        await _wait_for(lambda: slots.statistics().tasks_waiting == 6 * count)
        tail = [asyncio.create_task(request(op, 0)) for op in ("cancel", "portfolio")]
        await _wait_for(lambda: slots.statistics().tasks_waiting == 6 * count + len(tail))
        # Cancel waiters in the shared FIFO and in its outer window.
        for task in (tasks[0], tasks[-1]):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not order
        for token in holders:
            slots.release_on_behalf_of(token)
        await asyncio.gather(*tasks[1:-1], *tail)
        assert [i for op, i in order if op == "order"] == list(range(1, len(tasks) - 1))
        for op in ("cancel", "portfolio"):
            assert order.index((op, 0)) < 7 * count
        assert peak <= count and not slots.borrowed_tokens and not limits.queued_placements
        assert all(not limiter.borrowed_tokens for limiter in limits._windows.values())
    assert limits._windows is None and limits.placements.total_tokens == 18


async def test_no_reserved_idle_capacity_or_leaks_after_error():
    limits = WorkspaceLimits(pool_size=30)
    entered = 0
    release = asyncio.Event()

    async def reader():
        nonlocal entered
        async with limits.trading(operation="portfolio"):
            entered += 1
            await release.wait()
            raise ValueError("failed read")

    with limits.with_readers():
        tasks = [asyncio.create_task(reader()) for _ in range(40)]
        await _wait_for(lambda: entered == limits.placements.total_tokens)
        assert limits.placements.available_tokens == 0
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(error, ValueError) for error in results)
        assert not limits.placements.borrowed_tokens
        assert not limits._windows["portfolio"].borrowed_tokens


@pytest.mark.parametrize("busy", [False, True])
async def test_public_refresh_defers_only_after_first_frame_and_rechecks_leadership(monkeypatch, busy):
    from fd_paper_trading.api.routes import paper_exchange

    delays, sent = [], []
    runtime = SimpleNamespace(scheduler=True, leader=True)

    async def delay(seconds):
        delays.append(seconds)
        runtime.leader = False

    async def snapshot(*args):
        return SimpleNamespace(public_text="frame")

    async def receive():
        if len(sent) == 1:
            raise TimeoutError
        return {"type": "websocket.disconnect"}

    async def record(value=None, *, code=None):
        sent.append(code or value)

    state = SimpleNamespace(exchange_runtime=runtime, exchange_clock=lambda: 0,
                            exchange_feed=SimpleNamespace(market_snapshot=snapshot),
                            workspace_limits=SimpleNamespace(public_intervals=iter([1]), queued_placements=int(busy)))
    socket = SimpleNamespace(app=SimpleNamespace(state=state), send_text=record, close=record, receive=receive)
    monkeypatch.setattr(paper_exchange.asyncio, "sleep", delay)
    await paper_exchange._frames(socket, "BTCUSDT", "1m", {})
    assert sent == (["frame", 1013] if busy else ["frame", "frame"])
    assert delays == ([.2] if busy else [])
