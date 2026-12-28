"""Recorded replay must preserve time/price priority while bounding reads and frame visits."""
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import replay_window
from fd_paper_trading.paper_exchange.models import RecordedQuote, Trade
from fd_paper_trading.paper_exchange.recording import RecordedTape
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_risk import Samples, future
from test_paper_exchange import NOW, order, submit, user, venue, wallet


@pytest.mark.parametrize("size", [900, 1800, 3600])
def test_one_match_per_sample_does_not_rescan_the_consumed_prefix(size):
    class Counted(list):
        visits = 0

        def __getitem__(self, index):
            self.visits += 1
            return super().__getitem__(index)

    rows = Counted(SimpleNamespace(at=i) for i in range(1, size + 1))
    window = replay_window.ReplayWindow({"BTCUSDT": rows})
    trade = SimpleNamespace(symbol="BTCUSDT", id=1, checked_at=0)
    for i in range(1, size + 1):
        # Each MATCH consumes one frame and reschedules the same pending order.
        assert next(window.after(trade)).at == i
        trade.checked_at = i
    assert list(window.after(trade)) == []
    assert size <= rows.visits <= size + size.bit_length()
    # A cross breach can invalidate a previously queued, later event.
    trade.checked_at = 2
    assert next(window.after(trade)).at == 3


async def test_streamed_ticks_keep_partial_fill_fifo(venue, monkeypatch):
    v = venue
    reference = await user(v.client)
    market = Samples(v)
    market.publish(0, 110)
    for auth in (v.auth, reference):
        await submit(v, order(limit_price="100", quantity="2.5", display_quantity="1"), auth=auth)
        await submit(v, order(limit_price="100", quantity="1"), auth=auth)
    factories = v.app.state.db.session_factory
    archived = RecordedTape()
    monkeypatch.setattr(replay_window, "PAGE_SIZE", 1)
    for i in range(1, 5):
        market.publish(i, 99, depth=1)
        row = market.frame("BTCUSDT", NOW + i)
        data = dict(executable=True, source="binance_spot", price="99", book=row.book,
                    received_at=row.at, depth_event_ms=row.at * 1000)
        archived.latest["BTCUSDT"] = (row.at, data)
        async with factories.begin() as db:
            db.add(RecordedQuote(symbol="BTCUSDT", at=row.at, data=data))
        await market.settle()
    # The same snapshot is consumed via the recorded server cursor by the other owner.
    uid = UUID((await wallet(v, reference))["user"]["id"])
    async with factories.begin() as db:
        await Exchange(db, uid, v.clock, archived).synchronize()
        assert all(t.status != "PENDING" for t in await db.scalars(select(Trade).where(Trade.user_id == uid)))

    async def fills(auth):
        state = await wallet(v, auth)
        return state["available"], [(e["time"], e["quantity"], e["fee"], e["balance"], bool(e.get("parent_id")))
                                    for e in reversed(state["history"]["entries"]) if e["kind"] == "BUY"]

    expected = await fills(v.auth)
    assert len(expected[1]) == 4
    assert await fills(reference) == expected


async def test_same_tick_cross_funding_stays_atomic_across_streamed_pages(venue, monkeypatch):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 1000, "ETHUSDT")
    await submit(v, future())
    await submit(v, future(symbol="ETHUSDT", side="SHORT"))
    account = await wallet(v)
    uid = UUID(account["user"]["id"])
    due = account["active"][0]["plan"]["next_funding"]
    archive = RecordedTape()
    monkeypatch.setattr(replay_window, "PAGE_SIZE", 1)
    async with v.app.state.db.session_factory.begin() as db:
        for ts, mark in ((NOW + 1, 1000), (due, 510.4)):
            for symbol, price in (("BTCUSDT", mark), ("ETHUSDT", 1000)):
                book = {"asks": [{"price": str(price + 1), "quantity": 1000}],
                        "bids": [{"price": str(price - 1), "quantity": 1000}]}
                data = dict(executable=True, source="binance_spot", price=str(price), book=book,
                            received_at=ts, depth_event_ms=ts * 1000)
                archive.latest[symbol] = (ts, data)
                db.add(RecordedQuote(symbol=symbol, at=ts, data=data))
        # This row would immediately breach the cross pool if it were replayed.
        db.add(RecordedQuote(symbol="BTCUSDT", at=NOW + 2, data={**data, "price": "100", "executable": False}))
    v.clock.now = due
    async with v.app.state.db.session_factory.begin() as db:
        _, _, active = await Exchange(db, uid, v.clock, archive).synchronize()
        assert len(active) == 2
    entries = (await wallet(v))["history"]["entries"]
    assert [e["kind"] for e in entries if e["time"] == due] == ["FUNDING", "FUNDING"]
