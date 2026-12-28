"""Synthetic scheduler pressure, crossing and per-cycle diagnostics."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import event, text

from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import runtime, settlement_due, sweeper
from fd_paper_trading.paper_exchange.models import Trade
from test_paper_exchange import BASE, BTC, DAY, NOW, order, price_at, quote_at, submit, venue, wallet


async def test_passive_scan_avoids_wallet_locks_but_keeps_the_minute_checkpoint(venue):
    state = venue.app.state
    trade = await submit(venue, order(quantity="0.02", limit_price="100", post_only=True))
    calls = []

    def record(_conn, _cursor, sql, *args):
        calls.append(sql)

    engine = state.db.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        venue.clock.advance(58)
        assert await state.exchange_sweeper.sweep() == (0, 0)
        assert len(calls) == 3
        assert not any("exchange_wallets" in sql or "FOR UPDATE" in sql for sql in calls)
        venue.clock.advance(2)
        assert await state.exchange_sweeper.sweep() == (1, 0)
        assert sum("exchange_wallets" in sql and "FOR UPDATE" in sql for sql in calls) == 1
    finally:
        event.remove(engine, "before_cursor_execute", record)
    async with state.db.session_factory() as db:
        placed = await db.get(Trade, UUID(trade["id"]))
        assert placed.checked_at == NOW + 60 and placed.status == "PENDING"


async def test_crossing_and_retreat_before_sweep_runs_still_fills_once(venue):
    state = venue.app.state
    # The trigger is over before the scheduler starts. Both workers see the
    # same owner and must settle through the normal wallet lock and cursor.
    assert quote_at(BTC, NOW).ask > quote_at(BTC, NOW + 46).ask < quote_at(BTC, NOW + 58).ask
    await submit(venue, order(quantity="0.02", limit_price="100", post_only=True))
    held = await submit(venue, order(limit_price=str(quote_at(BTC, NOW + 46).ask), quantity="0.001"))
    venue.clock.advance(58)
    sweeps = await asyncio.gather(state.exchange_sweeper.sweep(), state.exchange_sweeper.sweep())
    assert (1, 0) in sweeps and not any(failed for _, failed in sweeps)
    async with state.db.session_factory() as db:
        assert (await db.get(Trade, UUID(held["id"]))).status == "FILLED"
    account = await wallet(venue)
    assert account["sequence"] == 4
    assert len(account["active"]) == 1 and account["active"][0]["id"] != held["id"]
    buy, = (x for x in account["history"]["entries"] if x["kind"] == "BUY")
    assert buy["time"] == NOW + 46


async def test_passive_order_does_not_suppress_an_alert_for_the_same_owner(venue):
    state = venue.app.state
    await submit(venue, order(quantity="0.02", limit_price="100"))
    target = price_at(BTC, NOW + 46)
    alert = dict(symbol=BTC.symbol, direction="below", target=str(target))
    response = await venue.client.post(BASE + "/alerts", headers=venue.auth, json=alert)
    response.raise_for_status()
    venue.clock.advance(58)
    assert await state.exchange_sweeper.sweep() == (1, 0)
    assert await state.exchange_sweeper.sweep() == (0, 0)


@pytest.mark.parametrize("plan", [
    {"next_at": NOW + 5}, {"stop_price": "55000"}, {"oco": True}, {"trail_pct": "5"},
    {"exit": "TRIGGER"}, {"time_in_force": "GTD"}, {"future_policy": True}, ["corrupt"], [],
])
def test_only_supported_passive_orders_can_be_eliminated(plan):
    row = SimpleNamespace(product="spot", status="PENDING", symbol=BTC.symbol, side="BUY",
                          limit_price=Decimal(100), checked_at=NOW, plan=plan)
    assert settlement_due.needs_tick(row, NOW + 2)
    row.plan = {"queue": True, "queue_ahead": "0"}
    assert not settlement_due.needs_tick(row, NOW + 2)
    assert settlement_due.needs_tick(row, NOW - 2)
    row.symbol = "BAD"
    assert settlement_due.needs_tick(row, NOW + 2)


async def test_unsupported_tapes_and_event_failures_always_reach_wallet_boundary(venue, monkeypatch):
    state = venue.app.state
    await submit(venue, order(quantity="0.02", limit_price="100"))
    venue.clock.advance(2)
    uid = UUID((await wallet(venue))["user"]["id"])
    async with state.db.session_factory() as db:
        pending = set()
        await sweeper._trade_owners(db, object(), NOW + 2, pending)
        assert pending == {uid}
    with monkeypatch.context() as patch:
        patch.setattr(settlement_due, "synthetic_event", lambda *args: 1 / 0)
        patch.setattr(sweeper.Exchange, "synchronize", AsyncMock(side_effect=RuntimeError("fixture")))
        assert await state.exchange_sweeper.sweep() == (1, 1)
    assert await state.exchange_sweeper.sweep() == (0, 0)


async def test_midnight_checkpoint_retries_after_rate_limit_without_moving_cursor(venue, monkeypatch):
    state = venue.app.state
    before = NOW - NOW % DAY + DAY - 28
    venue.clock.now = before
    trade = await submit(venue, order(quantity="0.02", limit_price="100", quoted_at=before))
    venue.clock.advance(58)
    assert await state.exchange_sweeper.sweep() == (0, 0)
    venue.clock.advance(2)
    with monkeypatch.context() as patch:
        error = APIError("rate_limited", "fixture", 429)
        patch.setattr(sweeper.Exchange, "synchronize", AsyncMock(side_effect=error))
        assert await state.exchange_sweeper.sweep() == (1, 1)
    async with state.db.session_factory() as db:
        assert (await db.get(Trade, UUID(trade["id"]))).checked_at == before
    venue.clock.advance(2)
    assert await state.exchange_sweeper.sweep() == (1, 0)
    async with state.db.session_factory() as db:
        assert (await db.get(Trade, UUID(trade["id"]))).checked_at == before + 62


async def test_streamed_discovery_keeps_the_crossing_after_a_full_page_of_passive_orders(venue):
    state = venue.app.state
    async with state.db.session_factory.begin() as db:
        await db.execute(text("""
            WITH people AS (
                INSERT INTO users(id,email,password_hash,is_active,is_admin,created_at)
                SELECT gen_random_uuid(), n::text || '@fixture.invalid', 'fixture', true, false, now()
                FROM generate_series(1,256) n RETURNING id
            ), wallets AS (
                INSERT INTO exchange_wallets(user_id,available,sequence)
                SELECT id,10000,1 FROM people RETURNING user_id
            )
            INSERT INTO exchange_trades(id,user_id,symbol,product,side,status,quantity,limit_price,
                                        collateral,fee,created_at,checked_at,plan)
            SELECT gen_random_uuid(),user_id,'BTCUSDT','spot','BUY','PENDING',0.02,100,2,0,:at,:at,'{}'::jsonb
            FROM wallets
        """), {"at": NOW})
    held = await submit(venue, order(limit_price=str(quote_at(BTC, NOW + 46).ask), quantity="0.001"))
    venue.clock.advance(58)
    assert await state.exchange_sweeper.sweep() == (1, 0)
    async with state.db.session_factory() as db:
        assert (await db.get(Trade, UUID(held["id"]))).status != "PENDING"


async def test_scheduler_exposes_longest_gap_and_overruns_without_changing_skip_counts(venue, monkeypatch):
    worker = venue.app.state.exchange_runtime
    cycle = worker.cycles["settlement"]
    monkeypatch.setattr(worker, "scheduler", SimpleNamespace(running=True))
    monkeypatch.setattr(worker, "_claim", AsyncMock())
    monkeypatch.setattr(worker, "_invoke", AsyncMock(side_effect=[(0, 0), (1, 1), (0, 0)]))
    # A slow first job followed by an isolated failure and a healthy run.
    times = iter([0, 2.5, 4, 4.5, 6, 6.25])
    monkeypatch.setattr(runtime, "monotonic", lambda: next(times))
    worker.started = NOW
    for _ in range(3):
        await worker.run("settlement")
    worker._skip(SimpleNamespace(job_id="settlement"))
    assert (cycle.skipped, cycle.failed, cycle.failures, cycle.overruns, cycle.runs) == (1, 0, 1, 1, 3)
    summary = worker.snapshot()["jobs"]["settlement"]
    assert (summary["duration_ms"], summary["max_duration_ms"], summary["max_start_gap_ms"]) == (250, 2500, 4000)
