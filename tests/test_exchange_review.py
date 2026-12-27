"""Private, read-only paper order and performance reports on disposable PostgreSQL."""

import csv
import io
from decimal import Decimal

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange.catalogue import DAY, GRANT
from fd_paper_trading.paper_exchange.review import PAGE_SIZE
from test_paper_exchange import BASE, BTC, MONDAY, NOW, command, manage, order, submit, user, venue, wallet


async def report(v, path, auth=None, **filters):
    response = await v.client.get(BASE + path, params=filters, headers=auth or v.auth)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    if path.endswith(".csv"):
        assert response.headers["content-disposition"].startswith("attachment;")
        return list(csv.DictReader(io.StringIO(response.text)))
    return response.json()


async def test_reports_require_owner_and_apply_filters_to_downloads(venue):
    v = venue
    other = await user(v.client)
    for path in ("/orders", "/orders.csv", "/review", "/review.csv"):
        assert (await v.client.get(BASE + path)).status_code == 401
    await submit(v, order(symbol="ETHUSDT"))
    mine = await submit(v, order(limit_price="20000"))
    for auth in (other, v.auth):
        await submit(v, order(), auth=auth)
    before = await wallet(v)
    filters = dict(status="PENDING", symbol=BTC.symbol, product="spot", source="manual", start=NOW, end=NOW + 1)
    page = await report(v, "/orders", **filters)
    assert [item["id"] for item in page["items"]] == [mine["id"]]
    assert [row["id"] for row in await report(v, "/orders.csv", **filters)] == [mine["id"]]
    assert not (await report(v, "/orders", end=NOW))["items"]
    assert not await report(v, "/orders.csv", auth=other, **filters)
    assert (await report(v, "/review", auth=other))["summary"]["fills"] == 1
    assert (await report(v, "/review", symbol="ETHUSDT"))["summary"]["fills"] == 1
    assert (await report(v, "/review", end=NOW))["summary"]["fills"] == 0
    assert (await report(v, "/review.csv", auth=other, start=NOW))[-1]["fills"] == "1"
    for query in ("/orders?start=5&end=5", "/orders.csv?before=0", "/review?product=invalid",
                  "/orders?status=NEW", "/review.csv?source=other", "/orders?user_id=other"):
        assert (await v.client.get(BASE + query, headers=v.auth)).status_code == 422
    assert (await v.client.get(BASE + "/review?start=0", headers=v.auth)).status_code == 400
    assert await wallet(v) == before


async def test_exact_reference_finds_same_tick_fill_beyond_first_page_and_never_another_owner(venue):
    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    ids = [(await submit(v, order(quantity="0.0001")))["id"] for _ in range(PAGE_SIZE + 1)]
    page = await report(v, "/orders", symbol=BTC.symbol)
    assert ids[0] not in {row["id"] for row in page["items"]}
    for expected in (ids[0], ids[-1]):
        [found] = (await report(v, "/orders", order_id=expected))["items"]
        assert found["created_at"] == NOW and found["id"] == expected
        assert found["symbol"] == BTC.symbol and found["side"] == "BUY" and found["status"] == "FILLED"
    assert not (await report(v, "/orders", auth=await user(v.client), order_id=ids[0]))["items"]
    assert (await v.client.get(BASE + "/orders?order_id=bad", headers=v.auth)).status_code == 422


async def test_order_cursor_excludes_newer_orders_and_keeps_late_events_together(venue):
    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    ids = [(await submit(v, order(limit_price="20000", quantity="0.001")))["id"] for _ in range(PAGE_SIZE + 1)]
    first = await report(v, "/orders")
    assert [o["id"] for o in first["items"]] == ids[:0:-1]
    await submit(v, order())
    await command(v, f"/orders/{ids[0]}/cancel")
    second = await report(v, "/orders", before=first["before"])
    assert second["before"] is None
    assert [o["id"] for o in second["items"]] == [ids[0]]
    assert [e["kind"] for e in second["items"][0]["entries"]] == ["HOLD", "CANCEL"]
    assert len(await report(v, "/orders.csv")) == PAGE_SIZE + 2


