"""Paper-only portfolio commands and worker recovery against isolated PostgreSQL."""
import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange.copying import Copier
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry, Wallet
from fd_paper_trading.paper_exchange.quant_models import Decision
from fd_paper_trading.paper_exchange.sweeper import MAX_WORKERS, ExchangeSweeper, _dispatch
from test_exchange_discipline import get, save
from test_exchange_strategies import dca, directory, publish
from test_exchange_strategy_versions import candidate, history, switch
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet

PATH = "/strategies/portfolio"


async def start(v, auth=None):
    return (await command(v, "/strategies", auth=auth, **dca(quoted_at=v.clock.now)))["id"]


def control(state, operation="pause"):
    return dict(request_id=str(uuid4()), expected_sequence=state["sequence"], operation=operation,
                plans=[{key: p[key] for key in ("id", "last_bar", "release")} for p in state["copies"]])


async def test_pause_checks_every_selection_before_withdrawal_and_has_one_replayable_receipt(venue):
    v = venue
    first, public, _ = await publish(v)
    second = await start(v)
    other = await user(v.client)
    foreign = await start(v, other)
    await command(v, "/traders/" + public + "/copy", auth=other, budget="100", fixed="10", quoted_at=NOW)
    before = await wallet(v)
    payload = control(before)
    a, b = payload["plans"]
    assert (await v.client.post(BASE + PATH, json=payload)).status_code == 401
    for plans, status in (
        ([], 422), ([a] * 11, 422), ([a, a], 409), ([a, b | {"id": foreign}], 404),
        ([a, b | {"last_bar": 0}], 409), ([a, b | {"release": str(uuid4())}], 409),
    ):
        await command(v, PATH, status, **(payload | {"plans": plans}))
    await command(v, PATH, 409, **(payload | {"expected_sequence": before["sequence"] - 1}))
    assert (await wallet(v))["copies"] == before["copies"]
    assert (await directory(v))[0]["id"] == public
    results = await asyncio.gather(*(command(v, PATH, **payload) for _ in range(2)))
    assert sorted(r["replayed"] for r in results) == [False, True]
    state = await wallet(v)
    assert state["sequence"] == before["sequence"] + 3
    assert all(p["status"] == "PAUSED" and not p.get("publication_id") for p in state["copies"])
    assert not await directory(v)
    receipt_url = BASE + "/commands/" + payload["request_id"]
    receipt = (await v.client.get(receipt_url, headers=v.auth)).json()["result"]
    assert receipt == dict(results[0], replayed=True)
    assert receipt["event"] == "COPY_PAUSE" and receipt["sequence"] == state["sequence"]
    assert set(receipt["execution"]["portfolio_ids"]) == {first, second}
    assert (await v.client.get(receipt_url, headers=other)).json()["result"] is None
    conflict = await command(v, PATH, 409, **(payload | {"plans": [a]}))
    assert conflict["error"]["code"] == "idempotency_conflict"
    assert (await ExchangeSweeper(v.app).sweep())[1] == 0
    other_state = await wallet(v, other)
    assert [p["id"] for p in other_state["copies"]] == [foreign]
    assert other_state["history"]["entries"][0]["reason"] == "SOURCE_ENDED"


async def test_portfolio_review_expires_on_release_change_even_without_a_wallet_movement(venue):
    v = venue
    path = "/strategies/" + await start(v)
    before = await wallet(v)
    await candidate(v, path)
    await switch(v, path)
    after = await wallet(v)
    assert after["sequence"] == before["sequence"]
    assert after["copies"][0]["version"] == 2
    assert after["copies"][0]["release"] != before["copies"][0]["release"]
    await command(v, PATH, 409, **control(before))
    assert (await wallet(v))["copies"][0]["status"] == "RUNNING"
    await command(v, PATH, **control(after))


async def test_only_selected_personal_templates_are_eligible_for_group_control(venue):
    v = venue
    first = await start(v)
    second = await start(v)
    copy = await command(v, "/copies", leader="kai", budget="100", quoted_at=NOW)
    state = await wallet(v)
    payload = control({**state, "copies": [p for p in state["copies"] if p["id"] == first]})
    fake = {**payload["plans"][0], "id": copy["id"], "release": copy["id"]}
    await command(v, PATH, 404, **(payload | {"plans": [*payload["plans"], fake]}))
    await command(v, PATH, 422, **(payload | {"operation": "stop"}))
    await command(v, PATH, **payload)
    assert {p["id"]: p["status"] for p in (await wallet(v))["copies"]} == {
        first: "PAUSED", second: "RUNNING", copy["id"]: "RUNNING",
    }


