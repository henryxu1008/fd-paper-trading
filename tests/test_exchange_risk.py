"""Practice risk tests against the actual ledger and deterministic execution tape."""

import asyncio
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange import risk, service
from fd_paper_trading.paper_exchange.market import first_crossing
from fd_paper_trading.paper_exchange.rules import FUNDING_RATE
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.paper_exchange.tape import Frame
from test_paper_exchange import BASE, BTC, DAY, MONDAY, NOW, command, mailbox, manage, order, submit, venue, wallet


class Samples:
    """Committed sparse samples with predictable prices and executable sizes."""
    tick = 1
    name = "public"

    def __init__(self, v):
        self.v = v
        v.app.state.exchange_tape = self
        self.data = defaultdict(list)

    def publish(self, delay, mark, symbol="BTCUSDT", depth=1000):
        ts = self.v.clock.now = NOW + delay
        quote = Quote(symbol, Decimal(mark - 1), Decimal(mark + 1), ts)
        book = {"asks": [{"price": str(quote.ask), "quantity": depth}],
                "bids": [{"price": str(quote.bid), "quantity": depth}]}
        self.data[symbol].append(Frame(ts, Decimal(mark), quote, book, self.name))

    def frame(self, symbol, now):
        row = self.data[symbol][-1]
        return replace(row, tradable=now - row.at <= 5)

    async def replay(self, session, symbol, after, until):
        return [row for row in self.data[symbol] if after < row.at <= until]

    async def settle(self):
        user_id = UUID((await wallet(self.v))["user"]["id"])
        async with self.v.app.state.db.session_factory() as db:
            await Exchange(db, user_id, lambda: self.v.clock.now, self).synchronize()
            await db.commit()


def future(**params):
    return order(**{"product": "futures", "side": "LONG", "leverage": 10, "margin_mode": "cross",
                    "position_mode": "one_way", "quantity": "20", **params})


