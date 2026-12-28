"""V7.9 local cash protection and attribution on a disposable synthetic book."""

from decimal import Decimal

from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import risk
from test_exchange_risk import Samples, future
from test_exchange_stress import scenario
from test_paper_exchange import BASE, NOW, command, mailbox, manage, order, submit, user, venue, wallet


async def test_cash_release_floor_applies_to_transfers_conversions_and_orders_but_not_exits(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    opened = await submit(v, future(quantity="10", leverage=100))
    state = await wallet(v)
    live = state["risk"]
    report = await scenario(v, "-5")
    pool = report["cross"]
    assert all(pool[key] == live[key] for key in (
        "stress_pct", "stress_reserve", "portfolio_margin", "cross_collateral", "spendable", "stress_deficit"))
    assert Decimal(pool["stress_pct"]) == 5
    assert Decimal(pool["cross_collateral"]) == Decimal("100.1")
    # A 5% drop loses 500 but releases 2.5 of maintenance.
    assert Decimal(pool["stress_reserve"]) == Decimal("497.5")
    assert Decimal(pool["portfolio_margin"]) == Decimal("547.5")
    free = Decimal(pool["spendable"])
    assert free == Decimal(pool["equity"]) - Decimal("547.5")
    assert free < 9500 < Decimal(state["available"]) - 10
    for action in (
        command(v, "/assets", status=409, operation="transfer_out", amount=str(free + Decimal("1e-8"))),
        command(v, "/assets", status=409, operation="convert", from_asset="USDT", to_asset="EUR",
                quoted_at=NOW, amount="9500"),
        submit(v, order(quantity="9.5"), status=409),
    ):
        assert (await action)["error"]["code"] == "cross_margin"
    assert (await wallet(v)) == state
    await command(v, "/assets", operation="transfer_out", amount=str(free))
    limited = await scenario(v, "-5")
    assert Decimal(limited["cross"]["spendable"]) == 0
    assert not limited["cross"]["breach"] and limited["projected_cross"]["breach"]
    assert Decimal(limited["positions"][0]["liquidation_price"]) == 950
    tape.publish(1, 995)
    assert Decimal((await wallet(v))["risk"]["stress_deficit"]) > 0
    await submit(v, manage(quantity="2"), f"/{opened['id']}/close")
    partial = await scenario(v)
    assert Decimal(partial["positions"][0]["quantity"]) == 8
    assert Decimal(partial["cross"]["portfolio_margin"]) == Decimal("435.81")
    assert Decimal(partial["cross"]["spendable"]) == Decimal("58.8948")
    await submit(v, manage(), f"/{opened['id']}/close")
    closed = await wallet(v)
    assert not closed["active"] and closed["risk"]["spendable"] == closed["available"]


async def test_hedge_credit_is_per_symbol_and_never_releases_posted_collateral(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 500, "ETHUSDT")
    for side in ("LONG", "SHORT"):
        await submit(v, future(quantity="10", side=side, leverage=100, position_mode="hedge"))
    hedged = await scenario(v)
    # Gross maintenance still increases on a price rise, including for the
    # long leg. Both rows must report the pool's *upper* liquidation edge.
    assert Decimal(hedged["cross"]["stress_reserve"]) == 5
    assert hedged["cross"]["portfolio_margin"] == hedged["cross"]["cross_collateral"]
    assert Decimal(hedged["gross"]) == 20000 and Decimal(hedged["linear_net"]) == 0
    assert {p["direction"] for p in hedged["positions"]} == {"above"}
    assert len({p["liquidation_price"] for p in hedged["positions"]}) == 1
    await submit(v, future(symbol="ETHUSDT", quantity="20", leverage=100, side="SHORT"))
    combined = await scenario(v, "5", BTCUSDT="-5")
    assert Decimal(combined["cross"]["stress_reserve"]) == Decimal("507.5")
    assert sum(Decimal(r["stress_reserve"]) for r in combined["rows"]) == Decimal("507.5")
    assert sum(Decimal(p["change"]) for p in combined["positions"]) == Decimal(combined["change"])
    # The additional market changes the BTC liquidation edge under stress.
    btc = next(p for p in combined["positions"] if p["symbol"] == "BTCUSDT")
    assert Decimal(btc["liquidation_price"]) > Decimal(btc["projected_liquidation_price"])
    other = await user(v.client)
    await wallet(v, other)
    empty = await scenario(v, auth=other)
    assert not empty["positions"] and empty["cross"] is None


async def test_unwinding_a_hedge_rebuilds_cash_protection_without_blocking_the_other_exit(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    long = await submit(v, future(quantity="10", position_mode="hedge", leverage=100))
    short = await submit(v, future(quantity="10", position_mode="hedge", leverage=100, side="SHORT"))
    hedged = await wallet(v)
    await command(v, "/assets", operation="transfer_out", amount=hedged["risk"]["spendable"])
    close = manage()
    await submit(v, close, f"/{short['id']}/close")
    remaining = await wallet(v)
    assert Decimal(remaining["available"]) > 1 and Decimal(remaining["risk"]["spendable"]) == 0
    assert Decimal(remaining["risk"]["portfolio_margin"]) == Decimal("547.5")
    assert Decimal(remaining["risk"]["stress_deficit"]) > 0
    await submit(v, close, f"/{short['id']}/close")
    denied = await command(v, "/assets", operation="transfer_out", amount="1", status=409)
    assert denied["error"]["code"] == "cross_margin"
    assert (await wallet(v))["sequence"] == remaining["sequence"]
    await submit(v, manage(), f"/{long['id']}/close")
    final = await wallet(v)
    assert not final["active"] and final["risk"]["spendable"] == final["available"]


async def test_single_snapshot_attributes_all_assets_and_scopes_stale_marks_to_the_pool(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 100, "SOLUSDT")
    await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="EUR",
                  amount="500", quoted_at=NOW)
    await submit(v, order(quantity="1"))
    await submit(v, order(quantity="1", limit_price="800"))
    await submit(v, order(product="options", side="PUT", duration=60, quantity="0.5"))
    await submit(v, future(quantity="2", side="SHORT"))
    await submit(v, future(symbol="SOLUSDT", quantity="3", margin_mode="isolated"))
    state = await wallet(v)
    report = await scenario(v, "-20")
    assert report["assets"] == {k: state[k] for k in report["assets"]}
    assert sum(map(Decimal, report["assets"].values())) == Decimal(report["equity"])
    assert Decimal(report["assets"]["reserved"]) > 0 and Decimal(report["assets"]["converted"]) == 500
    assert Decimal(report["gross"]) == 3800 and Decimal(report["linear_net"]) == -700
    btc, sol = report["rows"]
    assert Decimal(btc["option_notional"]) == 500 and Decimal(btc["change"]) == 300
    assert Decimal(sol["stress_reserve"]) == 0
    for lot in report["positions"]:
        active = next(row for row in state["active"] if row["id"] == lot["id"])
        assert lot["liquidation_price"] == active["liquidation_price"]
        assert lot["breach"] == (lot["margin_mode"] == "isolated")
    tape.publish(7, 100, "SOLUSDT")
    delayed = await scenario(v)
    assert not delayed["rows"][0]["fresh"] and delayed["rows"][1]["fresh"]
    for key in ("cross", "projected_cross"):
        assert delayed[key]["stale"] and Decimal(delayed[key]["spendable"]) == 0
    # A stale cross mark freezes cash use, not inbound funding or FX sales.
    await command(v, "/assets", operation="convert", from_asset="EUR", to_asset="USDT",
                  amount="460", quoted_at=NOW)
    recovered = await scenario(v)
    assert Decimal(recovered["assets"]["converted"]) == 0
    assert Decimal(recovered["cross"]["equity"]) == Decimal(delayed["cross"]["equity"]) + 500
    assert Decimal(recovered["cross"]["spendable"]) == 0
    tape.publish(8, 1000)
    assert Decimal((await scenario(v))["cross"]["spendable"]) > 0


async def test_cross_command_reuses_pre_and_post_views_for_warnings_and_spending(venue, monkeypatch):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    await command(v, "/assets", operation="transfer_out", amount="9775")
    views = []
    capture = risk.cross_pool

    def count(*args):
        pool = capture(*args)
        views.append(pool)
        return pool

    monkeypatch.setattr(risk, "cross_pool", count)
    opened = await submit(v, future(quantity="10", leverage=100))
    assert len(views) == 1 and views[0].free == 0 and views[0].buffer > 0
    warning, = (await mailbox(v, category="risk"))["items"]
    assert warning["kind"] == "LIQUIDATION_RISK" and warning["trade_id"] == opened["id"]
    views.clear()
    await command(v, "/assets", operation="transfer_in", amount="1000")
    assert len(views) == 1
    views.clear()
    await submit(v, future(quantity="1", leverage=100))
    assert len(views) == 2 and views[0].equity > views[1].equity


async def test_missing_cross_quote_never_publishes_a_partial_wallet_or_releases_cash(venue, monkeypatch):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    await submit(v, future(quantity="2"))
    before = await wallet(v)

    def missing(symbol, now):
        raise APIError("feed_stale", "Waiting for public data", 409)

    with monkeypatch.context() as patch:
        patch.setattr(tape, "frame", missing)
        response = await v.client.post(BASE + "/stress", headers=v.auth, json={"shock_pct": "5"})
        assert response.status_code == 409 and response.json()["error"]["code"] == "feed_stale"
        denied = await command(v, "/assets", operation="transfer_out", amount="1", status=409)
        assert denied["error"]["code"] == "feed_stale"
    assert (await wallet(v)) == before
