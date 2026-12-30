"""Round-trip budgets and concurrency invariants for paper order preparation."""

import asyncio
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event, select, text, update

from fd_paper_trading.paper_exchange.access import Login
from fd_paper_trading.paper_exchange.discipline import Discipline
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.paper_exchange.tape import SYNTHETIC, _synthetic_depth
from fd_paper_trading.paper_exchange.telemetry import ORDER_PHASES, observe_order_phases
from test_exchange_risk import Samples
from test_paper_exchange import BASE, BTC, NOW, order, submit, user, venue, wallet


@contextmanager
def statements(v):
    observed = []
    engine = v.app.state.db.engine.sync_engine

    def count(conn, cursor, statement, parameters, context, executemany):
        observed.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        yield observed
    finally:
        event.remove(engine, "before_cursor_execute", count)


@pytest.mark.parametrize("resting", [True, False])
async def test_spot_statement_budget_and_single_write_per_new_trade(venue, resting, monkeypatch):
    v = venue
    v.clock.freeze_access(monkeypatch)
    await wallet(v)
    payload = order(quantity="0.02", limit_price="100", post_only=True) if resting else order(quantity="0.001")
    timings = {}
    with observe_order_phases(timings.__setitem__), statements(v) as first:
        receipt = await submit(v, payload)
    assert tuple(timings) == ORDER_PHASES
    assert all(duration >= 0 for duration in timings.values())
    timings.clear()
    with observe_order_phases(timings.__setitem__), statements(v) as replay:
        assert await submit(v, payload) == dict(receipt, replayed=True)
    retries = v.app.state.order_reads
    assert not timings and retries.recovered == retries.batches == 1
    assert all(sql.startswith(("WITH", "SELECT")) for sql in replay)
    retries.recent.clear()  # another process, TTL expiry or an evicted hint
    with observe_order_phases(timings.__setitem__), statements(v) as cold:
        assert await submit(v, payload) == dict(receipt, replayed=True)
    assert len(cold) <= 3
    assert tuple(timings) == ("order.admission", "order.auth", "order.wallet", "order.prepare", "order.commit")
    assert receipt["event"] == ("HOLD" if resting else "BUY")
    assert len(first) <= (6 if resting else 8)
    assert len(replay) == 2
    assert "FOR SHARE SKIP LOCKED" in replay[0]
    assert "UNION ALL" in replay[1] and "exchange_trades" in replay[1] and "exchange_entries" in replay[1]
    assert "exchange_sessions" in first[0] and "user_groups" in first[0]
    assert "users.password_hash" not in first[0] and "users.email" not in first[0]
    assert sum(s.startswith("INSERT INTO exchange_trades") for s in first) == 1
    assert not any(s.startswith("UPDATE exchange_trades") for s in first)
    assert (await wallet(v))["sequence"] == 2


async def test_new_wallet_uses_returned_row_without_a_second_locking_query(venue):
    with statements(venue) as queries:
        receipt = await submit(venue, order(quantity="0.001"))
    assert receipt["sequence"] == 2
    locks = [q for q in queries if "FROM exchange_wallets" in q and "FOR UPDATE" in q]
    assert len(locks) == 1
    assert any(q.startswith("INSERT INTO exchange_wallets") and "RETURNING" in q for q in queries)
    assert (await wallet(venue))["sequence"] == 2


