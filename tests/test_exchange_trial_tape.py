"""Offline trial quotes, execution, evidence and restart boundaries."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import archive, copying, market, replay_window
from fd_paper_trading.paper_exchange.catalogue import PAIRS
from fd_paper_trading.paper_exchange.data_quality import recording_quality
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import Entry, RecordedQuote
from fd_paper_trading.paper_exchange.public_data import CRYPTO, PublicData, parse_book
from fd_paper_trading.paper_exchange.tape import session_open
from fd_paper_trading.paper_exchange.trial_quotes import FX as FX_TICKERS, XYZ, TrialPublicData
from fd_paper_trading.paper_exchange.trial_tape import TrialTape
from test_paper_exchange import BASE, MONDAY, NOW, command, order, submit, venue, wallet

BTC, GOLD, STOCK, FX = "BTCUSDT", "XAUUSD", "AAPLUSD", "EURUSD"


class Reader(PublicData):
    """Deterministic input on the same seam as the production public reader."""

    def __init__(self):
        super().__init__(SimpleNamespace(tickers={GOLD: "xyz:GOLD", STOCK: "xyz:AAPL", FX: "EUR/USD"}))
        self.generations = {"binance_spot": 1, "hyperliquid_xyz": 2, "gtrade_fx": 3}

    def source_for(self, symbol):
        return "binance_spot" if symbol in CRYPTO else "gtrade_fx" if symbol == FX else "hyperliquid_xyz"

    def connection_for(self, symbol):
        return self.generations[self.source_for(symbol)]

    def publish(self, symbol, at=NOW, price=100, **changes):
        row = dict(source=self.source_for(symbol), reference=self.reference_provider.tickers.get(symbol),
                   observed_at=at, received_at=at, connection=self.connection_for(symbol), price=str(price))
        if symbol == FX:
            row["simulated_depth"] = True
        else:
            row["book"] = parse_book(dict(bids=[[price - 1, 2]], asks=[[price + 1, 2]]))
            row["depth_event_ms"] = at * 1000
        self.references[symbol] = (row | changes, None)


def session():
    return Mock(commit=AsyncMock(), scalars=AsyncMock())


async def test_trial_provider_contract_keeps_real_books_and_price_only_execution_separate():
    data = TrialPublicData()
    tape = TrialTape(data=data)
    at = MONDAY + 16 * 3600
    data._receive("spot", {"stream": "btcusdt@ticker", "data": {
        "E": at * 1000, "c": "70000", "o": "69000", "h": "70100", "l": "68900", "v": "100",
    }}, at)
    data._receive("spot", {"stream": "btcusdt@depth20", "data": {
        "lastUpdateId": at, "bids": [["69999", "2"]], "asks": [["70001", "1"]],
    }}, at)
    data._receive("xyz", [{
        "coin": XYZ[GOLD], "time": at * 1000,
        "levels": [[{"px": "3799", "sz": "5"}], [{"px": "3801", "sz": "4"}]],
    }], at)
    data._receive("fx", [{
        "market": FX_TICKERS[FX], "updatedAt": at * 1000, "mark": "1.13", "index": "1.1301",
    }], at)
    assert await tape.record(session(), at) == 3
    assert set(CRYPTO) | set(XYZ) | set(FX_TICKERS) == set(PAIRS) - {"XGUSD"}
    feeds = tape.feed_health(at)
    assert {feed: counts["expected"] for feed, counts in feeds.items()} == {
        "binance_spot": len(CRYPTO), "hyperliquid_xyz": len(XYZ), "gtrade_fx": len(FX_TICKERS),
    }
    assert all(f["fresh"] == 1 for f in feeds.values())
    snap = await tape.snapshot(at, PAIRS[GOLD], "1m", 20)
    assert snap["detail"]["book_kind"] == "public" and snap["detail"]["book"]["asks"][0]["quantity"] == 4
    assert tape.frame(BTC, at).quote.ask == 70001 and tape.frame(GOLD, at).quote.bid == 3799
    assert tape.frame(FX, at).mark == Decimal("1.13")
    data._lost("xyz")
    assert not tape.frame(GOLD, at).tradable and tape.frame(BTC, at).tradable and tape.frame(FX, at).tradable
    data._lost("fx")
    data._receive("fx", [{
        "market": FX_TICKERS[FX], "updatedAt": (at + 1) * 1000, "mark": "1.13", "index": "1.1301",
    }], at + 12)
    await tape.record(session(), at + 12)
    assert not tape.frame(FX, at + 12).tradable
    assert not tape.replayable(FX, *tape.latest[FX])


async def test_trial_quotes_have_no_synthetic_marks_bars_or_unknown_market_substitutions(monkeypatch):
    data = Reader()
    tape = TrialTape(data=data)
    monkeypatch.setattr(market, "price_at", Mock(side_effect=AssertionError("synthetic mark")))
    monkeypatch.setattr(market, "candles", Mock(side_effect=AssertionError("synthetic chart")))
    assert tape.trust_env is False
    snapshot = await tape.snapshot(NOW, PAIRS[BTC], "1m", 20)
    assert snapshot["source"] == "trial_quotes"
    rows = {r["symbol"]: r for r in snapshot["markets"]}
    assert set(rows) == set(PAIRS) - {"XGUSD"}
    assert rows[GOLD]["reference"] == "xyz:GOLD" and rows[GOLD]["quality"] == "waiting"
    assert rows["XAGUSD"]["quality"] == "unavailable"
    assert not any(r["open"] or r["observed_at"] for r in rows.values())
    assert not snapshot["detail"]["candles"] and not snapshot["detail"]["book"]["asks"]
    with pytest.raises(APIError):
        await tape.snapshot(NOW, PAIRS["XGUSD"], "1m", 20)
    with pytest.raises(APIError):
        tape.frame(BTC, NOW)

    for symbol in (BTC, GOLD, STOCK):
        data.publish(symbol)
    data.publish(FX, price="1.057912")
    assert await tape.record(session(), NOW) == 4
    assert not session_open(tape, PAIRS[STOCK], NOW)
    assert session_open(tape, PAIRS[STOCK], MONDAY + 16 * 3600)
    assert not tape.frame(STOCK, NOW).tradable
    for symbol in (BTC, GOLD, FX, STOCK):
        snap = await tape.snapshot(NOW, PAIRS[symbol], "1m", 20)
        row = next(r for r in snap["markets"] if r["symbol"] == symbol)
        detail = snap["detail"]
        frame = tape.frame(symbol, NOW)
        assert detail["book"] == frame.book
        assert detail["book_kind"] == ("simulated" if symbol == FX else "public")
        assert detail["source"] == row["source"] == data.source_for(symbol)
        assert Decimal(row["price"]) == frame.mark
        assert row["volume"] is row["high"] is row["low"] is row["change_pct"] is None
        assert not detail["candles"] and not detail["trades"]
        assert tape.completed(symbol, NOW, 10) == []
    assert tape.frame(FX, NOW).mark == Decimal("1.057912")
    assert tape.frame(FX, NOW).quote.ask == Decimal("1.0580")
    assert tape.frame(FX, NOW).quote.ts_event == 0
    assert tape.frame(GOLD, NOW).quote.ask == 101
    assert archive.window(tape, BTC, "1d", 0, 0).source == "binance_spot"
    with pytest.raises(APIError, match="No historical"):
        archive.window(tape, STOCK, "1d", 0, 0)


async def test_trial_source_health_staleness_reconnect_and_committed_depth_only():
    data = Reader()
    tape = TrialTape(data=data)
    for symbol in (BTC, GOLD, STOCK, FX):
        data.publish(symbol)
    db = session()
    assert await tape.record(db, NOW) == 4
    feeds = tape.feed_health(NOW)
    assert feeds["hyperliquid_xyz"] == dict(expected=1, closed=1, fresh=1, stale=0)
    assert feeds["binance_spot"]["fresh"] == 1 and feeds["gtrade_fx"]["fresh"] == 1
    assert tape.frame(GOLD, NOW + 5).tradable
    assert not tape.frame(GOLD, NOW + 6).tradable
    assert tape.frame(FX, NOW + 10).tradable
    assert not tape.frame(FX, NOW + 11).tradable
    data.generations["hyperliquid_xyz"] += 1
    assert tape.feed_health(NOW)["hyperliquid_xyz"]["stale"] == 1
    assert tape.frame(BTC, NOW).tradable
    assert not tape.frame(GOLD, NOW).tradable
    data.publish(GOLD, NOW + 1)
    db.commit.side_effect = RuntimeError("rollback")
    with pytest.raises(RuntimeError):
        await tape.record(db, NOW + 1)
    assert not tape.frame(GOLD, NOW + 1).tradable
    # A changed venue or contract, missing depth and stale socket cannot authorize a fill.
    for changes in (dict(source="local_synthetic"), dict(reference="xyz:OTHER"), dict(book={}),
                    dict(simulated_depth=True), dict(connection=2)):
        data.publish(GOLD, NOW + 1, **changes)
        assert await tape.record(session(), NOW + 1) == 0
    data.publish(GOLD, NOW + 2)
    assert await tape.record(session(), NOW + 2) == 1
    assert tape.frame(GOLD, NOW + 2).tradable


async def test_trial_paper_orders_stale_cancellation_and_pinned_replay(venue, monkeypatch):
    v = venue
    data = Reader()
    state = v.app.state
    tape = state.exchange_tape = TrialTape(data=data)
    sessions = state.db.session_factory
    data.publish(GOLD)
    data.publish(BTC)
    async with sessions() as db:
        await tape.record(db, NOW)
    pending = await submit(v, order(symbol=GOLD, quantity="1", limit_price="95"))
    cancel = await submit(v, order(quantity="1", limit_price="90"))
    v.clock.now = NOW + 6
    await submit(v, order(symbol=GOLD, quantity="1", quoted_at=v.clock.now), status=409)
    await submit(v, {"request_id": str(uuid4())}, f"/{cancel['id']}/cancel")
    # Simulate retained rows from another mapping and a late delivery. Neither
    # may touch a live order, even when the recorded flag alone says executable.
    before = tape.latest[GOLD][1]
    async with sessions.begin() as db:
        for dt, wrong in ((1, dict(reference="xyz:OTHER")), (2, dict(source="local_synthetic")),
                          (3, dict(observed_at=NOW - 10))):
            crossed = parse_book(dict(bids=[[80, 2]], asks=[[81, 2]]))
            row = dict(before, price="80", book=crossed, received_at=NOW + dt, observed_at=NOW + dt)
            db.add(RecordedQuote(symbol=GOLD, at=NOW + dt, data=row | wrong))
    v.clock.now = NOW + 15
    data.publish(GOLD, v.clock.now, price=92)
    async with sessions() as db:
        await tape.record(db, v.clock.now)
    monkeypatch.setattr(replay_window, "PAGE_SIZE", 1)
    assert await state.exchange_sweeper.sweep() == (1, 0)
    assert not (await wallet(v))["active"]
    async with sessions() as db:
        entry = await db.scalar(select(Entry).where(Entry.kind == "BUY"))
        assert str(entry.trade_id) == pending["id"]
        assert entry.occurred_at == NOW + 15 and entry.detail["source"] == "hyperliquid_xyz"
        assert Decimal(entry.detail["price"]) == 93
    page = (await v.client.get(BASE + "/replay", params={"symbol": GOLD})).json()
    assert page["source"] == "hyperliquid_xyz"
    assert [s["time"] for s in page["samples"]] == [NOW, NOW + 15]
    quality = await recording_quality(sessions, tape, GOLD, 1, NOW + 18, None)
    assert (quality["source"], quality["reference"], quality["step"]) == ("hyperliquid_xyz", "xyz:GOLD", 3)
    assert quality["expected"] == 20
    assert quality["observed"] == 3 and quality["usable"] == 2
    await tape.restore(v.app)
    assert tape.frame(GOLD, v.clock.now).mark == 92
    assert not tape.frame(GOLD, v.clock.now).tradable


async def test_trial_restart_cannot_transfer_orders_to_a_different_contract(venue):
    v = venue
    state = v.app.state
    normal = state.exchange_tape = TrialTape(data=Reader())
    normal.data.publish(GOLD)
    assert await normal.publish(v.app, NOW) == 1
    resting = await submit(v, order(symbol=GOLD, quantity="1", limit_price="95"))
    reader = Reader()
    reader.reference_provider.tickers[GOLD] = "xyz:OTHER"
    changed = state.exchange_tape = TrialTape(data=reader)
    await changed.restore(v.app)
    v.clock.advance(1)
    reader.publish(GOLD, v.clock.now, price=80)
    reader.publish(BTC, v.clock.now)
    assert await changed.publish(v.app, v.clock.now) == 1
    assert changed.frame(BTC, v.clock.now).tradable
    assert changed.frame(GOLD, v.clock.now).mark == 100
    assert not changed.frame(GOLD, v.clock.now).tradable
    page = await changed.snapshot(v.clock.now, PAIRS[GOLD], "1m", 20)
    row = next(m for m in page["markets"] if m["symbol"] == GOLD)
    assert row["quality"] == "anomaly" and not row["observed_at"]
    assert not page["detail"]["book"]["asks"]
    await submit(v, {"request_id": str(uuid4())}, f"/{resting['id']}/cancel")
    assert Decimal((await wallet(v))["available"]) == 10000


@pytest.mark.parametrize("side,interrupt", [("BUY", "disconnect"), ("SELL", "expire"), ("BUY", "new_book")])
async def test_trial_copy_revalidates_after_signal_without_spending_the_bar(venue, monkeypatch, side, interrupt):
    v = venue
    reader = Reader()
    tape = v.app.state.exchange_tape = TrialTape(data=reader)
    sweep = v.app.state.exchange_sweeper.sweep
    end = (NOW // STEP + 1) * STEP

    async def publish():
        reader.publish(BTC, v.clock.now)
        await tape.publish(v.app, v.clock.now)

    async def example(_tape, _leader, bar):
        if bar == end and v.clock.now == end:
            if interrupt == "disconnect":
                reader.generations["binance_spot"] += 1
            elif interrupt == "expire":
                v.clock.advance(6)
            else:
                v.clock.advance(1)
                await publish()
        return dict(template="sma_cross", delta="1", position="0" if bar == end and side == "SELL" else "1")

    monkeypatch.setattr(copying, "example", example)
    await publish()
    await command(v, "/copies", leader="atlas", budget="500", fixed="100", quoted_at=NOW, mirror=side == "SELL")
    before = await wallet(v)
    v.clock.now = end
    await publish()
    assert await sweep() == (1, 0)
    waiting = await wallet(v)
    assert waiting["sequence"] == before["sequence"]
    plan = waiting["copies"][0]
    assert plan["diagnostics"][0]["reason"] == "FEED_STALE"
    for field in ("last_bar", "status", "quantity", "cash", "fees", "fills"):
        assert plan[field] == before["copies"][0][field]
    v.clock.advance(1)
    await publish()
    assert await sweep() == (1, 0)
    await sweep()
    filled = await wallet(v)
    assert filled["sequence"] == before["sequence"] + 1
    assert filled["copies"][0]["last_bar"] == end
    entry = filled["history"]["entries"][0]
    assert entry["kind"] == "COPY_" + side and entry["time"] == v.clock.now