async def test_resume_consumes_one_discipline_slot_per_plan_and_never_partially_resumes(venue):
    v = venue
    await start(v)
    await start(v)
    await command(v, PATH, **control(await wallet(v)))
    paused = await wallet(v)
    payload = control(paused, "resume")
    await save(v, max_orders=3)
    denied = await command(v, PATH, 409, **payload)
    assert denied["error"]["code"] == "discipline_orders"
    assert (await wallet(v))["copies"] == paused["copies"] and (await get(v))["orders"] == 2
    await save(v, version=1, max_orders=4)
    accepted = await command(v, PATH, **payload)
    assert accepted["event"] == "COPY_RESUME" and (await get(v))["orders"] == 4
    assert (await command(v, PATH, **payload))["replayed"]
    await command(v, PATH, **control(await wallet(v)))
    assert (await get(v))["orders"] == 4


async def test_restart_pause_clock_rollback_and_skipped_bars_cannot_repeat_a_decision(venue):
    v = venue
    await start(v)
    await start(v)
    v.clock.now += STEP
    await asyncio.gather(*(ExchangeSweeper(v.app).sweep() for _ in range(2)))
    first = await wallet(v)
    assert [p["fills"] for p in first["copies"]] == [1, 1]
    await command(v, PATH, **control(first))
    v.clock.now -= STEP
    await command(v, PATH, **control(await wallet(v), "resume"))
    v.clock.now += STEP
    assert (await ExchangeSweeper(v.app).sweep())[1] == 0
    again = await wallet(v)
    assert [p["fills"] for p in again["copies"]] == [1, 1]
    assert [p["last_bar"] for p in again["copies"]] == [p["last_bar"] for p in first["copies"]]
    await command(v, PATH, **control(again))
    v.clock.now += STEP * 4
    await command(v, PATH, **control(await wallet(v), "resume"))
    await ExchangeSweeper(v.app).sweep()
    assert [p["fills"] for p in (await wallet(v))["copies"]] == [1, 1]
    v.clock.now += STEP
    await asyncio.gather(*(ExchangeSweeper(v.app).sweep() for _ in range(2)))
    assert [p["fills"] for p in (await wallet(v))["copies"]] == [2, 2]


async def test_pending_exit_precedes_an_older_plans_new_entry_after_restart(venue, monkeypatch):
    v = venue
    first = await start(v)
    v.clock.now += 2
    second = await command(v, "/strategies", **dca(quoted_at=v.clock.now, mirror=True))
    tape = v.app.state.exchange_tape
    frame = tape.frame
    with monkeypatch.context() as patch:
        patch.setattr(tape, "frame", lambda symbol, now: replace(frame(symbol, now), tradable=False))
        closing = await command(v, "/copies/" + second["id"], operation="stop")
        assert closing["event"] == "COPY_EXIT"
    v.clock.now += STEP
    assert await ExchangeSweeper(v.app).sweep() == (1, 0)
    state = await wallet(v)
    assert [p["id"] for p in state["copies"]] == [first]
    assert [r["kind"] for r in state["history"]["entries"][:3]] == ["COPY_BUY", "COPY_STOP", "COPY_SELL"]


async def test_invalid_old_diagnostics_cannot_hide_or_stop_a_portfolio(venue):
    v = venue
    first, second = await start(v), await start(v)
    async with v.app.state.db.session_factory.begin() as db:
        a, b = await db.get(CopyPlan, UUID(first)), await db.get(CopyPlan, UUID(second))
        [initial] = a.diagnostics
        shadow = {**initial, "lane": "shadow"}
        a.diagnostics = [None, {}, {"lane": "paper"}, {**initial, "lane": "bad"},
                         {**initial, "at": "bad"}, shadow, initial]
        b.diagnostics = {"invalid": "old history"}
    path = "/strategies/" + first
    plans = {p["id"]: p for p in (await wallet(v))["copies"]}
    assert plans[first]["diagnostics"] == [initial]
    assert plans[second]["diagnostics"] == []
    assert (await history(v, path))["diagnostics"] == [shadow, initial]
    v.clock.now += STEP
    assert await ExchangeSweeper(v.app).sweep() == (1, 0)
    plans = {p["id"]: p for p in (await wallet(v))["copies"]}
    assert all(p["fills"] == 1 for p in plans.values())
    fill = plans[first]["diagnostics"][0]
    assert fill["status"] == "filled" and plans[first]["diagnostics"] == [fill, initial]
    assert (await history(v, path))["diagnostics"] == [fill, shadow, initial]
    assert len(plans[second]["diagnostics"]) == 1