async def test_partial_order_owns_cancel_and_preserves_the_original_size(venue):
    v = venue
    market = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()
    ask = market["detail"]["book"]["asks"][0]
    size = Decimal(str(ask["quantity"])) + Decimal("0.01")
    child = await submit(v, order(quantity=str(size), limit_price=ask["price"]))
    [partial] = (await report(v, "/orders", status="PARTIAL"))["items"]
    assert partial["id"] == child["execution"]["parent_id"]
    child_id = next(e["id"] for e in partial["entries"] if e["kind"] == "BUY")
    assert child_id != partial["id"]
    for reference in (child_id, child_id.upper(), partial["id"].upper()):
        assert (await report(v, "/orders", order_id=reference))["items"] == [partial]
    assert not (await report(v, "/orders", auth=await user(v.client), order_id=child_id))["items"]
    assert Decimal(partial["quantity"]) == size
    assert Decimal(partial["remaining"]) == Decimal("0.01")
    assert Decimal(partial["filled"]) == size - Decimal("0.01")
    assert Decimal(partial["price"]) == Decimal(ask["price"])
    await command(v, f"/orders/{partial['id']}/cancel")
    [cancelled] = (await report(v, "/orders"))["items"]
    assert cancelled["status"] == "CANCELLED" and cancelled["quantity"] == partial["quantity"]
    assert [e["kind"] for e in cancelled["entries"]] == ["HOLD", "BUY", "CANCEL"]
    # Order grouping and wallet history must project identical execution facts,
    # including the child fill and the original residual after cancellation.
    history = (await wallet(v))["history"]["entries"]
    assert cancelled["entries"] == list(reversed(history[:3]))
    assert cancelled["entries"][1] == partial["entries"][1]
    assert (await report(v, "/review"))["summary"]["fills"] == 1


async def test_partial_close_review_is_net_of_fees_and_reports_daily_drawdown(venue):
    v = venue
    opened = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="0.02"))
    close = f"/{opened['id']}/close"
    await submit(v, manage(quantity="0.007"), close)
    [active] = (await report(v, "/orders", status="ACTIVE"))["items"]
    assert Decimal(active["quantity"]) == Decimal("0.02")
    await submit(v, manage(), close)
    [closed] = (await report(v, "/orders", status="CLOSED"))["items"]
    assert [e["kind"] for e in closed["entries"]] == ["OPEN", "PARTIAL_CLOSE", "CLOSED"]
    fees = sum(Decimal(e["fee"]) for e in closed["entries"])
    net = Decimal((await wallet(v))["available"]) - GRANT
    assert net == Decimal(closed["realized_pnl"]) < 0
    assert Decimal(closed["fee"]) == fees > 0
    await command(v, "/assets", operation="deposit", amount="200")
    review = await report(v, "/review", start=MONDAY - DAY, product="futures")
    totals = review["summary"]
    assert totals["fills"] == 3 and totals["closed"] == totals["losses"] == 2
    assert Decimal(totals["win_rate"]) == 0
    assert Decimal(totals["max_drawdown"]) == -net / GRANT * 100
    assert Decimal(totals["fees"]) == fees
    assert Decimal(totals["realized_pnl"]) == net
    assert [row["time"] for row in review["daily"]] == [MONDAY - DAY, MONDAY]
    assert Decimal(review["daily"][0]["cumulative_pnl"]) == 0
    assert Decimal(review["daily"][1]["cumulative_pnl"]) == net
    assert Decimal((await report(v, "/review.csv"))[-1]["realized_pnl"]) == net


async def test_copy_plan_and_reset_are_not_realized_twice(venue):
    v = venue
    plan = await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    await command(v, "/copies/" + plan["id"], operation="stop")
    net = Decimal((await wallet(v))["available"]) - GRANT
    await submit(v, order())
    await submit(v, order(side="SELL"))
    state = await wallet(v)
    copied = (await report(v, "/orders", source="copy"))["items"]
    assert [e["side"] for e in copied] == ["SELL", "BUY"]
    assert all(e["status"] == "FILLED" and e["leader"] == "kai" for e in copied)
    summary = (await report(v, "/review", source="copy"))["summary"]
    assert summary["fills"] == 2 and summary["closed"] == 1
    assert Decimal(summary["realized_pnl"]) == net
    assert Decimal(summary["fees"]) == sum(Decimal(row["fee"]) for row in copied)
    assert Decimal((await report(v, "/review"))["summary"]["realized_pnl"]) == Decimal(state["pnl"])
    await command(v, "/assets", operation="reset", expected_sequence=state["sequence"], confirm="RESET")
    # Exercise reset shares a tick with trades both before and after it.
    await submit(v, order())
    fresh = await report(v, "/review")
    assert fresh["reset_at"] == fresh["start"] == NOW
    assert fresh["summary"]["fills"] == 1 and fresh["summary"]["win_rate"] is None
    assert not (await report(v, "/review", end=NOW))["daily"]
    assert len((await report(v, "/orders"))["items"]) == 5


