"""Settlement and decision boundaries under deterministic clock changes."""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from fd_paper_trading.paper_exchange import command_state, discipline, risk
from fd_paper_trading.paper_exchange.catalogue import TICK
from fd_paper_trading.paper_exchange.copying import Copier
from fd_paper_trading.paper_exchange.market import quote_at
from fd_paper_trading.paper_exchange.rules import cash
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_advanced import reconciled
from test_exchange_order_replacement import edit, open_limit
from test_exchange_replication import eventually, sibling
from test_exchange_risk import Samples, future
from test_paper_exchange import BTC, DAY, NOW, command, manage, order, submit, venue, wallet


@pytest.mark.parametrize(("side", "protection", "mark", "reason"), [
    ("LONG", {"take_profit": "1010"}, 1015, "TAKE_PROFIT"),
    ("SHORT", {"stop_loss": "1010"}, 1015, "STOP_LOSS"),
])
@pytest.mark.parametrize("negative", [False, True])
async def test_partial_protected_exit_funds_only_the_remainder(venue, side, protection, mark, reason, negative):
    tape = Samples(venue)
    tape.publish(0, 1000)
    await submit(venue, future(side=side, **protection))
    due = (await wallet(venue))["active"][0]["plan"]["next_funding"] - NOW
    tape.publish(due - 2, mark, depth=10)
    await tape.settle()
    remaining, = (await wallet(venue))["active"]
    assert Decimal(remaining["quantity"]) == 10 and remaining["plan"]["exit"] == reason
    tape.publish(due, mark)
    book = tape.data[BTC.symbol][-1].book
    if negative:
        book["asks"][0]["quantity"] = 3000
    await tape.settle()
    await tape.settle()
    state = await wallet(venue)
    rows = list(reversed(state["history"]["entries"]))
    assert not state["active"]
    assert [r["kind"] for r in rows] == ["GRANT", "OPEN", "PARTIAL_CLOSE", "FUNDING", reason]
    signed = -10 if side == "LONG" else 10
    amount = cash(risk.funding_rate(book) * signed * mark)
    assert rows[3]["time"] == rows[4]["time"] == NOW + due
    assert Decimal(rows[3]["funding"]) == Decimal(rows[4]["funding"]) == amount
    assert Decimal(state["pnl"]) == sum(Decimal(rows[i]["realized_pnl"]) for i in (2, 4))
    await reconciled(venue)


async def test_remaining_liquidation_cannot_be_replaced_by_funding(venue):
    tape = Samples(venue)
    tape.publish(0, 1000)
    await submit(venue, future())
    due = (await wallet(venue))["active"][0]["plan"]["next_funding"] - NOW
    tape.publish(due - 2, 500, depth=10)
    tape.publish(due, 1000)
    await tape.settle()
    state = await wallet(venue)
    assert [e["kind"] for e in state["history"]["entries"]] == [
        "LIQUIDATED", "PARTIAL_CLOSE", "OPEN", "GRANT",
    ]
    await reconciled(venue)


async def test_protection_waits_for_executable_funding_book(venue):
    tape = Samples(venue)
    tape.publish(0, 1000)
    await submit(venue, future(take_profit="1010"))
    due = (await wallet(venue))["active"][0]["plan"]["next_funding"] - NOW
    tape.publish(due - 2, 1015, depth=10)
    tape.publish(due, 1015, depth=0)
    await tape.settle()
    waiting = await wallet(venue)
    assert waiting["history"]["entries"][0]["kind"] == "PARTIAL_CLOSE"
    tape.publish(due + 1, 1016)
    await tape.settle()
    closed, funded = (await wallet(venue))["history"]["entries"][:2]
    assert [funded["kind"], closed["kind"]] == ["FUNDING", "TAKE_PROFIT"]
    assert closed["time"] == funded["time"] == NOW + due + 1
    await reconciled(venue)


def delay_once(monkeypatch, module, method, advance):
    original = getattr(module, method)

    async def delayed(*args, **kwargs):
        result = await original(*args, **kwargs)
        monkeypatch.setattr(module, method, original)
        advance()
        return result

    monkeypatch.setattr(module, method, delayed)


@pytest.mark.parametrize("elapsed", [1, 2, 3, 4])
async def test_price_age_at_matching_uses_seconds_not_a_frozen_or_rounded_tick(venue, monkeypatch, elapsed):
    payload = order(quoted_at=NOW - 14)
    delay_once(monkeypatch, command_state, "load", lambda: venue.clock.advance(elapsed))
    if elapsed > 2:
        refused = await submit(venue, payload, status=409)
        assert refused["error"]["code"] == "stale_price"
        assert [r["kind"] for r in (await wallet(venue))["history"]["entries"]] == ["GRANT"]
        payload["quoted_at"] = venue.clock.now - venue.clock.now % TICK
    original = await submit(venue, payload)
    assert original["event"] == "BUY"
    assert Decimal(original["execution"]["price"]) == quote_at(BTC, venue.clock.now - venue.clock.now % TICK).ask
    venue.clock.advance(20)
    venue.app.state.order_reads.recent.clear()  # Force the long path past replay hints.
    assert await submit(venue, payload) == dict(original, replayed=True)
    await reconciled(venue)


async def test_mirror_setup_cannot_use_a_quote_that_expired_during_analysis(venue, monkeypatch):
    before = await wallet(venue)
    delay_once(monkeypatch, Copier, "_setup", lambda: venue.clock.advance(4))
    error = await command(venue, "/copies", status=409, leader="kai", budget="100", fixed="20", mirror=True,
                          quoted_at=NOW - 14)
    assert error["error"]["code"] == "stale_price"
    after = await wallet(venue)
    assert after["sequence"] == before["sequence"] and not after["copies"]
    await reconciled(venue)


