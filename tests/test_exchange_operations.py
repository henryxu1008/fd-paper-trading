"""Administrative queries and opt-in stats operate on the isolated venue."""

import csv
from io import StringIO
from uuid import uuid4

from fd_paper_trading.paper_exchange.access import AdminAudit
from fd_paper_trading.paper_exchange.catalogue import DAY, PAIRS
from test_exchange_security import ADMIN, api_token, login, role
from test_exchange_strategies import publish
from test_paper_exchange import BASE, NOW, command, user, venue, wallet


async def test_admin_overview_and_full_filtered_export(venue):
    v = venue
    operator = (await wallet(v, await user(v.client)))["user"]
    await role(v, operator["email"])
    auth = await login(v, operator["email"])
    token = await api_token(v, auth)
    for path in ("/audit.csv", "/overview"):
        assert (await v.client.get(ADMIN + path)).status_code == 401
        for denied in (v.auth, token):
            assert (await v.client.get(ADMIN + path, headers=denied)).status_code == 403
    page = await v.client.get(ADMIN + "/overview", headers=auth)
    assert page.status_code == 200, page.text
    assert page.headers["cache-control"] == "no-store"
    overview = page.json()
    assert sum(overview["quotes"].values()) == len(PAIRS)
    assert overview["counts"]["enabled"] >= 2
    assert overview["worker"]["status"] == "stopped"  # no ASGI lifespan for this fixture
    assert operator["email"] not in page.text
    key = uuid4().hex + "_%"
    async with v.app.state.db.session_factory() as db:
        for n in range(30):
            db.add(AdminAudit(actor=operator["email"], target="+" + key, action="debit", amount=1,
                              time=DAY + n, reason='=1+2,"quoted"\nnext line'))
        for action, ts, target in (("debit", DAY - 1, key), ("debit", DAY * 2, key),
                                   ("debit", DAY, key[:-2] + "ab"), ("credit", DAY, key)):
            db.add(AdminAudit(actor=operator["email"], target=target, action=action, time=ts, reason="Other"))
        await db.commit()
    filters = {"q": key, "action": "debit", "start": "1970-01-02", "end": "1970-01-02"}
    first = (await v.client.get(ADMIN + "/audit", headers=auth, params=filters)).json()
    assert len(first["items"]) == 25 and first["before"]
    more = (await v.client.get(ADMIN + "/audit", headers=auth, params={**filters, "before": first["before"]})).json()
    assert len(more["items"]) == 5 and more["before"] is None
    export = await v.client.get(ADMIN + "/audit.csv", headers=auth, params=filters)
    assert export.status_code == 200 and "no-store" in export.headers["cache-control"]
    assert export.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(StringIO(export.content.decode("utf-8-sig"))))
    assert [int(r["id"]) for r in rows] == [r["id"] for r in first["items"] + more["items"]]
    assert all(row["target"] == "'+" + key and row["reason"] == "'=1+2,\"quoted\"\nnext line" for row in rows)
    for params in ({"action": "invalid"}, {"start": "2025-02-02", "end": "2025-02-01"}):
        assert (await v.client.get(ADMIN + "/audit.csv", headers=auth, params=params)).status_code == 422


async def test_old_publications_stay_private_and_republication_starts_empty(venue):
    v = venue
    viewer = await user(v.client)
    plan, listing, alias = await publish(v)
    path = BASE + "/traders"
    assert (await v.client.get(path, params={"days": 8}, headers=viewer)).status_code == 422

    async def directory():
        response = await v.client.get(path, headers=viewer, params={"days": 30})
        assert response.status_code == 200, response.text
        assert plan not in response.text
        return {row["id"]: row["performance"] for row in response.json()["items"]}

    assert (await directory())[listing] is None
    await command(v, "/strategies/" + plan + "/unpublish")
    new = await command(v, "/strategies/" + plan + "/publish", alias=alias, share_performance=True)
    current = await directory()
    assert listing not in current
    public = new["execution"]["publication_id"]
    assert current[public] == {"fills": 0, "wins": 0, "exits": 0, "realized_pct": None}
    v.clock.now = NOW + DAY
    await v.app.state.exchange_sweeper.sweep()
    assert (await directory())[public]["fills"] == 1
    v.clock.now += DAY * 30
    assert (await directory())[public]["fills"] == 0
    await command(v, "/copies/" + plan, operation="stop")