async def test_market_remainder_does_not_create_a_cancellable_order(venue):
    v = venue
    market = await submit(v, order(product="futures", side="LONG", leverage=20, quantity="2"))
    assert not market["execution"]["resting"]
    [position] = (await report(v, "/orders"))["items"]
    assert position["status"] == "ACTIVE"
    assert Decimal(position["price"]) == Decimal(market["execution"]["price"])
    assert Decimal(position["quantity"]) == 2
    assert 0 < Decimal(position["filled"]) == 2 - Decimal(position["remaining"]) < 2
    assert not (await report(v, "/orders", status="PARTIAL"))["items"]


async def test_realized_results_include_funding_only_when_the_lot_closes(venue):
    v = venue
    opened = await submit(v, order(product="futures", side="SHORT", leverage=2))
    v.clock.now = opened["execution"]["plan"]["next_funding"]
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert state["history"]["entries"][0]["kind"] == "FUNDING"
    summary = (await report(v, "/review"))["summary"]
    assert summary["fills"] == 1 and summary["closed"] == 0
    assert Decimal(summary["realized_pnl"]) == 0
    await submit(v, manage(quoted_at=v.clock.now), f"/{opened['id']}/close")
    [closed] = (await report(v, "/orders"))["items"]
    summary = (await report(v, "/review"))["summary"]
    assert summary["fills"] == 2 and summary["closed"] == 1
    assert Decimal(summary["fees"]) == Decimal(closed["fee"])
    net = Decimal((await wallet(v))["available"]) - GRANT
    assert Decimal(summary["realized_pnl"]) == Decimal(closed["realized_pnl"]) == net


async def test_book_conversion_and_option_expiry_use_execution_days(venue):
    v = venue
    await command(v, "/assets", operation="convert", amount="10", from_asset="USDT", to_asset="USD", quoted_at=NOW)
    buy = await command(v, "/assets", operation="convert", amount="50", from_asset="USDT", to_asset="BTC",
                        quoted_at=NOW)
    midnight = MONDAY + DAY
    v.clock.now = midnight - 30
    await command(v, "/assets", operation="convert", amount=buy["execution"]["quantity"], from_asset="BTC",
                  to_asset="USDT", quoted_at=v.clock.now)
    gain = Decimal((await wallet(v))["pnl"])
    assert gain > 0
    opened = await submit(v, order(product="options", side="CALL", duration=60, quoted_at=v.clock.now))
    v.clock.now = midnight + 30
    await v.app.state.exchange_sweeper.sweep()
    net = Decimal((await wallet(v))["pnl"])
    loss = net - gain
    assert loss == -Decimal(opened["execution"]["collateral"]) < 0
    [expired] = (await report(v, "/orders", status="EXPIRED", end=midnight))["items"]
    assert expired["created_at"] < midnight < expired["updated_at"]
    assert not (await report(v, "/orders", start=midnight))["items"]
    settled = (await report(v, "/review", start=midnight))["summary"]
    assert settled["fills"] == settled["closed"] == 1 and Decimal(settled["realized_pnl"]) == loss
    review = await report(v, "/review", source="manual", start=MONDAY)
    summary = review["summary"]
    assert summary["fills"] == 4 and summary["closed"] == 2 and Decimal(summary["win_rate"]) == 50
    assert [Decimal(d["cumulative_pnl"]) for d in review["daily"]] == [gain, net]
    assert Decimal(summary["max_drawdown"]) == -loss / (GRANT + gain) * 100
    assert Decimal(summary["realized_pnl"]) == net
