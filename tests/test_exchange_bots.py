"""Funded bots use the shared wallet, matching engine and settlement worker."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.sweeper import ExchangeSweeper
from fd_paper_trading.paper_exchange.tape import Frame, SyntheticTape
from test_exchange_review import report
from test_exchange_security import PASSWORD, login, role
from test_paper_exchange import BASE, NOW, command, user, venue, wallet


class TestBook(SyntheticTape):
    price = 101
    size = "100"
    fresh = True

    def frame(self, symbol, now):
        bid, ask = Decimal(self.price) - 1, Decimal(self.price)
        book = {"bids": [{"price": str(bid), "quantity": self.size}],
                "asks": [{"price": str(ask), "quantity": self.size}]}
        return Frame(now, (bid + ask) / 2, Quote(symbol, bid, ask, now), book, self.name, self.fresh)


def grid(**changes):
    return {"symbol": "BTCUSDT", "quoted_at": NOW, "budget": "100", "fixed": "25",
            "bot": "grid", "lower": "90", "upper": "110", "count": 4, **changes}


async def test_disable_after_worker_discovery_prevents_an_automatic_buy(venue):
    v = venue
    book = v.app.state.exchange_tape = TestBook()
    operator = (await wallet(v, await user(v.client)))["user"]
    await role(v, operator["email"])
    auth = await login(v, operator["email"])
    await command(v, "/bots", **grid())
    owner = (await wallet(v))["user"]

    async def change(action):
        await command(v, "/admin/users/" + owner["id"], auth=auth, action=action,
                      reason="check dispatch interleaving", password=PASSWORD)

    class DisableAtDispatch(ExchangeSweeper):
        async def _pending(self):
            pending = await super()._pending()
            assert owner["id"] in {str(uid) for uid in pending[2]}
            await change("disable")
            return pending

    v.clock.now += 2
    book.price = 99
    _, failures = await DisableAtDispatch(v.app).sweep()
    assert failures == 0
    await change("enable")
    active = await login(v, owner["email"])
    assert (await wallet(v, active))["copies"][0]["fills"] == 0
    await v.app.state.exchange_sweeper.sweep()
    assert (await wallet(v, active))["copies"][0]["fills"] == 1


async def test_bots_reject_invalid_budgets_instruments_and_parameters_without_booking(venue):
    v = venue
    v.app.state.exchange_tape = TestBook()
    before = await wallet(v)
    assert (await v.client.post(BASE + "/bots", json=grid(request_id=str(uuid4())))).status_code == 401
    for status, options in (
        (422, {"count": True}), (422, {"count": 21}), (422, {"interval_bars": 6}),
        (400, {"lower": "0"}), (400, {"upper": "110.001"}), (400, {"upper": "101"}),
        (400, {"lower": "100.99", "upper": "101.01"}), (400, {"symbol": "USDJPY"}),
        (400, {"fixed": "25.01"}), (400, {"budget": "12000"}),
        (409, {"quoted_at": NOW - 30}),
    ):
        await command(v, "/bots", status, **grid(**options))
    assert await wallet(v) == before


async def test_grid_preview_and_fills_share_integer_ticks_and_do_not_consume_depth_twice(venue):
    v = venue
    book = v.app.state.exchange_tape = TestBook()
    before = await wallet(v)
    draft = grid(count=3)
    draft.pop("quoted_at")
    path = BASE + "/bots/preview"
    assert (await v.client.post(path, json=draft)).status_code == 401
    assert (await v.client.post(path, headers=v.auth, json=draft | {"stop_pct": "101"})).status_code == 400
    v.app.state.bot_preview_limiter = RateLimiter(rate=0.01, burst=1)
    preview = await v.client.post(path, headers=v.auth, json=draft)
    assert preview.status_code == 200 and "no-store" in preview.headers["cache-control"]
    assert (await v.client.post(path, headers=v.auth, json=draft)).status_code == 429
    assert await wallet(v) == before
    assert [r["buy"] for r in preview.json()["grid"]] == ["90.00", "96.66", "103.33"]
    for _ in range(2):
        await command(v, "/bots", quoted_at=NOW, **draft)
    state = await wallet(v)
    assert all(p["grid"] == preview.json()["grid"] for p in state["copies"])
    assert state["history"]["entries"][0]["bot_settings"] == preview.json()["bot_settings"]
    book.price, book.size = 95, "0.01"
    v.clock.now += 2
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert sum(Decimal(p["quantity"]) for p in state["copies"]) == Decimal("0.01")
    assert len([e for e in state["history"]["entries"] if e["kind"] == "COPY_BUY"]) == 1
    assert not [e for e in state["history"]["entries"] if e["kind"] == "COPY_SKIP"]
    await v.app.state.exchange_sweeper.sweep()
    assert (await wallet(v))["sequence"] == state["sequence"]
    # Fresh depth may only be used by the empty bot. The other keeps its
    # partial lot until its own target is reached.
    v.clock.now += 2
    book.size = "0.25"
    await v.app.state.exchange_sweeper.sweep()
    plans = (await wallet(v))["copies"]
    assert sorted(Decimal(p["quantity"]) for p in plans) == [Decimal("0.01"), Decimal("0.25")]
    assert all(p["fills"] == 1 for p in plans)


async def test_grid_only_matches_eligible_depth_and_finishes_on_a_later_quote(venue):
    class ThinBook(TestBook):
        def frame(self, symbol, now):
            f = super().frame(symbol, now)
            f.book["asks"].append({"price": "102", "quantity": "50"})
            f.book["bids"].append({"price": "89", "quantity": "50"})
            return f

    v = venue
    book = v.app.state.exchange_tape = ThinBook()
    start = await command(v, "/bots", **grid())
    sweep = v.app.state.exchange_sweeper.sweep
    book.price, book.size = 100, "0.05"
    v.clock.now += 2
    await sweep()
    [plan] = (await wallet(v))["copies"]
    assert Decimal(plan["quantity"]) == Decimal("0.05")
    book.price, book.size = 106, "0.01"
    v.clock.now += 2
    await sweep()
    [plan] = (await wallet(v))["copies"]
    assert Decimal(plan["quantity"]) == Decimal("0.04")
    assert Decimal(plan["grid"][2]["quantity"]) == Decimal("0.04")
    book.fresh = False
    await command(v, "/copies/" + start["id"], operation="stop")
    [plan] = (await wallet(v))["copies"]
    assert plan["status"] == "EXITING" and not plan["grid"]
    book.fresh = True
    v.clock.now += 2
    await sweep()
    assert not (await wallet(v))["copies"]


async def test_grid_gap_buy_partial_sell_pause_and_restart_conserve_wallet(venue):
    v = venue
    book = v.app.state.exchange_tape = TestBook()
    payload = grid(request_id=str(uuid4()))
    first, second = await asyncio.gather(*(command(v, "/bots", **payload) for _ in range(2)))
    assert first["id"] == second["id"] and first["replayed"] != second["replayed"]
    path = "/copies/" + first["id"]
    await command(v, path, 404, auth=await user(v.client), operation="stop")
    await command(v, "/strategies/" + first["id"] + "/publish", 409, alias="Private")
    initial = await wallet(v)
    [plan] = initial["copies"]
    assert Decimal(initial["available"]) == 9900 and plan["origin"] == "bot"
    assert not plan["fills"] and [r["armed"] for r in plan["grid"]] == [True, True, True, False]

    async def tick(price, size="100", fresh=True):
        v.clock.now += 2
        book.price, book.size, book.fresh = price, size, fresh
        await asyncio.gather(ExchangeSweeper(v.app).sweep(), ExchangeSweeper(v.app).sweep())
        return (await wallet(v))["copies"][0]

    assert not (await tick(90, fresh=False))["fills"]
    # Only available levels, no accidental overspend and no initial buy above ask.
    bought = await tick(94)
    assert bought["fills"] == 2
    lots = [Decimal(x["quantity"]) for x in bought["grid"]]
    assert lots[1] == lots[2] > 0 and sum(lots) == Decimal(bought["quantity"])
    assert 50 <= Decimal(bought["cash"]) < 51
    assert (await tick(94))["fills"] == 2
    partial = await tick(101, "0.05")
    assert partial["fills"] == 3
    orders = (await report(v, "/orders", source="bot"))["items"]
    assert Decimal(orders[0]["quantity"]) == lots[1]
    assert Decimal(orders[0]["remaining"]) == lots[1] - Decimal("0.05")
    assert Decimal(orders[0]["limit_price"]) == 100
    assert not (await report(v, "/orders", source="copy"))["items"]
    assert (await tick(101))["fills"] == 4
    await command(v, path, operation="pause")
    assert (await tick(88))["fills"] == 4
    await command(v, path, operation="resume")
    assert (await tick(88))["fills"] == 4
    flat = await tick(107)
    assert flat["fills"] == 5 and Decimal(flat["quantity"]) == 0
    assert Decimal(flat["realized_pnl"]) == Decimal(flat["cash"]) - 100 > 0
    assert all(Decimal(r["quantity"]) == 0 for r in flat["grid"])
    await command(v, path, operation="stop")
    final = await wallet(v)
    assert Decimal(final["available"]) == 10000 + Decimal(flat["realized_pnl"])
    assert not final["copies"] and not final["holdings"]
    assert (await report(v, "/review", source="bot"))["summary"]["fills"] == 5


@pytest.mark.exchange_replay
async def test_dca_does_not_consume_a_due_period_until_both_clocks_reach_the_close(venue, monkeypatch):
    v = venue
    book = v.app.state.exchange_tape = TestBook()
    # This fixture publishes every second, including end + 1. Its inherited
    # two-second synthetic grid would date that receipt before publication.
    monkeypatch.setattr(book, "tick", 1)
    await command(v, "/bots", symbol="BTCUSDT", quoted_at=NOW, budget="100", fixed="40",
                  bot="dca", interval_bars=1)
    end = v.clock.now = (NOW // STEP + 1) * STEP
    frame = book.frame

    def delayed(symbol, now):
        f = frame(symbol, now)
        return replace(f, at=published, quote=replace(f.quote, ts_event=event))

    monkeypatch.setattr(book, "frame", delayed)
    sweep = v.app.state.exchange_sweeper.sweep
    published, event = end + 1, end
    assert (await sweep())[1] == 0
    [waiting] = (await wallet(v))["copies"]
    assert waiting["fills"] == 0 and waiting["next_at"] == end
    for published, event in ((end - 1, end), (end, end - 1), (end + 1, 0), (end + 1, end - 1)):
        v.clock.now = max(end, published)
        assert (await sweep())[1] == 0
        [plan] = (await wallet(v))["copies"]
        assert plan["fills"] == 0 and plan["next_at"] == end
    for event in (end, end + 1):
        assert (await sweep())[1] == 0
        state = await wallet(v)
        [plan] = state["copies"]
        assert plan["fills"] == 1 and plan["next_at"] == end + STEP
        assert state["history"]["entries"][0]["time"] == published == v.clock.now


async def test_fixed_dca_skips_missed_closes_and_respects_protection_while_paused(venue):
    v = venue
    book = v.app.state.exchange_tape = TestBook()
    data = {"symbol": "BTCUSDT", "quoted_at": NOW, "budget": "100", "fixed": "40",
            "bot": "dca", "interval_bars": 6, "stop_pct": "10"}
    await command(v, "/bots", 422, **(data | {"interval_bars": 0}))
    start = await command(v, "/bots", **data)
    path = "/copies/" + start["id"]
    sweep = v.app.state.exchange_sweeper.sweep
    day = 6 * STEP
    v.clock.now = (NOW // day + 4) * day
    book.fresh = False
    await sweep()
    assert not (await wallet(v))["copies"][0]["fills"]
    book.fresh = True
    await asyncio.gather(sweep(), sweep())
    [plan] = (await wallet(v))["copies"]
    assert plan["fills"] == 1 and 60 <= Decimal(plan["cash"]) < 61
    assert plan["next_at"] == v.clock.now + day
    v.clock.now += day
    await sweep()
    v.clock.now += day
    await sweep()
    [plan] = (await wallet(v))["copies"]
    assert plan["fills"] == 2 and plan["reason"] == "TOO_SMALL"
    await command(v, path, operation="pause")
    book.price = 60
    v.clock.now += 2
    await sweep()
    final = await wallet(v)
    assert not final["copies"] and Decimal(final["equity"]) < 9990
    assert final["history"]["entries"][0]["reason"] == "STOP_LOSS"