@pytest.mark.parametrize("enrolled", [False, True])
async def test_trial_closure_while_authorized_order_waits_cannot_post_a_grant_or_trade(venue, enrolled):
    from fd_paper_trading.paper_exchange.models import Entry, TrialChallenge, Wallet
    from fd_paper_trading.persistence.models import User

    factory = venue.app.state.db.session_factory
    factory.configure(info={"trial": True})
    # This fixture starts with a personal account. Give it the same enrollment
    # fact a real trial registration commits before the first wallet lock.
    async with factory.begin() as db:
        uid = await db.scalar(select(Login.user_id))
        email = await db.scalar(select(User.email).where(User.id == uid))
        db.add(TrialChallenge(user_id=uid, email=email, purpose="invite", digest="a" * 64,
                              created_at=NOW - 2, consumed_at=NOW - 1, expires_at=NOW + 1))
    if enrolled:
        await wallet(venue)
    async with factory() as db:
        await db.scalar(select(User.id).where(User.id == uid).with_for_update())
        await db.scalar(select(Wallet).where(Wallet.user_id == uid).with_for_update())
        await db.execute(update(User).where(User.id == uid).values(is_active=False))
        # Admission can still see the old account. Wait for either the
        # existing wallet lock or the first-enrollment user FK lock.
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            pending = tasks.create_task(submit(venue, order(), status=401))
            blocked = text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                           "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
            while not await db.scalar(blocked):
                await asyncio.sleep(.01)
            await db.commit()
        assert pending.result()["error"]["code"] == "invalid_credentials"
        assert await db.scalar(select(Wallet.sequence).where(Wallet.user_id == uid)) == (1 if enrolled else None)
        events = await db.scalars(select(Entry.kind).where(Entry.user_id == uid))
        assert events.all() == (["GRANT"] if enrolled else [])


def test_synthetic_depth_reuses_tick_but_does_not_share_mutable_books():
    first = SYNTHETIC.frame("BTCUSDT", NOW)
    hits = _synthetic_depth.cache_info().hits
    same = SYNTHETIC.frame("BTCUSDT", NOW + 1)
    assert _synthetic_depth.cache_info().hits == hits + 1
    assert same == first
    first.book["asks"][0]["quantity"] = 0
    first.book["bids"].clear()
    assert same.book["asks"][0]["quantity"] > 0 and same.book["bids"]
    assert same == SYNTHETIC.frame("BTCUSDT", NOW)
    assert same.depth_at != SYNTHETIC.frame("BTCUSDT", NOW + 2).depth_at


async def test_order_auth_does_not_cache_grants_or_touch_expired_sessions(venue, monkeypatch):
    v = venue
    clock = v.clock.freeze_access(monkeypatch)
    uid = UUID((await wallet(v))["user"]["id"])
    payload = order(quantity="0.001")
    await submit(v, payload)
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(Login).where(Login.user_id == uid).values(expires_at=clock.now + 1))
    clock.advance(1)
    timings = {}
    with observe_order_phases(timings.__setitem__), statements(v) as denied:
        await submit(v, payload, status=401)
    assert not timings and v.app.state.order_reads.recovered == 0
    assert len(denied) == 1 and denied[0].startswith("WITH") and "exchange_sessions" in denied[0]
    v.app.state.order_reads.recent.clear()
    with observe_order_phases(timings.__setitem__), statements(v) as expired:
        await submit(v, payload, status=401)
    assert list(timings) == ["order.admission", "order.auth"]
    assert len(expired) == 1 and expired[0].startswith("SELECT")


async def _waiting(limiter, count):
    async with asyncio.timeout(5):
        while limiter.statistics().tasks_waiting != count:
            await asyncio.sleep(.01)


@pytest.mark.parametrize("operation", ["place", "cancel", "portfolio"])
async def test_slow_http_receiver_does_not_hold_a_trading_permit(venue, operation):
    started, release = asyncio.Event(), asyncio.Event()
    slots = venue.app.state.workspace_limits.placements
    slots.total_tokens = 1

    async def delayed(scope, receive, send):
        async def hold(message):
            if message["type"] == "http.response.start":
                started.set()
                await release.wait()
            await send(message)
        await venue.app(scope, receive, hold)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=delayed), base_url="http://test") as client:
        slow = SimpleNamespace(client=client, auth=venue.auth)
        if operation == "cancel":
            hold = await submit(venue, order(limit_price="100", quantity="0.02"))
            request = submit(slow, {"request_id": order()["request_id"]}, f"/{hold['id']}/cancel")
            sequence = 3
        elif operation == "portfolio":
            request, sequence = wallet(slow), 1
        else:
            request, sequence = submit(slow, order()), 2
        async with asyncio.timeout(8), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(request)
            try:
                await started.wait()
                assert not slots.borrowed_tokens and not first.done()
                assert (await submit(venue, order()))["sequence"] == sequence + 1
            finally:
                release.set()
        assert first.result()["sequence"] == sequence


