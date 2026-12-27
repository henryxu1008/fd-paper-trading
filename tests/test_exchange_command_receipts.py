"""The reconnection path reads only already committed, owner-scoped evidence."""
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from fd_paper_trading.paper_exchange.models import Entry, Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_security import api_token
from test_paper_exchange import BASE, order, submit, user, venue


async def counts(v):
    async with v.app.state.db.session_factory() as db:
        return [await db.scalar(select(func.count()).select_from(model)) for model in (Wallet, Entry)]


async def test_missing_receipt_never_creates_a_wallet_or_reveals_a_different_owner(venue):
    v = venue
    command = order()
    url = BASE + "/commands/" + command["request_id"]
    assert (await v.client.get(url)).status_code == 401
    assert (await v.client.get(url, headers=await api_token(v, v.auth))).status_code == 403
    before = await counts(v)
    response = await v.client.get(url, headers=v.auth)
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    assert response.json()["result"] is None
    assert await counts(v) == before
    first = await submit(v, command)
    assert first["sequence"] == 2  # grant and fill
    other = await user(v.client)
    unseen = (await v.client.get(url, headers=other)).json()
    assert unseen["result"] is None and unseen["owner_id"] != response.json()["owner_id"]
    second = await submit(v, dict(command, quantity="0.02"), auth=other)
    assert first["id"] != second["id"]
    for headers, expected in ((v.auth, first), (other, second)):
        result = (await v.client.get(url, headers=headers)).json()
        assert result["request_id"] == command["request_id"]
        assert result["result"] == dict(expected, replayed=True)
        assert "intent" not in result


@pytest.mark.parametrize("kwargs", [{}, {"time_in_force": "FOK"}, {"limit_price": "100", "post_only": True}])
async def test_repeated_lookups_skip_synchronization_and_preserve_original_receipts(venue, monkeypatch, kwargs):
    v = venue
    command = order(**kwargs)
    original = await submit(v, command)
    expected = {command["request_id"]: original}
    if original["event"] == "HOLD":
        cancel = dict(request_id=str(uuid4()))
        expected[cancel["request_id"]] = await submit(v, cancel, "/" + original["id"] + "/cancel")
    before = await counts(v)
    v.clock.advance(5000)

    async def forbidden(*args, **kw):
        pytest.fail("A receipt lookup tried to settle, replay or trade")

    monkeypatch.setattr(Exchange, "synchronize", forbidden)
    monkeypatch.setattr(Exchange, "execute", forbidden)
    for key, receipt in expected.items():
        rows = await asyncio.gather(*(v.client.get(BASE + "/commands/" + key, headers=v.auth) for _ in range(3)))
        assert all(r.json()["result"] == dict(receipt, replayed=True) for r in rows)
    assert await counts(v) == before
