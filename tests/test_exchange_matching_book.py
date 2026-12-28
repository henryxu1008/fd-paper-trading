"""Offline price/time, depth conservation and transactional cancellation."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.errors import APIError
from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange.matching import quote_depth, walk
from fd_paper_trading.paper_exchange.models import Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.paper_exchange.tape import Frame
from test_exchange_advanced import reconciled
from test_exchange_risk import Samples, future
from test_paper_exchange import NOW, order, submit, user, venue, wallet


SYMBOL = "BTCUSDT"


@pytest.mark.parametrize("buy", [True, False])
def test_walk_conserves_each_price_across_probes_aliases_and_partial_fills(buy):
    wallet = Wallet()
    prices = [101, 102, 103] if buy else [99, 98, 97]
    levels = [dict(price=str(px), quantity="0.500001") for px in prices]
    frame = Frame(NOW, Decimal(100), Quote(SYMBOL, Decimal(99), Decimal(101), NOW),
                  {"asks" if buy else "bids": levels}, "public")
    target = Decimal("0.750001")
    probe, _ = quote_depth(wallet, frame, buy, target)
    assert wallet.liquidity is None
    first = walk(wallet, frame, buy, target)
    assert first == probe
    assert first.fills == [(Decimal(prices[0]), Decimal("0.500001")), (Decimal(prices[1]), Decimal("0.25"))]
    for row in levels:
        row["price"] += ".000"
    second = walk(wallet, frame, buy, target, Decimal(prices[1]))
    assert second.status == "PARTIALLY_FILLED"
    assert second.fills == [(Decimal(prices[1]), Decimal("0.250001"))]
    recorded = wallet.liquidity[SYMBOL + (":ask" if buy else ":bid")]["sizes"]
    assert recorded[levels[1]["price"]] == "0.500001"
    assert len(recorded) == 2
    third = walk(wallet, frame, buy, target)
    assert third.fills == [(Decimal(prices[2]), Decimal("0.500001"))]
    assert sum(fill.filled_quantity for fill in (first, second, third)) == Decimal("1.500003")
    assert not walk(wallet, frame, buy, target).filled_quantity
    previous = wallet.liquidity
    assert not walk(wallet, replace(frame, at=NOW - 1), buy, target).filled_quantity
    assert wallet.liquidity is previous
    assert not walk(wallet, frame, buy, target).filled_quantity


@pytest.mark.parametrize("price, quantity", [("101.00", 1), ("100", 1), ("102", -1), ("102", "NaN")])
def test_bad_l2_cannot_commit_partial_consumption(price, quantity):
    wallet = Wallet()
    levels = [dict(price="101", quantity=1), dict(price=price, quantity=quantity)]
    frame = Frame(NOW, Decimal(100), Quote(SYMBOL, Decimal(99), Decimal(101), NOW), {"asks": levels}, "public")
    with pytest.raises(APIError, match="Invalid price or size"):
        walk(wallet, frame, True, Decimal("2"))
    assert wallet.liquidity is None


async def test_shared_price_time_priority_and_private_projection(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    low = await submit(v, future(quantity="1", limit_price="99", margin_mode="isolated"))
    first = await submit(v, order(quantity="3", limit_price="100", display_quantity="1"))
    second = await submit(v, future(quantity="1", limit_price="100", margin_mode="isolated"))
    initial = await wallet(v)
    queue = initial["matching"][SYMBOL]["queue"]
    assert [row["id"] for row in queue] == [first["id"], second["id"], low["id"]]
    assert [Decimal(row["ahead"]) for row in queue] == [0, 1, 2]
    assert [Decimal(row["visible"]) for row in queue] == [1, 1, 1]
    assert (await wallet(v, await user(v.client)))["matching"] == {}
    tape.publish(1, 98, depth=1)
    await tape.settle()
    state = await wallet(v)
    page = await v.app.state.exchange_feed.account(UUID(state["user"]["id"]), NOW + 1, stream=True)
    assert page["matching"] == state["matching"]
    book = state["matching"][SYMBOL]
    assert book["asks"]["at"] == NOW + 1 and Decimal(book["asks"]["sizes"]["99"]) == 1
    assert [row["id"] for row in book["queue"]] == [second["id"], first["id"], low["id"]]
    assert Decimal(state["holdings"][0]["quantity"]) == 1
    tape.publish(2, 98, depth=1)
    await tape.settle()
    state = await wallet(v)
    active = [row for row in state["active"] if row["status"] == "ACTIVE"]
    assert [row["id"] for row in active] == [second["id"]]
    tape.publish(3, 110)
    assert "asks" not in (await wallet(v))["matching"][SYMBOL]
    await reconciled(v)


async def test_sell_and_short_take_bids_lowest_limit_first_without_crossing_own_bid(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    await submit(v, order(quantity="1"))
    short = await submit(v, future(side="SHORT", quantity="1", limit_price="101", margin_mode="isolated"))
    sale = await submit(v, order(side="SELL", quantity="1", limit_price="100"))
    bid = await submit(v, order(quantity="1", limit_price="100"))
    page = await wallet(v)
    queue = page["matching"][SYMBOL]["queue"]
    assert [row["id"] for row in queue] == [sale["id"], short["id"], bid["id"]]
    assert [Decimal(row["ahead"]) for row in queue] == [0, 1, 0]
    tape.publish(1, 102, depth=1)
    await tape.settle()
    page = await wallet(v)
    assert not page["holdings"] and page["history"]["entries"][0]["kind"] == "SELL"
    assert [row["id"] for row in page["matching"][SYMBOL]["queue"]] == [short["id"], bid["id"]]
    assert Decimal(page["matching"][SYMBOL]["bids"]["sizes"]["101"]) == 1
    await reconciled(v)


async def test_trigger_rejoins_behind_resting_limit_with_identical_catch_up(venue):
    v = venue
    other = await user(v.client)
    tape = Samples(v)
    tape.publish(0, 100)
    owners = []
    for auth in (v.auth, other):
        stop = await submit(v, order(quantity="1", limit_price="100", stop_price="103"), auth=auth)
        prior = await submit(v, order(quantity="2", limit_price="100"), auth=auth)
        page = await wallet(v, auth)
        assert [row["id"] for row in page["matching"][SYMBOL]["queue"]] == [prior["id"]]
        owners.append((UUID(page["user"]["id"]), stop["id"], prior["id"]))
    tape.publish(1, 103)
    await tape.settle()
    queued = (await wallet(v))["matching"][SYMBOL]["queue"]
    assert [row["id"] for row in queued] == [owners[0][2], owners[0][1]]
    for i in (2, 3):
        tape.publish(i, 99, depth=1)
        await tape.settle()
    async with v.app.state.db.session_factory.begin() as db:
        await Exchange(db, owners[1][0], v.clock, tape).synchronize()
    signatures = []
    for auth, (_, stop, _) in zip((v.auth, other), owners, strict=True):
        page = await wallet(v, auth)
        assert [row["id"] for row in page["active"]] == [stop]
        assert Decimal(page["holdings"][0]["quantity"]) == 2
        signatures.append([(entry["sequence"], entry["kind"], entry["time"], entry["amount"],
                            entry["balance"], entry.get("quantity"), entry.get("price"))
                           for entry in page["history"]["entries"]])
    assert signatures[0] == signatures[1]
    await reconciled(v)


async def test_zero_twap_tip_and_simulated_queue_are_distinct_from_own_volume(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100, depth=2)
    await submit(v, order(quantity="2", limit_price="101", twap_interval=5, twap_slices=2))
    first = await submit(v, order(quantity="1", limit_price="99", queue=True))
    second = await submit(v, order(quantity="1", limit_price="99", queue=True))
    rows = (await wallet(v))["matching"][SYMBOL]["queue"]
    assert [row["id"] for row in rows] == [first["id"], second["id"]]
    assert [Decimal(row["ahead"]) for row in rows] == [0, 1]
    assert [Decimal(row["external"]) for row in rows] == [2, 2]
    tape.publish(1, 98, depth=1)
    await tape.settle()
    state = await wallet(v)
    assert [Decimal(row["external"]) for row in state["matching"][SYMBOL]["queue"]] == [1, 1]
    assert Decimal(state["holdings"][0]["quantity"]) == 1


async def test_cancel_racing_fill_releases_only_residual_once(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    pending = await submit(v, order(quantity="2", limit_price="100"))
    path, cmd = f"/{pending['id']}/cancel", {"request_id": str(uuid4())}
    tape.publish(1, 99, depth=1)
    await asyncio.gather(tape.settle(), submit(v, cmd, path))
    assert (await submit(v, cmd, path))["replayed"]
    state = await wallet(v)
    assert not state["active"] and Decimal(state["reserved"]) == 0
    assert [row["kind"] for row in state["history"]["entries"]] == ["CANCEL", "BUY", "HOLD", "GRANT"]
    assert Decimal(state["holdings"][0]["quantity"]) == 1
    assert Decimal(state["matching"][SYMBOL]["asks"]["sizes"]["100"]) == 1
    tape.publish(2, 98)
    await tape.settle()
    assert (await wallet(v))["matching"] == {}
    await reconciled(v)


async def test_cancel_racing_complete_fill_cannot_reverse_or_duplicate_it(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    pending = await submit(v, order(quantity="1", limit_price="100"))
    tape.publish(1, 99, depth=1)
    _, rejected = await asyncio.gather(
        tape.settle(),
        submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel", status=409),
    )
    assert rejected["error"]["code"] == "not_pending"
    await tape.settle()
    state = await wallet(v)
    assert not state["active"] and Decimal(state["reserved"]) == 0
    assert [row["kind"] for row in state["history"]["entries"]] == ["BUY", "HOLD", "GRANT"]
    assert Decimal(state["holdings"][0]["quantity"]) == 1
    await reconciled(v)