async def test_retry_batch_isolates_owners_and_preserves_command_policy(venue, monkeypatch):
    v, state = venue, venue.app.state
    v.clock.freeze_access(monkeypatch)
    other = await user(v.client)
    payload = order()
    original = await submit(v, payload)
    unrelated = await submit(v, payload, auth=other)
    assert unrelated["id"] != original["id"] and not unrelated["replayed"]
    # A shared request ID must not evict the other owner's retry hint.
    async with state.workspace_limits.placements, asyncio.timeout(5):
        assert await submit(v, payload) == dict(original, replayed=True)
        assert await submit(v, payload, auth=other) == dict(unrelated, replayed=True)
        assert state.order_reads.recovered == 2
    second = order()
    await submit(v, second, auth=other)
    uid = UUID((await wallet(v, other))["user"]["id"])
    async with state.db.session_factory.begin() as db:
        await db.execute(update(Login).where(Login.user_id == uid).values(expires_at=1))

    # An independent read can finish while every write permit is occupied.
    slots = state.workspace_limits.placements
    slots.total_tokens = 1
    async with slots, asyncio.timeout(5):
        ok, conflict, _ = await asyncio.gather(
            submit(v, payload), submit(v, dict(payload, quantity="0.02"), status=409),
            submit(v, second, auth=other, status=401))
        assert ok == dict(original, replayed=True)
        assert conflict["error"]["code"] == "idempotency_conflict"
        assert state.order_reads.recovered == 3
    state.exchange_runtime.retired = True
    await submit(v, payload, status=503)
    state.exchange_runtime.retired = False
    monkeypatch.setattr(type(state.exchange_limiter), "allow", lambda self, uid: False)
    await submit(v, payload, status=429)
    assert state.order_reads.recovered == 3


async def test_concurrent_placement_locks_with_grant_and_reads_post_lock_state(venue, monkeypatch):
    v, state = venue, venue.app.state
    clock = v.clock.freeze_access(monkeypatch)
    await wallet(v)
    async with state.workspace_limits.placements:
        for index, payload in enumerate((order(), order(limit_price="100", quantity="0.02", post_only=True))):
            with statements(v) as queries:
                receipt = await asyncio.create_task(submit(v, payload))
            assert receipt["sequence"] == 2 + index
            assert "exchange_sessions" in queries[0] and "FOR UPDATE SKIP LOCKED" in queries[0]
            assert sum("FOR UPDATE" in q for q in queries) == 1
            assert "exchange_entries" in queries[1] and len(queries) <= 3
            posting, = [q for q in queries if "INSERT INTO exchange_entries" in q]
            assert "INSERT INTO exchange_trades" in posting
            assert sum("UPDATE exchange_wallets" in q for q in queries) == 1
            assert "posted_wallet AS" in posting
            assert ("INSERT INTO exchange_messages" in posting) == (index == 0)
        clock.advance(61)
        with statements(v) as refreshed:
            await asyncio.create_task(submit(v, order()))
        assert len(refreshed) == 4
        assert "UPDATE exchange_sessions" in refreshed[0] and "SKIP LOCKED" in refreshed[0]
        assert sum("UPDATE exchange_sessions" in q for q in refreshed) == 1
        assert sum("SKIP LOCKED" in q for q in refreshed) == 2
    assert (await wallet(v))["sequence"] == 4


async def test_standalone_joined_posting_keeps_independent_inventory_writes(venue):
    from sqlalchemy.orm import Session

    v, state = venue, venue.app.state
    await wallet(v)
    flushed = []

    def observe(session, context):
        if session.bind is state.db.engine.sync_engine:
            flushed.append(tuple(type(item).__name__ for item in session.dirty))

    event.listen(Session, "after_flush", observe)
    try:
        async with state.workspace_limits.placements:
            # The Core booking covers the entire market buy. An additional
            # ORM flush here used to be needed only for replica invalidation.
            bought = await asyncio.create_task(submit(v, order()))
            assert bought["event"] == "BUY" and not flushed
            sell = order(side="SELL", limit_price="99999")
            with statements(v) as writes:
                held = await asyncio.create_task(submit(v, sell))
            assert held["event"] == "HOLD" and "Holding" in flushed[-1]
            assert sum("UPDATE exchange_holdings" in q for q in writes) == 1
            assert Decimal((await asyncio.create_task(wallet(v)))["holdings"][0]["available"]) == 0
            cancel = {"request_id": order()["request_id"]}
            with statements(v) as writes:
                released = await asyncio.create_task(submit(v, cancel, f"/{held['id']}/cancel"))
            assert released["event"] == "CANCEL"
            assert sum("UPDATE exchange_holdings" in q for q in writes) == 1
            assert Decimal((await asyncio.create_task(wallet(v)))["holdings"][0]["available"]) == Decimal(sell["quantity"])
    finally:
        event.remove(Session, "after_flush", observe)


