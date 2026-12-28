"""Template-only automation and user signal sharing in a disposable venue."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.recording import RecordedTape
from fd_paper_trading.paper_exchange.tape import SYNTHETIC
from test_exchange_review import report
from test_exchange_security import PASSWORD, login, role
from test_paper_exchange import BASE, NOW, command, mailbox, order, submit, user, venue, wallet


def dca(interval=1, **options):
    return {"symbol": "BTCUSDT", "template": "dca", "budget": "1000",
            "params": {"quantity": 0.001, "interval_bars": interval}, **options}


async def directory(v, auth=None):
    result = await v.client.get(BASE + "/traders", headers=auth or v.auth)
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["cache-control"]
    return result.json()["items"]


async def publish(v, mirror=False):
    owner = await command(v, "/strategies", **dca(quoted_at=NOW, mirror=mirror))
    path = "/strategies/" + owner["id"]
    nickname = "User_" + uuid4().hex[:10]
    public = await command(v, path + "/publish", alias=nickname)
    assert public["event"] == "COPY_PUBLISH"
    return owner["id"], public["execution"]["publication_id"], nickname


async def test_backtests_use_privately_validated_templates_without_wallet_mutations(venue):
    v = venue
    for path in ("/strategies", "/traders"):
        assert (await v.client.get(BASE + path)).status_code == 401
    catalog = (await v.client.get(BASE + "/strategies", headers=v.auth)).json()
    assert catalog["interval"] == STEP and catalog["days"] == 21
    assert "BTCUSDT" in catalog["symbols"] and "AAPLUSD" not in catalog["symbols"]
    assert len(catalog["templates"]) == 5
    before = await wallet(v)
    url = BASE + "/strategies/backtest"
    for definition in catalog["templates"]:
        data = dca(template=definition["id"], params={"quantity": 0.001})
        result = await v.client.post(url, headers=v.auth, json=data)
        assert result.status_code == 200, result.text
        row = result.json()
        assert len(row["equity"]) == 127 and row["equity"][0] == 1000
        assert row["start"] + 126 * STEP == row["end"] <= NOW < row["end"] + STEP
        assert row["return_pct"] == pytest.approx((row["equity"][-1] / 1000 - 1) * 100, abs=.000051)
    for data, status in [
        (dca(source="not permitted"), 422), (dca(template="code"), 400), (dca(symbol="AAPLUSD"), 400),
        (dca(61), 400), (dca(params={"quantity": 0.0000001}), 400), (dca(params={"quantity": True}), 422),
        (dca(template="sma_cross", params={"quantity": 0.001, "fast": 5, "slow": 4}), 400),
        (dca(budget="10"), 400), (dca(params={"quantity": 0.000001}), 400),
    ]:
        result = await v.client.post(url, headers=v.auth, json=data)
        assert result.status_code == status, result.text
    assert await wallet(v) == before
    v.app.state.exchange_tape = RecordedTape()
    assert (await v.client.post(url, headers=v.auth, json=dca())).status_code == 409


async def test_private_plan_is_funded_idempotent_and_only_trades_new_completed_bars(venue):
    v = venue
    args = dca(5, quoted_at=NOW, request_id=str(uuid4()))
    results = await asyncio.gather(*(command(v, "/strategies", **args) for _ in range(2)))
    assert results[0]["id"] == results[1]["id"] and results[0]["replayed"] != results[1]["replayed"]
    assert results[0]["execution"]["origin"] == "strategy"
    path = "/copies/" + results[0]["id"]
    initial = await wallet(v)
    [plan] = initial["copies"]
    assert Decimal(initial["available"]) == 9000 and Decimal(plan["cash"]) == 1000
    assert plan["origin"] == "strategy" and plan["params"] == args["params"]
    assert not plan["fills"] and "publication_id" not in plan
    assert not any(r["mine"] for r in await directory(v))
    await command(v, "/assets", 409, operation="reset", expected_sequence=initial["sequence"], confirm="RESET")
    sweep = v.app.state.exchange_sweeper.sweep
    v.clock.now = (NOW // STEP // 5 + 1) * 5 * STEP
    await asyncio.gather(sweep(), sweep())
    state = await wallet(v)
    assert not state["holdings"] and len(state["copies"]) == 1
    assert Decimal(state["copies"][0]["quantity"]) == Decimal("0.001")
    assert state["inbox"]["origin"] == "strategy"
    assert (await mailbox(v))["items"][0]["origin"] == "strategy"
    assert (await report(v, "/review", source="strategy"))["summary"]["fills"] == 1
    assert not (await report(v, "/orders", source="copy"))["items"]
    assert (await report(v, "/orders.csv", source="strategy"))[0]["template"] == "dca"
    await command(v, path, operation="pause")
    v.clock.now += 10 * STEP
    await sweep()
    await command(v, path, operation="resume")
    await sweep()
    assert (await wallet(v))["copies"][0]["fills"] == 1
    await command(v, path, operation="stop")
    final = await wallet(v)
    assert not final["copies"] and Decimal(final["copy_value"]) == 0
    assert (await report(v, "/review", source="strategy"))["summary"]["closed"] == 1


async def test_copy_publication_exposes_only_signal_and_never_discretionary_trades(venue):
    v = venue
    follower = await user(v.client)
    owner_id, public, alias = await publish(v)
    owner = (await wallet(v))["user"]
    [row] = [r for r in await directory(v, follower) if r["id"] == public]
    assert row == {"id": public, "alias": alias, "symbol": "BTCUSDT", "template": "dca",
                   "params": {"interval_bars": 1}, "started_at": NOW, "holding": False,
                   "followers": 0, "mine": False}
    assert all(value not in str(row) for value in (owner["email"], owner["id"], owner_id))
    path = "/traders/" + public + "/copy"
    fields = {"budget": "100", "fixed": "15", "quoted_at": NOW}
    await command(v, path, 409, **fields)
    await command(v, "/strategies/" + owner_id + "/unpublish", 404, auth=follower)
    run = await command(v, path, auth=follower, **fields)
    assert run["execution"]["origin"] == "trader" and run["execution"]["alias"] == alias
    await command(v, path, 409, auth=follower, **fields)
    await command(v, "/strategies/" + run["id"] + "/publish", 409, auth=follower, alias="Secondary")
    [own_listing] = [r for r in await directory(v) if r["mine"]]
    assert own_listing["followers"] == 1
    await submit(v, order(quantity="0.01"))
    sweep = v.app.state.exchange_sweeper.sweep
    await sweep()
    assert not (await wallet(v, follower))["copies"][0]["fills"]
    v.clock.now += STEP
    await asyncio.gather(sweep(), sweep())
    owner_state, followed = await wallet(v), await wallet(v, follower)
    [personal] = owner_state["copies"]
    [copy] = followed["copies"]
    assert personal["fills"] == copy["fills"] == 1
    assert Decimal(personal["quantity"]) == Decimal("0.001")
    assert Decimal("85") <= Decimal(copy["cash"]) < Decimal("85.1")
    assert copy["publication_id"] == personal["publication_id"] == public
    assert not followed["holdings"] and Decimal(followed["available"]) == 9900
    [entry] = (await report(v, "/orders", follower, source="trader"))["items"]
    assert entry["alias"] == alias and entry["source"] == "trader"
    assert not (await report(v, "/orders", follower, source="strategy"))["items"]
    await command(v, "/copies/" + run["id"], auth=follower, operation="pause")
    await command(v, "/strategies/" + owner_id + "/unpublish")
    # Even re-publishing the same alias before the next sweep cannot resurrect a subscription.
    other = await command(v, "/strategies/" + owner_id + "/publish", alias=alias)
    assert other["execution"]["publication_id"] != public
    await command(v, path, 409, auth=follower, **{**fields, "quoted_at": v.clock.now})
    await sweep()
    result = await wallet(v, follower)
    assert not result["copies"] and result["history"]["entries"][0]["reason"] == "SOURCE_ENDED"
    assert (await wallet(v))["copies"][0]["quantity"] == personal["quantity"]
    await command(v, "/copies/" + owner_id, operation="stop")


@pytest.mark.parametrize("operation", ["pause", "stop", "disable"])
async def test_publisher_inactivity_revokes_consent_and_unwinds_follower(venue, operation):
    v = venue
    owner_id, public, alias = await publish(v, mirror=True)
    follower = await user(v.client)
    path = "/traders/" + public + "/copy"
    run = await command(v, path, auth=follower, budget="50", fixed="15", quoted_at=NOW, mirror=True)
    assert (await wallet(v, follower))["copies"][0]["fills"] == 1
    if operation == "disable":
        admin = (await wallet(v, await user(v.client)))["user"]
        await role(v, admin["email"])
        auth = await login(v, admin["email"])
        user_id = (await wallet(v))["user"]["id"]
        for action in ("disable", "enable"):
            await command(v, "/admin/users/" + user_id, auth=auth, action=action, reason="training", password=PASSWORD)
    else:
        await command(v, "/copies/" + owner_id, operation=operation)
    assert not any(r["id"] == public for r in await directory(v, follower))
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v, follower)
    assert not state["copies"]
    rows = [r for r in state["history"]["entries"] if r.get("copy_id") == run["id"]]
    assert [r["kind"] for r in rows] == ["COPY_STOP", "COPY_SELL", "COPY_EXIT", "COPY_BUY", "COPY_START"]
    assert all(r["alias"] == alias for r in rows)
    assert rows[0]["reason"] == "SOURCE_ENDED"


async def test_unique_aliases_and_non_transferable_controls(venue):
    v = venue
    owner_id, public, alias = await publish(v)
    other = await user(v.client)
    second = await command(v, "/strategies", auth=other, **dca(quoted_at=NOW))
    path = "/strategies/" + second["id"] + "/publish"
    await command(v, path, 422, auth=other, alias="email@example.invalid")
    await command(v, path, 409, auth=other, alias=alias.lower())
    await command(v, "/copies/" + owner_id, 404, auth=other, operation="stop")
    assert [r["id"] for r in await directory(v) if r["mine"]] == [public]
    await command(v, "/copies/" + owner_id, operation="stop")
    await command(v, "/copies/" + second["id"], auth=other, operation="stop")


async def test_stale_market_after_withdrawal_exits_once_on_fresh_depth(venue, monkeypatch):
    v = venue
    owner_id, public, _ = await publish(v, mirror=True)
    auth = await user(v.client)
    await command(v, "/traders/" + public + "/copy", auth=auth, budget="50", fixed="15", quoted_at=NOW, mirror=True)
    sweep = v.app.state.exchange_sweeper.sweep
    frame = SYNTHETIC.frame
    with monkeypatch.context() as patch:
        patch.setattr(SYNTHETIC, "frame", lambda symbol, now: replace(frame(symbol, now), tradable=False))
        await command(v, "/strategies/" + owner_id + "/unpublish")
        await sweep()
        [plan] = (await wallet(v, auth))["copies"]
        assert plan["status"] == "EXITING" and plan["reason"] == "SOURCE_ENDED" and plan["fills"] == 1
    await asyncio.gather(sweep(), sweep())
    result = await wallet(v, auth)
    assert not result["copies"]
    assert [r["kind"] for r in result["history"]["entries"]].count("COPY_STOP") == 1
    await command(v, "/copies/" + owner_id, operation="stop")


async def test_strategy_only_publishes_accepted_fixed_quantity_buys(venue):
    v = venue
    owner = await command(v, "/strategies", **dca(quoted_at=NOW, budget="75"))
    alias = "Signal_" + uuid4().hex[:10]
    public = await command(v, "/strategies/" + owner["id"] + "/publish", alias=alias)
    follower = await user(v.client)
    path = "/traders/" + public["execution"]["publication_id"] + "/copy"
    await command(v, path, auth=follower, quoted_at=NOW, budget="100", fixed="15")
    for _ in range(2):
        v.clock.now += STEP
        await v.app.state.exchange_sweeper.sweep()
    [source] = (await wallet(v))["copies"]
    assert source["reason"] == "TOO_SMALL" and Decimal(source["cash"]) > 1
    assert Decimal(source["quantity"]) == Decimal("0.001")
    [copy] = (await wallet(v, follower))["copies"]
    assert source["fills"] == copy["fills"] == 1
    await command(v, "/copies/" + owner["id"], operation="stop")
    await v.app.state.exchange_sweeper.sweep()


async def _alternating_source(v, monkeypatch):
    start = NOW - NOW % STEP

    def alternating_closes(symbol, end, limit):
        # Fast SMA crosses above on the first new bar, then below on the next.
        rows = []
        for ts in range(end - STEP * limit, end, STEP):
            px = "49000" if (ts - start) // STEP % 2 else "51000"
            rows.append(dict(time=ts, open=px, high=px, low=px, close=px, volume=10))
        return rows

    monkeypatch.setattr(SYNTHETIC, "completed", alternating_closes)
    owner = await command(v, "/strategies", quoted_at=NOW, symbol="BTCUSDT", budget="500",
                          template="sma_cross", params={"fast": 1, "slow": 2, "quantity": 0.001})
    alias = "Cross_" + uuid4().hex[:10]
    listing = await command(v, "/strategies/" + owner["id"] + "/publish", alias=alias, share_performance=True)
    path = "/traders/" + listing["execution"]["publication_id"] + "/copy"
    return owner, alias, path


async def test_lagging_publication_cannot_open_or_resume_against_the_previous_bar(venue, monkeypatch):
    v = venue
    _, _, path = await _alternating_source(v, monkeypatch)
    buyer, seller = await user(v.client), await user(v.client)
    sweep = v.app.state.exchange_sweeper.sweep
    for auth, holding in ((buyer, True), (seller, False)):
        v.clock.now += STEP
        # The quote has crossed the boundary. The source hasn't yet processed
        # the buy (first iteration) or the exit (second iteration).
        fields = dict(auth=auth, request_id=str(uuid4()), quoted_at=v.clock.now, budget="100", fixed="15", mirror=True)
        rejected = await command(v, path, 409, **fields)
        assert rejected["error"]["code"] == "trader_pending"
        state = await wallet(v, auth)
        assert not state["copies"] and Decimal(state["available"]) == 10000
        if not holding:
            rejected = await command(v, paused, 409, auth=buyer, operation="resume")
            assert rejected["error"]["code"] == "trader_pending"
            [plan] = (await wallet(v, buyer))["copies"]
            assert plan["status"] == "PAUSED" and plan["last_bar"] == previous
        await sweep()
        result = await command(v, path, **fields)
        assert (await command(v, path, **fields))["replayed"]
        await sweep()
        [plan] = (await wallet(v, auth))["copies"]
        assert plan["fills"] == int(holding) and (Decimal(plan["quantity"]) > 0) == holding
        if holding:
            paused, previous = "/copies/" + result["id"], plan["last_bar"]
            await command(v, paused, auth=buyer, operation="pause")
        else:
            await command(v, paused, auth=buyer, operation="resume")
            await sweep()
            await sweep()
            [resumed] = (await wallet(v, buyer))["copies"]
            assert resumed["fills"] == 2 and not Decimal(resumed["quantity"])
            assert resumed["last_bar"] == plan["last_bar"]


async def test_cross_signal_buys_then_sells_both_isolated_positions(venue, monkeypatch):
    v = venue
    auth = await user(v.client)
    owner, alias, path = await _alternating_source(v, monkeypatch)
    await command(v, path, auth=auth, quoted_at=NOW, budget="100", fixed="15")
    for fills, holding in [(1, True), (2, False)]:
        v.clock.now += STEP
        await v.app.state.exchange_sweeper.sweep()
        for credentials in (v.auth, auth):
            state = await wallet(v, credentials)
            [plan] = state["copies"]
            assert not state["holdings"] and plan["fills"] == fills
            assert (Decimal(plan["quantity"]) > 0) == holding
            if not holding:
                assert Decimal(plan["realized_pnl"]) == Decimal(plan["pnl"])
        response = await v.client.get(BASE + "/traders", headers=auth, params={"days": 7})
        public = next(row for row in response.json()["items"] if row["alias"] == alias)
        stats = public["performance"]
        assert stats["fills"] == fills and stats["exits"] == int(not holding)
        assert (stats["realized_pct"] is None) == holding
        if not holding:
            plan = (await wallet(v))["copies"][0]
            assert stats["wins"] == int(Decimal(plan["realized_pnl"]) > 0)
            assert abs(stats["realized_pct"]) < 100
    await command(v, "/copies/" + owner["id"], operation="stop")
    await v.app.state.exchange_sweeper.sweep()


async def test_funded_limit_is_shared_by_private_and_user_signal_plans(venue):
    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    owner_id, public, _ = await publish(v)
    auth = await user(v.client)
    args = dca(quoted_at=NOW, budget="500")
    for _ in range(10):
        await command(v, "/strategies", auth=auth, **args)
    await command(v, "/strategies", 409, auth=auth, **args)
    path = "/traders/" + public + "/copy"
    await command(v, path, 409, auth=auth, quoted_at=NOW, budget="500", fixed="15")
    state = await wallet(v, auth)
    assert len(state["copies"]) == 10 and Decimal(state["available"]) == 5000
    await command(v, "/copies/" + state["copies"][0]["id"], auth=auth, operation="stop")
    await command(v, path, auth=auth, quoted_at=NOW, budget="500", fixed="15")
    for plan in (await wallet(v, auth))["copies"]:
        await command(v, "/copies/" + plan["id"], auth=auth, operation="stop")
    assert Decimal((await wallet(v, auth))["available"]) == 10000
    await command(v, "/copies/" + owner_id, operation="stop")


async def test_pre_upgrade_copy_entries_remain_in_demo_history(venue):
    v = venue
    run = await command(v, "/copies", leader="kai", budget="500", fixed="50", mirror=True, quoted_at=NOW)
    state = await wallet(v)
    assert state["copies"][0]["origin"] == "copy"
    async with v.app.state.db.engine.begin() as conn:
        await conn.execute(text(
            "UPDATE exchange_entries SET detail = detail - 'origin' WHERE user_id=:uid AND kind='COPY_BUY'"
        ), {"uid": UUID(state["user"]["id"])})
    [entry] = (await report(v, "/orders", source="copy"))["items"]
    assert entry["source"] == "copy" and entry["leader"] == "kai"
    assert not (await report(v, "/orders", source="strategy"))["items"]
    assert (await report(v, "/review", source="copy"))["summary"]["fills"] == 1
    await command(v, "/copies/" + run["id"], operation="stop")