async def test_modes_and_direction_are_locked_by_pending_or_live_lots(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    pending = await submit(v, future(limit_price="995"))
    for change, code in (({"position_mode": "hedge"}, "mode_locked"),
                         ({"margin_mode": "isolated"}, "mode_locked"),
                         ({"side": "SHORT"}, "opposite_position")):
        assert (await submit(v, future(**change), status=409))["error"]["code"] == code
    tape.publish(1, 990, depth=5)
    await tape.settle()
    state = await wallet(v)
    assert len(state["active"]) == 2
    assert {t["position_mode"] for t in state["active"]} == {"one_way"}
    assert {t["margin_mode"] for t in state["active"]} == {"cross"}
    cancel = {"request_id": str(uuid4())}
    await submit(v, cancel, f"/{pending['id']}/cancel")
    conflict = await submit(v, future(side="SHORT"), status=409)
    assert conflict["error"]["code"] == "opposite_position"
    active = (await wallet(v))["active"][0]
    await submit(v, manage(amount="1"), f"/{active['id']}/margin", 409)
    await submit(v, manage(), f"/{active['id']}/close")
    assert not (await wallet(v))["active"]
    tape.publish(2, 1000)
    for side in ("LONG", "SHORT"):
        await submit(v, future(side=side, position_mode="hedge"))
    assert {t["side"] for t in (await wallet(v))["active"]} == {"LONG", "SHORT"}


async def test_concurrent_opposite_entries_serialize_and_mode_is_part_of_intent(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    orders = [future(side=side) for side in ("SHORT", "LONG")]
    results = await asyncio.gather(*(v.client.post(BASE + "/orders", json=p, headers=v.auth) for p in orders))
    assert sorted(r.status_code for r in results) == [200, 409]
    first = next(p for p, r in zip(orders, results) if r.status_code == 200)
    assert (await submit(v, first))["replayed"]
    wrong = await submit(v, {**first, "position_mode": "hedge"}, status=409)
    assert wrong["error"]["code"] == "idempotency_conflict"
    assert len((await wallet(v))["active"]) == 1


async def test_tier_cap_combines_pending_and_active_and_is_rechecked_on_gaps(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    first = await submit(v, future(side="SHORT", quantity="49", limit_price="1020", leverage=100))
    assert (await submit(v, future(side="SHORT", quantity="1"), status=409))["error"]["code"] == "risk_limit"
    tape.publish(1, 1100)
    await tape.settle()
    final = await wallet(v)
    assert final["history"]["entries"][0]["id"] == first["id"]
    assert final["history"]["entries"][0]["reason"] == "risk_limit"
    assert not final["active"] and Decimal(final["available"]) == 10000
    await submit(v, future(quantity="60", margin_mode="isolated", leverage=50))
    active = (await wallet(v))["active"][0]
    assert Decimal(active["maintenance_rate"]) == Decimal(".01")
    assert Decimal(active["liquidation_price"]).quantize(Decimal(".001")) == Decimal("1089.879")
    await submit(v, future(quantity="200", margin_mode="isolated", leverage=20), status=409)
    assert (await submit(v, future(quantity="9999", margin_mode="isolated", leverage=1), status=409))[
        "error"]["code"] == "risk_limit"


async def test_cross_loss_can_exceed_lot_cash_and_cannot_be_transferred_or_spent(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    pos = await submit(v, future())
    tape.publish(1, 900)
    await tape.settle()
    row = await wallet(v)
    active = row["active"][0]
    assert Decimal(active["unrealized_pnl"]) == -2020 < -Decimal(active["collateral"])
    assert Decimal(row["risk"]["cross_equity"]) == Decimal(row["equity"])
    assert Decimal(row["risk"]["cross_maintenance"]) == 90
    assert Decimal(row["risk"]["spendable"]) == Decimal(row["available"]) - 2020
    assert 500 < Decimal(active["liquidation_price"]) < 510
    for attempt in (
        command(v, "/assets", status=409, operation="transfer_out", amount="7000"),
        submit(v, order(quantity="7"), status=409),
        submit(v, future(quantity="75"), status=409),
    ):
        assert (await attempt)["error"]["code"] == "cross_margin"
    assert (await wallet(v))["sequence"] == row["sequence"]
    await submit(v, manage(quantity="5"), f"/{pos['id']}/close")
    partial = await wallet(v)
    assert Decimal(partial["available"]) < Decimal(row["available"])
    await submit(v, manage(), f"/{pos['id']}/close")
    final = await wallet(v)
    assert not final["active"] and final["risk"]["cross_ratio"] is None
    assert Decimal(final["pnl"]) == sum(Decimal(e["realized_pnl"]) for e in final["history"]["entries"][:2])


@pytest.mark.parametrize("reverse_ids", [False, True])
@pytest.mark.parametrize("short_first", [False, True])
async def test_same_time_cross_funding_nets_before_liquidation(venue, monkeypatch, short_first, reverse_ids):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    orders = [future(), future(symbol="ETHUSDT", side="SHORT")]
    if short_first:
        orders.reverse()
    ids = iter(sorted([uuid4(), uuid4()], reverse=reverse_ids))
    monkeypatch.setattr(service, "uuid4", lambda: next(ids))
    for item in orders:
        await submit(v, item)
    state = await wallet(v)
    assert Decimal(state["available"]) == 5984
    due = state["active"][0]["plan"]["next_funding"] - NOW
    # Before funding the shared buffer is 0.96. The 1.0208 debit alone
    # would breach, but both legs are due and the offsetting credit is 2.
    tape.publish(due, Decimal("510.40"))
    tape.publish(due, 1000, "ETHUSDT")
    await tape.settle()
    await tape.settle()
    final = await wallet(v)
    assert len(final["active"]) == 2
    metrics = final["risk"]
    assert Decimal(metrics["cross_equity"]) - Decimal(metrics["cross_maintenance"]) == Decimal("1.9392")
    funding = [e for e in final["history"]["entries"] if e["kind"] == "FUNDING"]
    assert sorted(Decimal(e["funding"]) for e in funding) == [Decimal("-1.0208"), 2]


@pytest.mark.parametrize("stage", ["before", "after", "protection"])
async def test_cross_funding_precedence_against_liquidation_and_protection(venue, stage):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    await submit(v, future(**({"stop_loss": "950"} if stage == "protection" else {})))
    await submit(v, future(symbol="ETHUSDT", side="SHORT"))
    due = (await wallet(v))["active"][0]["plan"]["next_funding"] - NOW
    tape.publish(due, Decimal({"before": "510.30", "after": "510.40", "protection": "900"}[stage]))
    tape.publish(due, 1000, "ETHUSDT")
    if stage == "after":
        # Negative ETH funding turns the short credit into another debit.
        tape.data["ETHUSDT"][-1].book["asks"][0]["quantity"] = 3000
    await tape.settle()
    state = await wallet(v)
    kinds = [e["kind"] for e in reversed(state["history"]["entries"]) if e["time"] == NOW + due]
    if stage == "protection":
        assert kinds == ["FUNDING", "FUNDING", "STOP_LOSS"]
        assert [t["side"] for t in state["active"]] == ["SHORT"]
    else:
        assert not state["active"]
        assert kinds == (["FUNDING"] * (2 if stage == "after" else 0) + ["LIQUIDATED", "LIQUIDATED"])


async def test_cross_liquidation_replays_first_breach_and_waits_for_depth(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    await submit(v, future())
    await submit(v, future(quantity="1", limit_price="100"))
    tape.publish(1, 500, depth=5)
    tape.publish(2, 980, depth=10)
    await tape.settle()
    state = await wallet(v)
    assert len(state["active"]) == 1
    row = state["active"][0]
    assert Decimal(row["quantity"]) == 5 and row["plan"]["exit"] == "LIQUIDATED"
    assert state["risk"]["warning"] and Decimal(state["risk"]["spendable"]) == 0
    tape.publish(3, 950, depth=5)
    await tape.settle()
    state = await wallet(v)
    history = state["history"]["entries"]
    assert not state["active"]
    exits = [row for row in history if row.get("reason") == "LIQUIDATED"]
    assert [e["time"] for e in exits] == [NOW + 3, NOW + 2, NOW + 1]
    assert Decimal(state["pnl"]) == sum(Decimal(e["realized_pnl"]) for e in exits)
    assert history[0]["kind"] == "LIQUIDATED" and any(e["kind"] == "CANCEL" for e in history)
    notices = (await mailbox(v, category="risk"))["items"]
    assert [e["kind"] for e in notices] == ["LIQUIDATED", "LIQUIDATION_PARTIAL", "LIQUIDATION_PARTIAL"]
    assert [Decimal(e["remaining"]) for e in notices] == [0, 5, 15]


async def test_liquidation_without_depth_is_announced_once_then_reports_fills(venue):
    tape = Samples(venue)
    tape.publish(0, 1000)
    opened = await submit(venue, future(quantity="2", margin_mode="isolated"))
    for elapsed in (1, 2):
        tape.publish(elapsed, 800, depth=0)
        await tape.settle()
    waiting, = (await mailbox(venue, category="risk"))["items"]
    assert waiting["kind"] == "LIQUIDATION_WAITING" and waiting["time"] == NOW + 1
    assert waiting["trade_id"] == opened["id"] and Decimal(waiting["remaining"]) == 2
    for elapsed in (3, 4):
        tape.publish(elapsed, 800, depth=1)
        await tape.settle()
        await tape.settle()
    done, part, original = (await mailbox(venue, category="risk"))["items"]
    assert original == waiting
    assert done["kind"] == "LIQUIDATED" and part["kind"] == "LIQUIDATION_PARTIAL"
    assert part["reason"] == "LIQUIDATED" and Decimal(part["quantity"]) == Decimal(part["remaining"]) == 1
    assert Decimal(done["remaining"]) == 0


@pytest.mark.parametrize("margin", ["isolated", "cross"])
async def test_exit_after_friday_partial_fill_skips_frozen_weekend_book(venue, monkeypatch, margin):
    v = venue
    saturday = MONDAY + 5 * DAY
    v.clock.now = saturday - 10
    opened = await submit(v, future(symbol="AAPLUSD", quantity="150", margin_mode=margin, quoted_at=v.clock.now))
    v.clock.advance(6)
    await submit(v, manage(take_profit="326.81", quoted_at=v.clock.now), f"/{opened['id']}/protect")
    v.clock.advance(2)
    await v.app.state.exchange_sweeper.sweep()
    row, = (await wallet(v))["active"]
    assert row["plan"]["exit"] == "TAKE_PROFIT" and Decimal(row["quantity"]) == Decimal("38.657873")
    event = Exchange._event
    calls = []

    async def timed(self, book, trade, frame, reason):
        calls.append(frame.at)
        assert len(calls) <= 2
        return await event(self, book, trade, frame, reason)

    monkeypatch.setattr(Exchange, "_event", timed)
    v.clock.advance(2 * DAY)
    await v.app.state.exchange_sweeper.sweep()
    assert not calls and (await wallet(v))["active"][0]["quantity"] == row["quantity"]
    v.clock.advance(2)
    await v.app.state.exchange_sweeper.sweep()
    final = await wallet(v)
    assert calls == [saturday + 2 * DAY] and not final["active"]
    funded = [e for e in final["history"]["entries"] if e["kind"] == "FUNDING"]
    # No charges during closure. Monday's first tradable tick is also a funding boundary.
    assert [e["time"] for e in funded] == [saturday + 2 * DAY]
    assert Decimal(funded[0]["quantity"]) == Decimal(row["quantity"])
    exits = [e for e in final["history"]["entries"] if e.get("reason") == "TAKE_PROFIT"]
    assert len(exits) == 2 and sum(Decimal(e["quantity"]) for e in exits) == 150


async def test_stale_pool_freezes_new_spending_but_allows_risk_reduction(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    await submit(v, future())
    second = await submit(v, future(symbol="ETHUSDT"))
    tape.publish(7, 1000, "ETHUSDT")
    state = await wallet(v)
    assert state["risk"]["stale"] and Decimal(state["risk"]["spendable"]) == 0
    r = await command(v, "/assets", operation="transfer_out", amount="1", status=409)
    assert r["error"]["code"] == "risk_stale"
    await submit(v, manage(), f"/{second['id']}/close")
    assert len((await wallet(v))["active"]) == 1


async def test_cross_gap_only_caps_the_combined_book_once(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    await submit(v, future())
    await submit(v, future(symbol="ETHUSDT"))
    # Only BTC is executable on the trigger tick. Its loss consumes the
    # free balance and part of the other lot's collateral.
    tape.publish(1, 400)
    await tape.settle()
    pending = await wallet(v)
    assert Decimal(pending["available"]) == 0
    assert Decimal(pending["risk"]["cross_offset"]) > 0
    assert pending["active"][0]["plan"]["exit"] == "LIQUIDATED"
    assert (await v.client.get(BASE + "/accounting", headers=v.auth)).json()["ok"]
    [deferred] = [e for e in (await mailbox(v, category="risk"))["items"] if e["symbol"] == "ETHUSDT"]
    assert deferred["kind"] == "LIQUIDATION_WAITING" and deferred["time"] == NOW + 1
    tape.publish(2, 1000, "ETHUSDT")
    await tape.settle()
    final = await wallet(v)
    assert not final["active"]
    assert Decimal(final["available"]) == 0
    assert Decimal(final["history"]["entries"][0]["fee"]) == 0
    assert sum(Decimal(row["realized_pnl"]) for row in final["history"]["entries"][:2]) == -10000
    assert (await v.client.get(BASE + "/accounting", headers=v.auth)).json()["ok"]
    assert (await v.client.post(BASE + "/accounting/reconcile", headers=v.auth)).json()["ok"]


async def test_profitable_hedge_backs_a_realized_loss_until_both_lots_are_closed(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    losing = await submit(v, future())
    winning = await submit(v, future(symbol="ETHUSDT"))
    tape.publish(1, 600)
    tape.publish(1, 1500, "ETHUSDT")
    await submit(v, manage(), f"/{losing['id']}/close")
    state = await wallet(v)
    assert Decimal(state["available"]) == 0
    assert Decimal(state["risk"]["cross_offset"]) > 0
    assert not state["risk"]["warning"]
    assert Decimal(state["active"][0]["unrealized_pnl"]) == 9980
    await submit(v, manage(), f"/{winning['id']}/close")
    final = await wallet(v)
    assert not final["active"]
    assert Decimal(final["risk"]["cross_offset"]) == 0
    assert Decimal(final["pnl"]) == sum(Decimal(r["realized_pnl"]) for r in final["history"]["entries"][:2])


async def test_an_automatic_gap_fill_cannot_spend_another_markets_cross_margin(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    await submit(v, future())
    before = await wallet(v)
    await submit(v, order(quantity="1", symbol="ETHUSDT", stop_price="1050"))
    tape.publish(1, 900)
    tape.publish(1, 6500, "ETHUSDT")
    await tape.settle()
    final = await wallet(v)
    assert final["history"]["entries"][0]["reason"] == "cross_margin"
    assert not final["holdings"] and Decimal(final["reserved"]) == 0
    assert final["available"] == before["available"]


async def test_synthetic_cross_replay_uses_same_earliest_price_as_the_tape(venue):
    v = venue
    await command(v, "/assets", operation="transfer_out", amount="9940")
    await submit(v, future(side="SHORT", quantity="0.1", leverage=100))
    active = (await wallet(v))["active"][0]
    until = NOW + 3600 * 5
    hit = first_crossing(BTC, NOW, until, Decimal(active["liquidation_price"]), below=False)
    assert hit
    v.clock.now = until
    await v.app.state.exchange_sweeper.sweep()
    final = await wallet(v)
    assert final["history"]["entries"][0]["time"] == hit
    assert final["history"]["entries"][0]["kind"] == "LIQUIDATED"


async def test_variable_funding_uses_settlement_depth_and_is_only_charged_once(venue):
    v = venue
    assert risk.funding_rate(None) == risk.funding_rate({"bids": [], "asks": []}) == FUNDING_RATE
    assert risk.funding_rate({"bids": [{"quantity": 1}], "asks": [{"quantity": 9}]}) == Decimal("-0.00022")
    rates = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()["rules"]
    assert rates["risk_tiers"] == risk.tiers()
    await submit(v, future(quantity="0.002"))
    row = (await wallet(v))["active"][0]
    assert row["funding_rate"] == rates["funding_rate"]
    v.clock.now = row["plan"]["next_funding"]
    await v.app.state.exchange_sweeper.sweep()
    await v.app.state.exchange_sweeper.sweep()
    entries = (await wallet(v))["history"]["entries"]
    posted = [e for e in entries if e["kind"] == "FUNDING"]
    book = v.app.state.exchange_tape.frame(BTC.symbol, v.clock.now).book
    assert len(posted) == 1 and Decimal(posted[0]["funding_rate"]) == risk.funding_rate(book)
    assert posted[0]["funding_rate"] != row["funding_rate"]
    assert Decimal(posted[0]["funding"]) < 0