async def test_retry_batch_yields_to_queued_placement_before_opening_its_snapshot(venue):
    v, state = venue, venue.app.state
    previous = order()
    original = await submit(v, previous)
    limits = state.workspace_limits
    slots = limits.placements
    slots.total_tokens = 1
    async with slots:
        with statements(v) as queued:
            first = asyncio.create_task(submit(v, order()))
            await _waiting(slots, 1)
            repeats = [asyncio.create_task(submit(v, previous)) for _ in range(4)]
            await _waiting(slots, 2)
            assert limits.queued_placements == 1
            assert not queued
    assert (await first)["sequence"] == 3
    assert await asyncio.gather(*repeats) == [dict(original, replayed=True)] * 4
    assert state.order_reads.yielded == 1
    assert not limits.queued_placements and not slots.borrowed_tokens
    assert (await wallet(v))["sequence"] == 3


@pytest.mark.parametrize("leader,pool,parallel", [(True, 30, True), (False, 30, False), (True, 18, False)])
async def test_replay_only_overlaps_placements_with_a_leader_and_spare_capacity(
    venue, monkeypatch, leader, pool, parallel,
):
    state = venue.app.state
    payload = order()
    receipt = await submit(venue, payload)
    async with state.db.session_factory() as db:
        session = await db.scalar(select(Login))
    monkeypatch.setattr(state, "replication", SimpleNamespace(writer=True, leader=leader), raising=False)
    monkeypatch.setattr(state, "settings", state.settings.model_copy(update={"db_pool_size": pool}))
    limits = state.workspace_limits
    monkeypatch.setattr(limits, "queued_placements", 1)
    reads = state.order_reads
    key = session.user_id, session.id, UUID(payload["request_id"])
    with statements(venue) as sql:
        checked, = await reads._read([key])
    assert str(checked.entry.trade_id) == receipt["id"]
    assert "SKIP LOCKED" in sql[0] and len(sql) == 2
    assert (reads.parallel, reads.yielded) == (int(parallel), int(not parallel))
    assert not limits.placements.borrowed_tokens


async def test_full_retry_queue_falls_back_without_skipping_auth_or_settlement(venue, monkeypatch):
    from async_batcher.exceptions import QueueFullException

    async def full(_):
        raise QueueFullException("busy")

    v, state = venue, venue.app.state
    payload = order()
    original = await submit(v, payload)
    uid = UUID((await wallet(v))["user"]["id"])
    monkeypatch.setattr(state.order_reads.reads, "process", full)
    slots = state.workspace_limits.placements
    slots.total_tokens = 1
    async with slots:
        blocked = asyncio.create_task(submit(v, payload))
        await _waiting(slots, 1)
    assert await blocked == dict(original, replayed=True)
    async with state.db.session_factory.begin() as db:
        await db.execute(update(Login).where(Login.user_id == uid).values(expires_at=1))
    await submit(v, payload, status=401)
    assert state.order_reads.recovered == 0 and slots.borrowed_tokens == 0


