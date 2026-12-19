"""Owner-only valuation scenarios against a disposable practice venue."""

from decimal import Decimal
from uuid import UUID

from fd_paper_trading.paper_exchange.models import EquityPoint
from test_exchange_risk import Samples, future
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


async def scenario(v, change="0", auth=None, **overrides):
    r = await v.client.post(BASE + "/stress", headers=auth or v.auth,
                            json={"shock_pct": change, "overrides": overrides})
    assert r.status_code == 200, r.text
    assert "no-store" in r.headers["Cache-Control"]
    data = r.json()
    delta = Decimal(data["projected"]) - Decimal(data["equity"])
    assert delta == Decimal(data["change"]) == sum(Decimal(row["change"]) for row in data["rows"])
    assert delta == sum(map(Decimal, data["changes"].values()))
    return data


async def test_repricing_preserves_cash_reservations_partial_locks_and_option_intrinsic_value(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 150, "USDJPY")
    await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="EUR",
                  amount="500", quoted_at=NOW)
    await command(v, "/assets", operation="transfer_out", amount="50")
    await submit(v, order(quantity="2"))
    await submit(v, order(quantity="1", side="SELL", limit_price="1200"))
    await submit(v, order(quantity="1", limit_price="850"))
    await submit(v, order(product="options", side="PUT", duration=60, quantity="0.5"))
    await submit(v, order(symbol="USDJPY", quantity="150"))
    before = await wallet(v)
    assert Decimal(before["reserved"]) > 0 and Decimal(before["holdings"][0]["available"]) == 1
    flat = await scenario(v)
    assert flat["equity"] == flat["projected"] == before["equity"]
    down = await scenario(v, "-20", USDJPY="+5.25")
    btc, yen = down["rows"]
    assert Decimal(btc["spot"]) == 2000 and Decimal(btc["change"]) == -300
    assert Decimal(yen["spot"]) == 150 and Decimal(yen["change"]) == Decimal("7.875")
    assert Decimal(down["changes"]["options"]) == 100
    assert (await wallet(v)) == before


async def test_long_short_cross_margin_offsets_and_isolated_breach_use_one_snapshot(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    tape.publish(0, 500, "ETHUSDT")
    tape.publish(0, 100, "SOLUSDT")
    await submit(v, future())
    await submit(v, future(symbol="ETHUSDT", side="SHORT", quantity="10"))
    await submit(v, future(symbol="SOLUSDT", side="SHORT", quantity="10", margin_mode="isolated"))
    before = await wallet(v)
    report = await scenario(v, "-55", ETHUSDT="-50", SOLUSDT="+20")
    btc, eth, sol = report["rows"]
    assert Decimal(btc["long"]) == 20000 and Decimal(eth["short"]) == 5000
    assert Decimal(btc["change"]) == -11000 and Decimal(eth["change"]) == 2500
    assert report["cross"]["ratio"] == before["risk"]["cross_ratio"]
    assert not report["projected_cross"]["breach"]
    # Short entered at 99 with 99 margin and an initial 10 mark loss.
    assert sol["breaches"] == 1 and Decimal(sol["change"]) == -89
    assert (await scenario(v, "-55", ETHUSDT="20"))["projected_cross"]["breach"]
    assert await wallet(v) == before


async def test_stale_snapshot_does_not_fill_expire_or_record_observation(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    await submit(v, order(product="options", side="CALL", duration=60, quantity="0.2"))
    await submit(v, order(limit_price="975"))
    initial = await wallet(v)
    tape.publish(1, 900)
    v.clock.now = NOW + 7200
    data = await scenario(v, "25")
    assert not data["rows"][0]["fresh"] and data["sequence"] == initial["sequence"]
    assert Decimal(data["change"]) == 25
    async with v.app.state.db.session_factory() as db:
        assert await db.get(EquityPoint, (UUID(initial["user"]["id"]), v.clock.now // 3600)) is None
    final = await wallet(v)
    assert final["sequence"] == initial["sequence"] and len(final["active"]) == 2


async def test_plan_cash_is_fixed_and_new_account_cannot_read_another_owner(venue):
    v = venue
    await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    before = await wallet(v)
    plan = before["copies"][0]
    result = await scenario(v, "10")
    assert result["equity"] == before["equity"]
    assert Decimal(result["rows"][0]["plans"]) == Decimal(plan["equity"]) - Decimal(plan["cash"])
    assert 19 < Decimal(result["change"]) < 21
    other = await user(v.client)
    await wallet(v, other)
    assert not (await scenario(v, "10", auth=other))["rows"]


async def test_scenarios_require_login_and_bounded_decimals(venue):
    v = venue
    url = BASE + "/stress"
    assert (await v.client.post(url, json={"shock_pct": "0"})).status_code == 401
    for payload in ({"shock_pct": "-100"}, {"shock_pct": True}, {"shock_pct": "1e2"},
                    {"shock_pct": "0", "overrides": {"BTCUSDT": "2.301"}},
                    {"shock_pct": "0", "user_id": "other"}):
        assert (await v.client.post(url, headers=v.auth, json=payload)).status_code in (400, 422)
    unknown = await v.client.post(url, headers=v.auth, json={"shock_pct": "0", "overrides": {"ABCDEF": "2"}})
    assert unknown.status_code == 404
    assert (await v.client.post(url, headers=v.auth, json={"shock_pct": "0"})).status_code == 409
