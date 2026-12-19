"""Local rewards and contests are derived from fills, never client amounts."""

import asyncio
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from fd_paper_trading.paper_exchange import community
from test_exchange_security import PASSWORD, login
from test_paper_exchange import BASE, NOW, command, manage, order, submit, user, venue, wallet

COMMUNITY = BASE + "/community"
CLAIM = "/community/claim"
CONTEST = COMMUNITY + "/contest"


async def overview(v, auth=None):
    response = await v.client.get(COMMUNITY, headers=auth or v.auth)
    assert response.status_code == 200
    return response.json()


async def test_invite_signup_and_fee_rebate(venue):
    v = venue
    assert (await v.client.get(COMMUNITY)).status_code == 401
    code = (await overview(v))["code"]
    identity = {"email": f"{uuid4().hex}@example.invalid", "password": PASSWORD}
    path = "/api/v1/auth/register"
    bad = await v.client.post(path, json={**identity, "referral_code": "ZZZZZZZZZZZZ"})
    assert bad.status_code == 400
    assert (await v.client.post(path, json={**identity, "referral_code": code.lower()})).status_code == 201
    other = await login(v, identity["email"])
    assert (await overview(v, other))["code"] != code
    await submit(v, order(), auth=await user(v.client))
    await submit(v, order(limit_price="20000"), auth=other)
    assert Decimal((await overview(v))["available"]) == 0
    await submit(v, order(), auth=other)
    detail = await wallet(v, other)
    fee = Decimal(detail["history"]["entries"][0]["fee"])
    value = (fee / 10).quantize(Decimal("0.00000001"), rounding="ROUND_FLOOR")
    earned = await overview(v)
    assert earned["invited"] == earned["active"] == 1 and identity["email"] not in str(earned)
    assert Decimal(earned["available"]) == value > 0
    payload = {"request_id": str(uuid4()), "reward": "referral"}
    results = await asyncio.gather(*(command(v, CLAIM, **payload) for _ in range(2)))
    assert {r["replayed"] for r in results} == {False, True}
    await command(v, CLAIM, 409, reward="referral")
    await command(v, CLAIM, 422, reward="referral", amount="200")
    after = await wallet(v)
    assert Decimal(after["funding_account"]) == value == Decimal(after["net_flow"])
    assert Decimal(after["pnl"]) == 0
    assert after["history"]["entries"][0]["reward"] == "referral"
    assert Decimal((await overview(v))["claimed"]) == value


async def test_milestones_count_distinct_days_and_cannot_be_farmed_by_reset(venue):
    v = venue
    await command(v, CLAIM, 409, reward="first_fill")
    await submit(v, order())
    await submit(v, order(side="SELL"))
    assert (await overview(v))["days"] == 1
    await command(v, CLAIM, reward="first_fill")
    balance = await wallet(v)
    await command(v, "/assets", operation="reset", expected_sequence=balance["sequence"], confirm="RESET")
    await command(v, CLAIM, 409, reward="first_fill")
    await command(v, CLAIM, 409, reward="three_days")
    for day in [1, 2]:
        v.clock.now = NOW + 86400 * day
        await submit(v, order(quoted_at=v.clock.now))
    assert (await overview(v))["days"] == 3
    await command(v, CLAIM, reward="three_days")
    assert Decimal((await wallet(v))["funding_account"]) == 20


async def test_weekly_contest_excludes_pre_entry_lots_and_protects_identity(venue):
    v = venue
    position = order(product="futures", side="LONG", leverage=5)
    old = await submit(v, position)
    public = await user(v.client)
    owner = (await wallet(v))["user"]
    board = (await v.client.get(CONTEST, headers=v.auth)).json()
    start = board["week"]
    assert not board["mine"]
    join = {"week": start}
    assert (await v.client.post(CONTEST, headers=v.auth, json=join)).status_code == 204
    await submit(v, manage(), f"/{old['id']}/close")
    assert (await v.client.get(CONTEST, headers=v.auth)).json()["mine"]["exits"] == 0
    trade = await submit(v, order(product="futures", side="SHORT", leverage=5))
    await submit(v, manage(quantity="0.004"), f"/{trade['id']}/close")
    assert (await v.client.post(CONTEST, headers=v.auth, json=join)).status_code == 204
    closed = await submit(v, manage(), f"/{trade['id']}/close")
    result = (await v.client.get(CONTEST, headers=public)).json()
    mine = (await v.client.get(CONTEST, headers=v.auth)).json()["mine"]
    assert mine["exits"] == 2 and mine["mine"] and mine["rank"]
    assert closed["event"] == "CLOSED"
    assert not result["mine"] and any(row["nickname"] == mine["nickname"] for row in result["leaders"])
    assert owner["email"] not in str(result) and owner["id"] not in str(result)
    v.clock.now += 7 * 86400
    assert (await v.client.post(CONTEST, headers=v.auth, json=join)).status_code == 409
    assert not (await v.client.get(CONTEST, headers=v.auth)).json()["mine"]
    assert (await v.client.get(CONTEST + "?previous=true", headers=v.auth)).json()["mine"] == mine


async def test_first_wallet_read_during_contest_enrollment(venue, monkeypatch):
    v = venue
    enroll = community.enroll

    async def interleave(exchange, week):
        # The route already holds the user row. Wait for the first portfolio
        # request to block on us before enrollment also tries to create a wallet.
        tasks.create_task(wallet(v))
        blocked = text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                       "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
        while not await exchange.session.scalar(blocked):
            await asyncio.sleep(0.01)
        await enroll(exchange, week)

    monkeypatch.setattr(community, "enroll", interleave)
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        result = await v.client.post(CONTEST, headers=v.auth, json={"week": community.week_start(NOW)})
        assert result.status_code == 204, result.text
    assert (await v.client.get(CONTEST, headers=v.auth)).json()["mine"]
    state = await wallet(v)
    assert [row["kind"] for row in state["history"]["entries"]] == ["GRANT"]