async def test_retry_observes_a_writer_and_refreshes_old_sessions(venue, monkeypatch):
    v, state = venue, venue.app.state
    clock = v.clock.freeze_access(monkeypatch)
    uid = UUID((await wallet(v))["user"]["id"])
    payload = order()
    original = await submit(v, payload)
    slots = state.workspace_limits.placements
    slots.total_tokens = 1
    async with slots:
        async with state.db.session_factory.begin() as db:
            await db.execute(text("SELECT FROM exchange_wallets WHERE user_id=:uid FOR UPDATE"), {"uid": uid})
            blocked = asyncio.create_task(submit(v, payload))
            await _waiting(slots, 1)
    assert await blocked == dict(original, replayed=True)
    clock.advance(61)
    with statements(v) as queries:
        assert await submit(v, payload) == dict(original, replayed=True)
    assert any(q.startswith("UPDATE exchange_sessions") for q in queries)
    assert state.order_reads.recovered == 0
    assert await submit(v, payload) == dict(original, replayed=True)
    assert state.order_reads.recovered == 1


async def test_retry_settles_due_work_before_returning_the_original_receipt(venue):
    from fd_paper_trading.paper_exchange.market import price_at

    v, state = venue, venue.app.state
    limit = price_at(BTC, NOW) - 50 + BTC.price(BTC.spread_ticks)
    payload = order(limit_price=str(limit))
    original = await submit(v, payload)
    v.clock.advance(3600)
    assert await submit(v, payload) == dict(original, replayed=True)
    assert state.order_reads.recovered == 0
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT sequence FROM exchange_wallets")) == 3


async def test_post_lock_probe_separates_duplicate_and_due_owners(venue, monkeypatch):
    v, state = venue, venue.app.state
    v.clock.freeze_access(monkeypatch)
    other = await user(v.client)
    first, second = order(limit_price="100"), order(limit_price="120")
    await submit(v, first)
    await submit(v, second)
    settled = await submit(v, order(request_id=first["request_id"]), auth=other)
    assert settled["event"] == "BUY"
    async with state.db.session_factory() as db:
        grants = {login.user_id: login.id for login in await db.scalars(select(Login))}
    uid = UUID((await wallet(v))["user"]["id"])
    peer = next(k for k in grants if k != uid)
    keys = [(owner, grants[owner], UUID(intent["request_id"]))
            for owner, intent in [(uid, first), (peer, first), (uid, second), (uid, first)]]
    with statements(v) as queries:
        batch = await state.order_reads._probe(keys)
    assert len(queries) == 2
    assert [item.entry.sequence for item in batch] == [2, 2, 3, 2]
    assert str(batch[1].entry.trade_id) == settled["id"]
    assert batch[0].entry.intent != batch[2].entry.intent
    v.clock.advance(60)
    # Both of this owner's resting orders require a checkpoint. The other
    # wallet can still replay its own market receipt with the shared ID.
    assert await state.order_reads._probe(keys) == [None, batch[1], None, None]


async def test_queued_orders_are_fifo_and_cancel_without_using_a_session(venue):
    state = venue.app.state
    slots = state.workspace_limits.placements
    assert slots.total_tokens == min(18, state.settings.db_pool_size)
    slots.total_tokens = 1
    await wallet(venue)
    async with slots:
        with statements(venue) as queries:
            dropped = asyncio.create_task(submit(venue, order()))
            await _waiting(slots, 1)
            first = asyncio.create_task(submit(venue, order()))
            await _waiting(slots, 2)
            dropped.cancel()
            with pytest.raises(asyncio.CancelledError):
                await dropped
            second = asyncio.create_task(submit(venue, order()))
            await _waiting(slots, 2)
            assert not queries
    assert [row["sequence"] for row in await asyncio.gather(first, second)] == [2, 3]
    assert slots.borrowed_tokens == 0
    assert (await wallet(venue))["sequence"] == 3


@pytest.mark.parametrize(("case", "status"), [("expire", 401), ("stale", 409), ("retire", 503)])
async def test_waiting_does_not_freeze_authorization_price_or_leadership(venue, case, status):
    state = venue.app.state
    slots = state.workspace_limits.placements
    slots.total_tokens = 1
    uid = UUID((await wallet(venue))["user"]["id"])
    async with slots:
        queued = asyncio.create_task(submit(venue, order(), status=status))
        await _waiting(slots, 1)
        if case == "retire":
            state.exchange_runtime.retired = True
        elif case == "expire":
            async with state.db.session_factory.begin() as db:
                await db.execute(update(Login).where(Login.user_id == uid).values(expires_at=1))
        else:
            venue.clock.advance(20)
    result = await queued
    if case != "expire":
        assert result["error"]["code"] == ("stale_price" if case == "stale" else "unavailable")
    assert slots.borrowed_tokens == 0
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT sequence FROM exchange_wallets WHERE user_id=:uid"), {"uid": uid}) == 1