@pytest.mark.parametrize("retry_note", ["ok", "exception", "failed_flush"])
async def test_failed_plan_does_not_spend_depth_or_rollback_siblings_manual_settlement_or_other_users(
    venue, monkeypatch, retry_note,
):
    v = venue
    for _ in range(3):
        await start(v)
    other = await user(v.client)
    await start(v, other)
    await submit(v, order(product="options", side="PUT", duration=60, quantity="0.02"))
    before = await wallet(v)
    ids = [UUID(p["id"]) for p in before["copies"]]
    original = Copier.advance
    note = Copier.note
    retries = []

    def record_retry(self, plan, status, reason, **facts):
        note(self, plan, status, reason, **facts)
        if reason == "EXECUTION_RETRY":
            retries.append(plan.id)
            if retry_note == "exception":
                raise RuntimeError("retry evidence unavailable")
            if retry_note == "failed_flush":
                # The database rejects this on flush after the note returns.
                plan.status = "INVALID"

    async def fail_after_flush(self, plan):
        await original(self, plan)
        if plan.id == ids[1]:
            # Flush the plan, decision, ledger and consumed depth. Force a real
            # PostgreSQL transaction error, not just an exception before SQL.
            await self.exchange.session.flush()
            await self.exchange.session.execute(text("SELECT 1 / 0"))

    v.clock.now += STEP
    with monkeypatch.context() as m:
        m.setattr(Copier, "advance", fail_after_flush)
        m.setattr(Copier, "note", record_retry)
        assert await ExchangeSweeper(v.app).sweep() == (2, 1)
    assert retries == [ids[1]]
    async with v.app.state.db.session_factory() as db:
        plan = await db.get(CopyPlan, ids[1])
        assert plan.fills == 0 and plan.status == "RUNNING"
        if retry_note == "ok":
            assert plan.diagnostics[0]["reason"] == "EXECUTION_RETRY"
        else:
            assert plan.diagnostics == before["copies"][1]["diagnostics"]
        owner = await db.get(Wallet, plan.user_id)
        sizes = owner.liquidity["BTCUSDT:ask"]["sizes"]
        assert sum(map(Decimal, sizes.values())) == Decimal("0.002")
        rows = list(await db.scalars(select(Entry).where(
            Entry.user_id == plan.user_id, Entry.sequence > before["sequence"],
        ).order_by(Entry.sequence)))
        assert [e.kind for e in rows] == ["EXPIRED", "COPY_BUY", "COPY_BUY"]
        assert [e.detail["copy_id"] for e in rows[1:]] == [str(ids[0]), str(ids[2])]
        assert not await db.scalar(select(Decision).where(Decision.plan_id == ids[1]))
    assert (await wallet(v, other))["copies"][0]["fills"] == 1
    # A restart and an overlapping sweep retry only the uncommitted plan.
    results = await asyncio.gather(*(ExchangeSweeper(v.app).sweep() for _ in range(2)))
    assert all(failed == 0 for _, failed in results)
    final = await wallet(v)
    assert [p["fills"] for p in final["copies"]] == [1, 1, 1]
    assert final["sequence"] == before["sequence"] + 4


async def test_invalid_shadow_schedule_isolated_before_cast_or_evaluation(venue):
    v = venue
    pid = UUID(await start(v))
    other = await user(v.client)
    await start(v, auth=other)
    async with v.app.state.db.session_factory.begin() as db:
        p = await db.get(CopyPlan, pid)
        # Only the malformed shadow should match, forcing discovery to
        # evaluate it even though the funded bar is already up to date.
        p.last_bar += STEP
        p.spec = {**p.spec, "shadow": {"next_at": "bad", "last_bar": 0}}
    v.clock.now += STEP
    assert await ExchangeSweeper(v.app).sweep() == (2, 1)
    assert (await wallet(v))["copies"][0]["diagnostics"][0]["reason"] == "EXECUTION_RETRY"
    assert (await wallet(v, other))["copies"][0]["fills"] == 1


async def test_slow_wallet_does_not_block_later_owners_or_spawn_a_task_per_wallet():
    tail_started, release = asyncio.Event(), asyncio.Event()
    running, peak, completed = 0, 0, []

    async def settle(owner):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        if owner == 0:
            await release.wait()
        else:
            await asyncio.sleep(0)
            if owner == 20:
                tail_started.set()
        completed.append(owner)
        running -= 1

    task = asyncio.create_task(_dispatch(set(range(21)), settle))
    try:
        await asyncio.wait_for(tail_started.wait(), 3)
        assert peak == MAX_WORKERS and 0 not in completed
    finally:
        release.set()
        await task
    assert sorted(completed) == list(range(21))
