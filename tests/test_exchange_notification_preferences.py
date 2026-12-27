"""Personal filters never mutate the inbox, trading state, or device permissions."""
import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate
from fd_paper_trading.paper_exchange.models import Message
from test_exchange_security import api_token
from test_paper_exchange import BASE, MONDAY, NOW, order, submit, user, venue, wallet

URL = BASE + "/messages/preferences"


async def form(v):
    state = await wallet(v)
    return dict(owner=state["user"]["id"], **state["inbox"]["preferences"])


async def test_filter_updates_use_account_and_revision_without_writing_trades(venue):
    v = venue
    before = await wallet(v)
    body = await form(v)
    assert body["categories"] == ["trade", "price", "risk", "option"] and body["revision"] == 0
    other = await user(v.client)
    assert (await v.client.put(URL, json=body, headers=other)).status_code == 409
    assert (await v.client.put(URL, json=body, headers=await api_token(v, v.auth))).status_code == 403
    assert (await v.client.put(URL, json=body)).status_code == 401
    for change in (dict(categories=["risk", "risk"]), dict(categories=["other"]), dict(quiet_end=400),
                   dict(quiet_start=500, quiet_end=500), dict(quiet_start=1440, quiet_end=5),
                   dict(revision=False), dict(granted=True)):
        assert (await v.client.put(URL, json=body | change, headers=v.auth)).status_code in (400, 422)

    for revision in (0, 1):
        pending = [v.client.put(URL, json=dict(body, revision=revision, categories=choices), headers=v.auth)
                   for choices in ([], ["trade", "risk"])]
        a, b = sorted(await asyncio.gather(*pending), key=lambda x: x.status_code)
        assert a.status_code == 200 and b.status_code == 409
        assert "no-store" in a.headers["cache-control"]
        assert b.json()["error"]["code"] == "preferences_changed"
        assert a.json()["revision"] == revision + 1
        assert (await wallet(v))["inbox"]["preferences"] == a.json()
    assert (await wallet(v, other))["inbox"]["preferences"]["revision"] == 0
    assert (await wallet(v))["sequence"] == before["sequence"]


async def test_batch_does_not_hide_a_risk_warning_and_read_removes_eligibility(venue):
    v = venue
    body = dict(await form(v), categories=["risk"])
    assert (await v.client.put(URL, json=body, headers=v.auth)).status_code == 200
    async with v.app.state.db.session_factory() as db:
        risk = Message(user_id=UUID(body["owner"]), category="risk", kind="LIQUIDATION_RISK", occurred_at=NOW,
                       detail=dict(symbol="BTCUSDT"))
        db.add(risk)
        await db.commit()
        risk_id = risk.id
    await submit(v, order())
    result = (await wallet(v))["inbox"]
    assert result["unread"] == 2 and result["kind"] == "BUY"
    assert result["arrival"] == dict(id=risk_id, symbol="BTCUSDT", kind="LIQUIDATION_RISK", origin=None)
    marked = await v.client.post(BASE + "/messages/read", json=dict(id=risk_id), headers=v.auth)
    assert marked.json()["unread"] == 1 and marked.json()["arrival"] is None


@pytest.mark.parametrize(("start", "end", "in_quiet"), [(640, 642, True), (640, 100, True), (1200, 641, False)])
async def test_device_quiet_hours_use_utc_half_open_ranges_and_skip_backlog(venue, start, end, in_quiet):
    v = venue
    assert NOW // 60 % 1440 == 641
    body = dict(await form(v), quiet_start=start, quiet_end=end)
    assert (await v.client.put(URL, json=body, headers=v.auth)).status_code == 200
    await submit(v, order())
    state = (await wallet(v))["inbox"]
    assert state["unread"] == 1 and (state["arrival"] is None) == in_quiet
    v.clock.now = MONDAY + (1440 + end) * 60
    assert ((await wallet(v))["inbox"]["arrival"] is None) == in_quiet


async def test_notification_upgrade_and_rollback_preserve_device_opt_out(venue):
    db = venue.app.state.db
    async with db.engine.connect() as conn:
        await conn.execute(text("DROP TABLE exchange_notification_preferences"))
        with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
            await migrate.migrate(conn, db.exchange_source)
        await migrate.migrate(conn, db.exchange_source, "venue_58_history")
        await migrate.migrate(conn, db.exchange_source)
        await conn.execute(text("INSERT INTO exchange_notification_preferences(user_id, revision, categories) "
                                "SELECT id, 2, '{}' FROM users LIMIT 1"))
        await migrate.migrate(conn, db.exchange_source, "venue_58_history")
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT revision=2 AND cardinality(categories)=0 "
                                      "FROM exchange_notification_preferences"))