async def test_settle_pending_buys_before_spending_the_new_inventory(venue):
    # The inventory lookup initially misses. Both due buys and the incoming
    # sell must use the same in-transaction row, even before the first flush.
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    first = order(limit_price="95", quantity="1")
    original = await submit(v, first)
    await submit(v, order(limit_price="95", quantity="2"))
    assert await submit(v, first) == dict(original, replayed=True)
    tape.publish(1, 90)
    result = await submit(v, order(side="SELL", quantity="2.5", quoted_at=NOW + 1))
    assert result["event"] == "SELL"
    snapshot = await wallet(v)
    assert snapshot["sequence"] == 6
    assert not snapshot["active"]
    assert len(snapshot["holdings"]) == 1
    assert Decimal(snapshot["holdings"][0]["quantity"]) == Decimal("0.5")


@pytest.mark.parametrize("scenario", ["replay", "restrict", "sell"])
@pytest.mark.parametrize("contended", [False, True])
async def test_waiter_sees_the_receipt_policy_and_holding_committed_while_locking(venue, scenario, contended):
    v = venue
    owner = UUID((await wallet(v))["user"]["id"])
    state = v.app.state
    payload = order(quantity="0.005")
    async with state.db.session_factory() as db:
        writer = Exchange(db, owner, v.clock, state.exchange_tape)
        account, now, _ = await writer.synchronize()
        intent = {k: value for k, value in payload.items() if k != "request_id"}
        intent.update(action="place", limit_price=None)
        entry = await writer._place(account, intent, now)
        entry.request_id, entry.intent = UUID(payload["request_id"]), intent
        db.add(Discipline(user_id=owner, version=1, cooldown_until=NOW + 60))
        await db.flush()
        incoming = {"replay": payload, "restrict": order(), "sell": order(side="SELL", quantity="0.005")}
        limiter = state.workspace_limits.placements if contended else nullcontext()
        async with limiter, asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            waiter = tasks.create_task(submit(v, incoming[scenario], status=409 if scenario == "restrict" else 200))
            blocked = text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                           "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
            while not await db.scalar(blocked):
                await asyncio.sleep(.01)
            await db.commit()
    result = waiter.result()
    if scenario == "replay":
        assert result["replayed"] and result["id"] == str(entry.trade_id)
    elif scenario == "restrict":
        assert result["error"]["code"] == "discipline_cooldown"
    else:
        assert result["event"] == "SELL"
    assert (await wallet(v))["sequence"] == (3 if scenario == "sell" else 2)


async def test_concurrent_cancel_posts_once_and_releases_cash_before_replay(venue, monkeypatch):
    v, state = venue, venue.app.state
    v.clock.freeze_access(monkeypatch)
    held = await submit(v, order(limit_price="100", quantity="0.02"))
    url = f"/{held['id']}/cancel"
    cmd = {"request_id": order()["request_id"]}
    async with state.workspace_limits.placements:
        with statements(v) as calls:
            receipt = await asyncio.create_task(submit(v, cmd, url))
        assert "FOR UPDATE SKIP LOCKED" in calls[0] and len(calls) <= 3
        posting, = [q for q in calls if "INSERT INTO exchange_entries" in q]
        assert "UPDATE exchange_trades" in posting and "INSERT INTO exchange_messages" not in posting
        assert sum("UPDATE exchange_trades" in q for q in calls) == 1
        assert await asyncio.create_task(submit(v, cmd, url)) == dict(receipt, replayed=True)
    book = await wallet(v)
    assert book["sequence"] == 3 and not book["active"] and Decimal(book["available"]) == 10000


