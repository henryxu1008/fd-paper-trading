"""Read the same plan evidence via the private APIs that own the decisions."""
import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate, plan_diagnostics, strategy_decisions
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan
from test_exchange_bots import TestBook as Book
from test_exchange_order_center import read
from test_exchange_strategy_versions import candidate, history, shadow, start, switch
from test_paper_exchange import NOW, command, user, venue, wallet


async def test_dca_wait_transition_and_ledger_link_are_owner_scoped_and_repeatable(venue, monkeypatch):
    v = venue
    book = v.app.state.exchange_tape = Book()
    sweep = v.app.state.exchange_sweeper.sweep
    await command(v, "/bots", symbol="BTCUSDT", quoted_at=NOW, budget="100", fixed="60",
                  bot="dca", interval_bars=1)
    before = await wallet(v)
    end = (NOW // STEP + 1) * STEP
    v.clock.now = end
    frame = book.frame

    def delayed(symbol, now):
        f = frame(symbol, now)
        return replace(f, at=published, quote=replace(f.quote, ts_event=event))

    monkeypatch.setattr(book, "frame", delayed)
    for published, event, reason in (
        (end - 1, end, "PRE_CLOSE_SAMPLE"), (end, end - 1, "PRE_CLOSE_DEPTH"), (end, 0, "UNKNOWN_DEPTH_TIME"),
    ):
        assert (await sweep())[1] == 0
        state = await wallet(v)
        assert state["sequence"] == before["sequence"]
        [plan] = state["copies"]
        assert plan["next_at"] == end
        latest = plan["diagnostics"][0]
        assert latest == dict(at=v.clock.now, status="waiting", reason=reason, lane="paper",
                              bar_end=end, source=book.name, sample=published, depth_event_at=event or None)

    # Same waiting state, fresh worker and publication times. Keep the first sample.
    published = v.clock.now = end + 2
    await sweep()
    assert (await wallet(v))["copies"][0]["diagnostics"] == plan["diagnostics"]
    event = published
    await asyncio.gather(sweep(), sweep())
    after = await wallet(v)
    [plan] = after["copies"]
    fill, *waits = plan["diagnostics"]
    assert fill["reason"] == "SIGNAL" and fill["status"] == "filled" and fill["side"] == "BUY"
    assert [e["reason"] for e in waits] == ["UNKNOWN_DEPTH_TIME", "PRE_CLOSE_DEPTH", "PRE_CLOSE_SAMPLE", "START"]
    assert after["sequence"] == fill["sequence"] == before["sequence"] + 1
    assert Decimal(fill["cash_change"]) == Decimal(plan["cash"]) - 100
    assert Decimal(fill["fee"]) == Decimal(plan["fees"]) > 0
    ref = "copy-" + str(fill["sequence"])
    order, = (await read(v, q=ref, environment="paper"))["items"]
    assert order["reference"] == ref and order["filled"] == fill["quantity"]
    other = await user(v.client)
    assert not (await wallet(v, other))["copies"]
    await read(v, "/paper/" + ref, 404, other)

    published = event = v.clock.now = end + STEP
    await sweep()
    skipped = (await wallet(v))["copies"][0]["diagnostics"][0]
    assert skipped["reason"] == "TOO_SMALL" and skipped["status"] == "blocked"
    assert "quantity" not in skipped and skipped["sequence"] == fill["sequence"] + 1


async def test_shadow_evidence_is_private_and_never_borrows_a_paper_receipt(venue, monkeypatch):
    v = venue
    path = await start(v)
    pid = path.split("/")[-1]
    await candidate(v, path)
    original = await wallet(v)
    await shadow(v, path)
    assert (await wallet(v))["copies"] == original["copies"]
    trial, first = (await history(v, path))["diagnostics"]
    assert trial["lane"] == "shadow" and trial["status"] == "filled" and trial["version"] == 2
    assert "sequence" not in trial and Decimal(trial["cash_change"]) < 0 < Decimal(trial["fee"])
    assert first["release"] == pid and trial["release"] != pid
    calculate = strategy_decisions.decide

    async def failed(*args, **kwargs):
        if kwargs.get("shadow"):
            raise ArithmeticError("internal trial message")
        return await calculate(*args, **kwargs)

    monkeypatch.setattr(strategy_decisions, "decide", failed)
    v.clock.now += STEP
    assert (await v.app.state.exchange_sweeper.sweep())[1] == 0
    observations = (await history(v, path))["diagnostics"]
    paper, failure = observations[:2]
    assert paper["lane"] == "paper" and paper["status"] == "filled"
    assert Decimal(paper["signal"]) == Decimal(paper["quantity"]) == Decimal("0.001")
    assert failure["reason"] == "SHADOW_FAILED" and failure["lane"] == "shadow"
    assert "internal trial message" not in str(observations) and "sequence" not in failure
    assert (await wallet(v))["copies"][0]["diagnostics"] == [paper, first]
    await shadow(v, path, "stop")
    await command(v, "/copies/" + pid, operation="pause")
    await switch(v, path)
    promoted, paused, stopped = (await history(v, path))["diagnostics"][:3]
    assert stopped["reason"] == "SHADOW_STOPPED" and stopped["release"] == trial["release"]
    assert paused["reason"] == "PAUSE" and paused["release"] == pid
    assert promoted["reason"] == "PROMOTE" and promoted["status"] == "paused"
    assert promoted["release"] not in (pid, trial["release"])
    await command(v, "/copies/" + pid, operation="stop")
    archived = (await history(v, path))["diagnostics"]
    assert archived[0]["status"] == "stopped" and archived[-1] == first
    await history(v, path, 404, await user(v.client))


async def test_protection_and_partial_exit_retain_the_original_trigger(venue):
    v = venue
    book = v.app.state.exchange_tape = Book()
    sweep = v.app.state.exchange_sweeper.sweep
    started = await command(v, "/bots", symbol="BTCUSDT", quoted_at=NOW, budget="100", fixed="60",
                            bot="dca", interval_bars=1, stop_pct="10")
    v.clock.now += STEP
    await sweep()
    await command(v, "/copies/" + started["id"], operation="pause")
    book.price, book.size = 60, "0"
    v.clock.now += 2
    await sweep()
    [plan] = (await wallet(v))["copies"]
    assert plan["status"] == "EXITING" and plan["reason"] == "STOP_LOSS"
    wait, trigger, pause = plan["diagnostics"][:3]
    assert wait["reason"] == "NO_DEPTH" and "sequence" not in wait
    assert trigger["status"] == "exiting" and trigger["reason"] == "STOP_LOSS"
    assert trigger["sample"] == v.clock.now and pause["status"] == "paused"
    book.size = "0.01"
    v.clock.now += 2
    await sweep()
    partial = (await wallet(v))["copies"][0]["diagnostics"][0]
    assert partial["status"] == "partial" and partial["reason"] == "STOP_LOSS"
    assert partial["side"] == "SELL" and Decimal(partial["quantity"]) == Decimal("0.01")
    assert Decimal(partial["cash_change"]) > 0


async def test_execution_evidence_rolls_back_with_the_fill_and_retries_once(venue, monkeypatch):
    v = venue
    book = v.app.state.exchange_tape = Book()
    sweep = v.app.state.exchange_sweeper.sweep
    await command(v, "/bots", symbol="BTCUSDT", quoted_at=NOW, budget="100", fixed="60",
                  bot="dca", interval_bars=1)
    v.clock.now += STEP
    book.fresh = False
    await sweep()
    before = await wallet(v)
    [waiting] = before["copies"]
    assert waiting["diagnostics"][0]["reason"] == "FEED_STALE"
    book.fresh = True
    note = plan_diagnostics.note

    def abort(*args, **kwargs):
        note(*args, **kwargs)
        raise RuntimeError("abort after recording")

    with monkeypatch.context() as m:
        m.setattr(plan_diagnostics, "note", abort)
        assert (await sweep())[1] == 1
    unchanged = await wallet(v)
    assert unchanged["sequence"] == before["sequence"]
    assert unchanged["copies"][0]["diagnostics"] == waiting["diagnostics"]
    assert not (await read(v, source="bot"))["items"]
    assert (await sweep())[1] == 0
    after = await wallet(v)
    assert after["sequence"] == before["sequence"] + 1
    filled, previous, start_event = after["copies"][0]["diagnostics"]
    assert filled["status"] == "filled" and [previous, start_event] == waiting["diagnostics"]


def test_history_is_bounded_per_lane_and_legacy_plans_hydrate_without_invented_events():
    plan = CopyPlan(id=uuid4(), spec={"origin": "strategy", "shadow": {"program": {
        "release": str(uuid4()), "version": 2,
    }}})
    assert plan_diagnostics.funded(plan) == [] and plan.diagnostics is None
    limit = plan_diagnostics.PER_LANE
    for shadow_lane in (False, True):
        for n in range(limit + 3):
            plan_diagnostics.note(plan, n, "hold", "NO_SIGNAL", bar_end=n, shadow=shadow_lane)
    assert len(plan.diagnostics) == 2 * limit
    assert [e["at"] for e in plan_diagnostics.funded(plan)] == list(range(limit + 2, 2, -1))


async def test_old_venue_upgrade_and_binary_rollback_keep_diagnostics(venue):
    db = venue.app.state.db
    previous = "venue_553_replacements"
    async with db.engine.connect() as conn:
        # Shadow both tables on this connection only. Transaction closure
        # rolls back both the marker and the entire migration rehearsal.
        # Keep all pre-existing archive index inputs. Only the diagnostic
        # columns under test should be missing from these temporary tables.
        await conn.execute(text("""
            CREATE TEMP TABLE exchange_copy_plans (
                id uuid, user_id uuid, status text, started_at bigint, spec jsonb
            ) ON COMMIT DROP
        """))
        await conn.execute(text("""
            INSERT INTO exchange_copy_plans VALUES
            (gen_random_uuid(), gen_random_uuid(), 'STOPPED', 1, '{"origin":"trader"}')
        """))
        await conn.execute(text("CREATE TEMP TABLE exchange_venue_audit (id integer) ON COMMIT DROP"))
        await conn.execute(text("INSERT INTO exchange_venue_audit VALUES (1)"))
        with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
            await migrate.migrate(conn, db.exchange_source)
        await migrate.migrate(conn, db.exchange_source, previous)
        await migrate.migrate(conn, db.exchange_source)
        for table, field in (("exchange_copy_plans", "diagnostics"), ("exchange_venue_audit", "diagnosis")):
            assert await conn.scalar(text(f"SELECT {field} IS NULL FROM {table}"))
            await conn.execute(text(f"UPDATE {table} SET {field} = '[]'::jsonb"))
        await migrate.migrate(conn, db.exchange_source, previous)
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT diagnostics FROM exchange_copy_plans")) == []
        assert await conn.scalar(text("SELECT diagnosis FROM exchange_venue_audit")) == []
