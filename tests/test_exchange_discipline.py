"""Owner-only discipline policies and the actual locked wallet on disposable PostgreSQL."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange.access import Login
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from test_exchange_journal import listing, save as annotate
from test_exchange_bots import grid
from test_exchange_developer import api, auth, payload
from test_exchange_review import report
from test_exchange_risk import Samples
from test_exchange_security import PASSWORD, api_token, profile
from test_exchange_strategies import dca
from test_paper_exchange import BASE, DAY, MONDAY, NOW, command, manage, order, submit, user, venue, wallet

PATH = BASE + "/discipline"


def limits(version=0, **changes):
    return dict(version=version, current_password=PASSWORD, max_orders=None, max_loss=None) | changes


async def get(v, headers=None):
    result = await v.client.get(PATH, headers=headers or v.auth)
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    return result.json()


async def save(v, version=0, **changes):
    result = await v.client.put(PATH, headers=v.auth, json=limits(version, **changes))
    assert result.status_code == 200, result.text
    return result.json()


async def cooldown(v, version=0, minutes=15, status=200):
    data = dict(version=version, current_password=PASSWORD, minutes=minutes)
    result = await v.client.post(PATH + "/cooldown", headers=v.auth, json=data)
    assert result.status_code == status, result.text
    return result.json()


async def test_only_interactive_owner_can_read_modify_or_start_a_break(venue, caplog):
    v = venue
    key = auth(await api(v, v.auth, "/keys", payload("trade")))
    legacy = await api_token(v, v.auth)
    for headers, status in (({}, 401), (key, 401), (legacy, 403)):
        assert (await v.client.get(PATH, headers=headers)).status_code == status
        assert (await v.client.put(PATH, headers=headers, json=limits())).status_code == status
        data = dict(version=0, current_password=PASSWORD, minutes=60)
        assert (await v.client.post(PATH + "/cooldown", headers=headers, json=data)).status_code == status
    before = await get(v)
    assert before == dict(version=0, max_loss=None, max_orders=None, cooldown_until=None, now=NOW,
                          day_start=MONDAY, day_end=MONDAY + DAY, orders=0, realized_pnl="0", blocked=[])
    for name, value in (
        ("max_orders", 0), ("max_orders", 1001), ("max_orders", True), ("version", -1),
        ("max_loss", "1.001"), ("max_loss", "0"), ("max_loss", "1000000000.01"),
        ("max_loss", "1e2"), ("max_loss", 1), ("cooldown_until", 0), ("user_id", str(uuid4())),
    ):
        result = await v.client.put(PATH, headers=v.auth, json=limits(**{name: value}))
        assert result.status_code == 422 and PASSWORD not in result.text
    for duration in (True, 15.0, 90, "60", -15):
        await cooldown(v, minutes=duration, status=422)
    for method, url, data in (("PUT", PATH, limits()), ("POST", PATH + "/cooldown", dict(version=0, minutes=15))):
        result = await v.client.request(method, url, headers=v.auth, json=data | {"current_password": "invalid"})
        assert result.status_code == 403
    assert await get(v) == before
    await save(v, max_orders=1000, max_loss="1000000000")
    await cooldown(v, version=1)
    assert await get(v, await user(v.client)) == before
    events = (await profile(v, v.auth))["events"]
    assert {e["action"] for e in events} >= {"discipline_update", "discipline_cooldown"}
    assert PASSWORD not in str((events, caplog.text, list(v.app.state.telemetry.recent.rows)))


async def test_concurrent_policy_edits_are_serial_and_cannot_shorten_a_break(venue):
    v = venue
    # No wallet is necessary just to view or set personal limits.
    await get(v)
    body = dict(current_password=PASSWORD, minutes=60, version=0)
    a, b = await asyncio.gather(*(v.client.post(PATH + "/cooldown", headers=v.auth, json=body) for _ in range(2)))
    ok, conflict = sorted([a, b], key=lambda result: result.status_code)
    assert ok.status_code == 200 and conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "discipline_conflict"
    assert ok.json()["cooldown_until"] == NOW + 3600
    assert (await cooldown(v, version=1, status=409))["error"]["code"] == "discipline_cooldown"
    saved = await save(v, version=1, max_orders=2)
    assert saved["version"] == 2 and saved["cooldown_until"] == NOW + 3600
    assert (await v.client.put(PATH, headers=v.auth, json=limits(1))).status_code == 409
    async with v.app.state.db.session_factory() as db:
        owner = await db.scalar(select(Login.user_id).where(Login.instance == v.app.state.exchange_instance))
        assert owner is not None and await db.get(Wallet, owner) is None
    v.clock.now += 3599
    # Synthetic quotes are on the even-second grid. Breaks use elapsed wall seconds.
    result = await submit(v, order(quoted_at=v.clock.now - 1), status=409)
    assert result["error"]["code"] == "discipline_cooldown"
    v.clock.now += 1
    assert (await get(v))["cooldown_until"] is None
    await submit(v, order(quoted_at=v.clock.now))
    assert (await cooldown(v, version=2))["version"] == 3


async def test_last_slot_serializes_browser_and_api_and_preserves_request_replays(venue):
    v = venue
    key = auth(await api(v, v.auth, "/keys", payload("trade")))
    await save(v, max_orders=1)
    attempts = [(v.auth, "/orders", order()), (key, "/developer/orders", order())]
    results = await asyncio.gather(*(v.client.post(BASE + path, headers=h, json=data) for h, path, data in attempts))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(i for i in (0, 1) if results[i].status_code == 200)
    assert results[1 - winner].json()["error"]["code"] == "discipline_orders"
    _, _, accepted = attempts[winner]
    assert (await api(v, key, "/orders", accepted))["replayed"]
    assert (await submit(v, accepted))["replayed"]
    mismatch = await submit(v, accepted | {"quantity": "0.02"}, status=409)
    assert mismatch["error"]["code"] == "idempotency_conflict"
    assert (await get(v))["orders"] == 1
    assert (await submit(v, order(), auth=await user(v.client)))["event"] == "BUY"


async def test_partial_gtc_resting_fills_remain_one_command_and_covered_sales_are_free(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100, depth=1)
    await save(v, max_orders=1)
    await submit(v, order(time_in_force="FOK", quantity="2"), status=409)
    assert (await get(v))["orders"] == 0
    buy = order(limit_price="101", quantity="3", time_in_force="GTC")
    first = await submit(v, buy)
    assert first["execution"]["resting"] and (await get(v))["orders"] == 1
    tape.publish(1, 100, depth=1)
    await tape.settle()
    await submit(v, {"request_id": str(uuid4())}, "/" + first["id"] + "/cancel")
    assert Decimal((await wallet(v))["holdings"][0]["quantity"]) == 2
    await submit(v, order(side="SELL", limit_price="120", quantity="1"))
    await submit(v, order(side="SELL", quantity="1"))
    assert (await get(v))["orders"] == 1


async def test_net_realized_limit_includes_conversions_and_survives_cash_reset_until_midnight(venue):
    v = venue
    await save(v, max_loss="0.01")
    buy = await command(v, "/assets", operation="convert", amount="100", from_asset="USDT", to_asset="BTC",
                        quoted_at=NOW)
    assert (await get(v))["orders"] == 1
    await command(v, "/assets", operation="convert", amount=buy["execution"]["quantity"], from_asset="BTC",
                  to_asset="USDT", quoted_at=NOW)
    stopped = await get(v)
    assert stopped["blocked"] == ["discipline_loss"]
    assert Decimal(stopped["realized_pnl"]) == Decimal((await report(v, "/review"))["summary"]["realized_pnl"])
    await command(v, "/assets", operation="reset", expected_sequence=(await wallet(v))["sequence"], confirm="RESET")
    assert await get(v) == stopped
    await command(v, "/assets", operation="deposit", amount="500")
    result = await command(v, "/assets", operation="convert", amount="100", from_asset="USDT", to_asset="BTC",
                           quoted_at=NOW, status=409)
    assert result["error"]["code"] == "discipline_loss"
    assert await get(v) == stopped
    v.clock.now = MONDAY + DAY
    fresh = await get(v)
    assert fresh["orders"] == 0 and Decimal(fresh["realized_pnl"]) == 0 and not fresh["blocked"]
    await submit(v, order(quoted_at=v.clock.now))


@pytest.mark.parametrize("delay,invalid", [(2, None), (DAY, None), (DAY, "invalid")])
async def test_incomplete_close_does_not_publish_partial_totals_or_allow_new_risk(venue, delay, invalid):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    opened = await submit(v, order(product="futures", side="LONG", leverage=2, quantity="2"))
    close = "/" + opened["id"] + "/close"
    await submit(v, manage(quantity="1"), close)
    tape.publish(delay, 100)
    now = v.clock.now
    await submit(v, manage(quoted_at=now), close)
    pending = await submit(v, order(quoted_at=now, limit_price="50", quantity="1"))
    await submit(v, order(quoted_at=now, quantity="1"))
    assert (await save(v, max_loss="50"))["blocked"] == []
    async with v.app.state.db.session_factory.begin() as db:
        final = await db.scalar(select(Entry).where(Entry.kind == "CLOSED"))
        sequence = final.sequence
        detail = {k: val for k, val in final.detail.items() if k != "realized_pnl"}
        final.detail = detail if invalid is None else {**detail, "realized_pnl": invalid}
    state = await get(v)
    assert state["realized_pnl"] is None and state["blocked"] == ["discipline_evidence_gap"]
    blocked = await submit(v, order(quoted_at=now), status=409)
    assert blocked["error"]["code"] == "discipline_evidence_gap"
    await submit(v, {"request_id": str(uuid4())}, "/" + pending["id"] + "/cancel")
    sale = await submit(v, order(quoted_at=now, side="SELL", quantity="1"))
    assert (await annotate(v, opened["id"]))["realized_pnl"] is None
    assert (await annotate(v, sale["id"]))["realized_pnl"] is not None
    journal = await listing(v)
    assert journal["summary"]["realized_pnl"] is None
    assert journal["by_tag"][0]["realized_pnl"] is None
    receipt = await v.client.get(f"{BASE}/accounting/entries/{sequence}", headers=v.auth)
    assert receipt.status_code == 200 and receipt.json()["realized_pnl"] is None
    history = (await wallet(v))["history"]["entries"]
    assert next(e for e in history if e["sequence"] == sequence)["realized_pnl"] is None
    assert not (await save(v, version=1, max_orders=100))["blocked"]
    await submit(v, order(quoted_at=now))
    tape.publish(delay + DAY, 100)
    assert Decimal((await get(v))["realized_pnl"]) == 0


async def test_single_legacy_settlement_still_uses_its_own_trade_result(venue):
    v = venue
    await submit(v, order())
    sale = await submit(v, order(side="SELL"))
    before = await get(v)
    async with v.app.state.db.session_factory.begin() as db:
        entry = await db.scalar(select(Entry).where(Entry.kind == "SELL"))
        entry.detail = {k: val for k, val in entry.detail.items() if k != "realized_pnl"}
    assert await get(v) == before
    assert Decimal((await annotate(v, sale["id"]))["realized_pnl"]) == Decimal(before["realized_pnl"])


async def test_expiry_realized_during_the_command_blocks_that_same_command(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    await save(v, max_loss="0.05")
    await submit(v, order(product="options", side="CALL", duration=60, quantity="1"))
    assert not (await get(v))["blocked"]
    tape.publish(60, 100)
    result = await submit(v, order(quoted_at=v.clock.now), status=409)
    assert result["error"]["code"] == "discipline_loss"
    status = await get(v)
    assert status["orders"] == 1 and Decimal(status["realized_pnl"]) == Decimal("-0.05")
    assert status["blocked"] == ["discipline_loss"] and not (await wallet(v))["active"]


async def test_cooldown_survives_midnight_while_yesterdays_resting_order_can_still_fill(venue):
    v = venue
    midnight = MONDAY + DAY
    tape = Samples(v)
    tape.publish(midnight - NOW - 1, 105)
    await save(v, max_orders=1)
    intent = order(quantity="1", limit_price="100", quoted_at=v.clock.now)
    assert (await submit(v, intent))["event"] == "HOLD"
    stopped = await cooldown(v, version=1)
    assert stopped["blocked"] == ["discipline_cooldown", "discipline_orders"]
    tape.publish(midnight - NOW, 99)
    await tape.settle()
    status = await get(v)
    assert status["orders"] == 0 and status["blocked"] == ["discipline_cooldown"]
    assert status["cooldown_until"] == stopped["cooldown_until"]
    assert Decimal((await wallet(v))["holdings"][0]["quantity"]) == 1
    assert (await submit(v, intent))["replayed"]
    await submit(v, order(side="SELL", quantity="1", quoted_at=midnight))
    assert (await get(v))["orders"] == 0


async def test_protection_and_exits_allowed_while_new_positions_and_automation_blocked(venue):
    v = venue
    position = await submit(v, order(product="futures", side="SHORT", quantity="0.02", leverage=10))
    path = "/" + position["id"]
    plan = await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    control = "/copies/" + plan["id"]
    await command(v, control, operation="pause")
    await command(v, control, operation="resume")
    assert (await get(v))["orders"] == 3
    await save(v, max_orders=3)
    assert (await cooldown(v, version=1))["blocked"] == ["discipline_cooldown", "discipline_orders"]
    await command(v, control, operation="pause")
    for route, args in (
        (control, dict(operation="resume")),
        ("/copies", dict(leader="kai", budget="100", quoted_at=NOW)),
        ("/traders/" + str(uuid4()) + "/copy", dict(budget="100", fixed="10", quoted_at=NOW)),
        ("/bots", grid()),
        ("/strategies", dca(quoted_at=NOW)),
        ("/orders", order(product="futures", side="LONG", leverage=10)),
        ("/orders", order(product="options", side="PUT", duration=60)),
    ):
        result = await command(v, route, status=409, **args)
        assert result["error"]["code"] == "discipline_cooldown"
    await command(v, control, operation="stop")
    await submit(v, manage(trail_pct="1.5"), path + "/protect")
    await submit(v, manage(quantity="0.007"), path + "/close")
    await submit(v, manage(), path + "/close")
    state = await get(v)
    assert state["orders"] == 3
    assert Decimal(state["realized_pnl"]) == Decimal((await report(v, "/review"))["summary"]["realized_pnl"])
    assert not (await wallet(v))["active"]