@pytest.mark.parametrize("cancel", [False, True])
async def test_joined_posting_rolls_back_after_database_acknowledgement(venue, cancel):
    v, state = venue, venue.app.state
    url, payload = "", order()
    if cancel:
        held = await submit(v, order(limit_price="100", quantity="0.02"))
        url, payload = f"/{held['id']}/cancel", {"request_id": payload["request_id"]}
    before = await wallet(v)
    engine = state.db.engine.sync_engine
    staged = []

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if "posted_order AS" in statement:
            assert "UPDATE exchange_wallets" in statement
            staged.append(statement)
            raise RuntimeError("interrupt after posting")

    async with state.workspace_limits.placements:
        event.listen(engine, "after_cursor_execute", interrupt)
        try:
            with pytest.raises(RuntimeError, match="interrupt after posting"):
                await asyncio.create_task(submit(v, payload, url))
        finally:
            event.remove(engine, "after_cursor_execute", interrupt)
    assert len(staged) == 1
    after = await wallet(v)
    for key in ("available", "sequence", "active", "history", "holdings", "inbox", "matching"):
        assert after[key] == before[key]
    result = await v.client.get(BASE + "/commands/" + payload["request_id"], headers=v.auth)
    assert result.json()["result"] is None
    async with state.workspace_limits.placements:
        committed = await asyncio.create_task(submit(v, payload, url))
    assert committed["sequence"] == before["sequence"] + 1 and not committed["replayed"]
    assert (await wallet(v))["sequence"] == committed["sequence"]


async def test_primary_batches_live_receipt_lookups_but_never_touches_a_wallet(venue, monkeypatch):
    v = venue
    v.clock.freeze_access(monkeypatch)
    token = await user(v.client)
    cmd = order()
    first = await submit(v, cmd)
    second = await submit(v, cmd, auth=token)
    url = BASE + "/commands/" + cmd["request_id"]
    with statements(v) as sql:
        results = await asyncio.gather(*(v.client.get(url, headers=h) for h in (v.auth, token, v.auth, token)))
    assert [r.json()["result"]["id"] for r in results] == [first["id"], second["id"]] * 2
    assert all("no-store" in r.headers["Cache-Control"] for r in results)
    assert len(sql) <= 4 and "FOR SHARE SKIP LOCKED" in sql[0]
    assert all("exchange_wallets" not in q and q.startswith("SELECT") for q in sql)


async def test_primary_lookup_respects_trading_queue_even_with_idle_connections(venue):
    state = venue.app.state
    cmd = order()
    original = await submit(venue, cmd)
    async with state.db.session_factory() as db:
        grant = await db.scalar(select(Login))
    slots = state.workspace_limits.placements
    holders = [object() for _ in range(slots.total_tokens)]
    for holder in holders:
        slots.acquire_on_behalf_of_nowait(holder)
    async with asyncio.timeout(8), asyncio.TaskGroup() as tasks:
        try:
            pending = tasks.create_task(state.order_reads.lookup(grant.user_id, grant.id, UUID(cmd["request_id"])))
            await _waiting(slots, 1)
            assert not pending.done()
        finally:
            for holder in holders:
                slots.release_on_behalf_of(holder)
    assert str(pending.result().entry.trade_id) == original["id"]
    assert not slots.borrowed_tokens


async def test_old_or_busy_grant_is_rechecked_after_reader_lock(venue, monkeypatch):
    v = venue
    clock = v.clock.freeze_access(monkeypatch)
    cmd = order()
    original = await submit(v, cmd)
    uid = UUID((await wallet(v))["user"]["id"])
    url = BASE + "/commands/" + cmd["request_id"]
    clock.advance(65)
    with statements(v) as sql:
        looked_up = await v.client.get(url, headers=v.auth)
    assert looked_up.json()["result"] == dict(original, replayed=True)
    assert sum(q.startswith("UPDATE exchange_sessions") for q in sql) == 1
    async with v.app.state.db.session_factory() as db, asyncio.timeout(10):
        await db.execute(text("SELECT FROM users WHERE id=:uid FOR UPDATE"), {"uid": uid})
        query = asyncio.create_task(v.client.get(url, headers=v.auth))
        while not await db.scalar(text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                                      "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")):
            await asyncio.sleep(.01)
        await db.execute(update(Login).where(Login.user_id == uid).values(expires_at=1))
        await db.commit()
        assert (await query).status_code == 401