async def test_repeated_tick_drift_rejects_instead_of_retrying_unboundedly(venue, monkeypatch):
    original = discipline.refusal
    observed = []

    async def slow(*args, **kwargs):
        observed.append(venue.clock.now)
        result = await original(*args, **kwargs)
        venue.clock.advance(TICK)
        return result

    monkeypatch.setattr(discipline, "refusal", slow)
    error = await submit(venue, order(), status=409)
    assert error["error"]["code"] == "stale_price"
    assert observed == [NOW, NOW + TICK]
    assert (await wallet(venue))["sequence"] == 1


@pytest.mark.parametrize("action", ["place", "replace", "close"])
async def test_quote_expiry_during_risk_check_never_stages_a_command(venue, monkeypatch, action):
    if action == "replace":
        _, _, suffix = await open_limit(venue)
        payload = edit()
    elif action == "close":
        tape = Samples(venue)
        tape.publish(0, 1000)
        opened = await submit(venue, future())
        suffix, payload = f"/{opened['id']}/close", manage()
    else:
        suffix, payload = "", order()
    before = await wallet(venue)
    delay_once(monkeypatch, discipline, "refusal", lambda: venue.clock.advance(4))
    outcome = await submit(venue, payload | {"quoted_at": NOW - 14}, suffix, status=409)
    assert outcome["error"]["code"] == "stale_price"
    after = await wallet(venue)
    for field in ("available", "reserved", "sequence", "history"):
        assert before[field] == after[field]
    assert [t["id"] for t in before["active"]] == [t["id"] for t in after["active"]]
    await reconciled(venue)


async def test_tick_change_during_policy_check_settles_match_before_edit(venue, monkeypatch):
    tape, _, suffix = await open_limit(venue)
    delay_once(monkeypatch, discipline, "refusal", lambda: tape.publish(2, 93))
    rejected = await submit(venue, edit(), suffix, status=409)
    assert rejected["error"]["code"] == "order_changed"
    snapshot = await wallet(venue)
    assert not snapshot["active"] and Decimal(snapshot["holdings"][0]["quantity"]) == 2
    assert [r["kind"] for r in snapshot["history"]["entries"]] == ["BUY", "HOLD", "GRANT"]
    await reconciled(venue)


@pytest.mark.parametrize("reject", ["cancel", "stale", "close"])
async def test_refusal_keeps_replayed_fills_without_a_sweeper(venue, reject):
    await submit(venue, order())
    price = quote_at(BTC, NOW).bid + 10
    resting = await submit(venue, order(side="SELL", limit_price=str(price)))
    venue.clock.advance(DAY)
    cancel = {"request_id": str(uuid4())}
    path = f"/{resting['id']}/cancel"
    payload, suffix, code = {
        "cancel": (cancel, path, "not_pending"),
        "stale": (order(), "", "stale_price"),
        "close": (manage(quoted_at=venue.clock.now), f"/{resting['id']}/close", "not_active"),
    }[reject]
    error = await submit(venue, payload, suffix, status=409)
    assert error["error"]["code"] == code
    state = await wallet(venue)
    assert not state["active"] and not state["holdings"]
    await asyncio.gather(venue.app.state.exchange_sweeper.sweep(), submit(venue, cancel, path, status=409))
    rows = (await wallet(venue))["history"]["entries"]
    assert [e["kind"] for e in rows] == ["SELL", "HOLD", "BUY", "GRANT"]
    assert all(e["request_id"] != payload["request_id"] for e in rows)
    await reconciled(venue)


async def test_rejected_replacement_keeps_prior_fill_but_discards_its_own_posts_and_notifications(venue, monkeypatch):
    tape, due, _ = await open_limit(venue)
    old = await submit(venue, order(quantity="2", limit_price="80"))
    before = await wallet(venue)
    owner = UUID(before["user"]["id"])
    tape.publish(1, 90)
    original = Exchange._cancel
    marker = uuid4()
    published = []
    async with sibling(venue) as (replica, _):
        bus = venue.app.state.replication

        async def flushed(self, *args, **kwargs):
            row = await original(self, *args, **kwargs)
            # Force both SQL and replication staging before rejecting the new leg.
            await self.session.flush()
            bus.stage_spot_owner(self.session.sync_session, marker)
            return row

        def committed(session):
            if session.bind is venue.app.state.db.engine.sync_engine and bus._changed:
                published.append(set(bus._changed))

        monkeypatch.setattr(Exchange, "_cancel", flushed)
        event.listen(Session, "after_commit", committed)
        try:
            change = edit(expected_limit_price="80", limit_price="80", quantity="500")
            result = await submit(venue, change, f"/{old['id']}/replace", status=400)
            assert result["error"]["code"] == "insufficient_usdt"
        finally:
            event.remove(Session, "after_commit", committed)
        assert published == [{owner}]
        await eventually(lambda: replica.state.replication.received == 1)
        assert bus.sent == 1
    final = await wallet(venue)
    pending, = final["active"]
    assert pending["id"] == old["id"] and Decimal(final["reserved"]) == Decimal("160.16")
    assert final["sequence"] == before["sequence"] + 1
    fill = final["history"]["entries"][0]
    assert fill["kind"] == "BUY" and fill["id"] == due["id"]
    await reconciled(venue)