async def test_joined_spot_sell_and_partial_fallback_use_identical_ledger_rules(venue):
    from test_exchange_advanced import reconciled

    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    await wallet(v)
    async with v.app.state.workspace_limits.placements:
        with statements(v) as sql:
            await asyncio.create_task(submit(v, order(quantity="3")))
            await asyncio.create_task(submit(v, order(quantity="1", side="SELL")))
        writes = [q for q in sql if "posted_order AS" in q]
        assert len(writes) == 2
        assert "INSERT INTO exchange_holdings" in writes[0]
        assert "UPDATE exchange_holdings" in writes[1]
        tape.publish(1, 99, depth=1)
        with statements(v) as fallback:
            partial = await asyncio.create_task(submit(v, order(quantity="2", limit_price="100")))
        assert not any("posted_order AS" in q for q in fallback)
        assert partial["execution"]["resting"]
    assert Decimal((await wallet(v))["holdings"][0]["quantity"]) == 3
    await reconciled(v)


@pytest.mark.parametrize("isolated", [False, True])
async def test_command_projection_keeps_mutable_positions_but_detaches_read_only_facts(venue, isolated):
    from fd_paper_trading.paper_exchange import command_receipts, command_state
    from fd_paper_trading.paper_exchange.models import Entry, Wallet

    v = venue
    original = order()
    bought = await submit(v, original)
    for price in ("101", "102"):
        await submit(v, order(limit_price=price, quantity="0.02"))
    owner = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory.begin() as db:
        db.add(Discipline(user_id=owner, version=3, max_loss=Decimal("12.50"), max_orders=7, cooldown_until=NOW))
    async with v.app.state.db.session_factory.begin() as db:
        locked = await db.get(Wallet, owner, with_for_update=True)
        if isolated:
            db.info["stage_spot_owner"] = None
        active, receipt, policy, inventory = await command_state.load(db, owner, UUID(original["request_id"]), BTC.symbol)
        assert locked in db and not db.new and not db.dirty
        assert len(active) == 2 and all(row in db for row in active) and inventory in db
        assert inventory.user_id == owner and inventory.quantity == Decimal(original["quantity"])
        assert {row.limit_price for row in active} == {Decimal("101"), Decimal("102")}
        assert command_receipts.receipt(receipt, replayed=False) == bought
        assert receipt.intent["quantity"] == original["quantity"]
        assert not any(isinstance(row, (Entry, Discipline)) for row in db.identity_map.values())
        assert (policy.user_id, policy.version, policy.max_orders, policy.max_loss, policy.cooldown_until) == (
            owner, 3, 7, Decimal("12.5"), NOW,
        )


@pytest.mark.parametrize("extra", ["wallet", "trade"])
async def test_unrelated_mutations_use_the_full_unit_of_work_on_cancel(venue, monkeypatch, extra):
    from fd_paper_trading.paper_exchange import service
    from fd_paper_trading.paper_exchange.models import Trade, Wallet

    v, state = venue, venue.app.state
    placed = await submit(v, order(limit_price="101", quantity="0.02"))
    owner = UUID((await wallet(v))["user"]["id"])
    post = service.post_single_spot

    async def stage(db, account, entry, holding):
        if extra == "wallet":
            account.reset_at = NOW - 10
        else:
            entry.trade.plan = {**entry.trade.plan, "audit": "kept"}
        await post(db, account, entry, holding)

    monkeypatch.setattr(service, "post_single_spot", stage)
    async with state.workspace_limits.placements:
        with statements(v) as sql:
            result = await asyncio.create_task(submit(v, {"request_id": order()["request_id"]},
                                                     f"/{placed['id']}/cancel"))
    assert result["event"] == "CANCEL"
    assert not any("posted_wallet" in q for q in sql)
    async with state.db.session_factory() as db:
        trade = await db.get(Trade, UUID(placed["id"]))
        account = await db.get(Wallet, owner)
        assert trade.status == "CANCELLED" and account.sequence == result["sequence"]
        if extra == "wallet":
            assert account.reset_at == NOW - 10
        else:
            assert trade.plan["audit"] == "kept"
