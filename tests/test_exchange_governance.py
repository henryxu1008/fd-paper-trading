"""Real PostgreSQL locks and API boundaries for practice venue governance."""

import asyncio
import csv
from decimal import Decimal
from io import StringIO
from uuid import uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange.access import AdminAudit
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.community import week_start
from fd_paper_trading.paper_exchange.governance import Bulletin
from test_exchange_security import PASSWORD, api_token, login, role
from test_paper_exchange import BASE, NOW, order, submit, user, venue, wallet

PORTAL = "/community/portal"
CONTENT = "/admin/content"
REPORT = "/admin/analytics"


async def read(v, auth, path, status=200):
    r = await v.client.get(BASE + path, headers=auth)
    assert r.status_code == status, (path, r.text)
    if status == 200:
        assert "no-store" in r.headers["cache-control"]
        return r.content.decode("utf-8-sig") if "text/csv" in r.headers["content-type"] else r.json()


async def write(v, auth, path, status=200, **fields):
    body = {"request_id": str(uuid4())}
    if path.startswith("/admin/"):
        body.update(password=PASSWORD, reason="practice test")
    response = await v.client.post(BASE + path, headers=auth, json=body | fields)
    assert response.status_code == status, (path, response.text)
    return response.json()


async def administrator(v):
    owner = (await wallet(v, await user(v.client)))["user"]
    await role(v, owner["email"])
    return await login(v, owner["email"])


async def delegate(v, admin, name):
    target = (await wallet(v))["user"]
    path = f"/admin/users/{target['id']}/role"
    await write(v, admin, path, role=name, previous_role="member")
    await read(v, v.auth, PORTAL, 401)
    return await login(v, target["email"])


@pytest.mark.parametrize("name,granted", [
    ("analyst", {REPORT, REPORT + ".csv"}),
    ("operator", {REPORT, CONTENT}),
    ("auditor", {"/admin/overview", "/admin/traces", "/admin/metrics", "/admin/audit", "/admin/audit.csv"}),
    ("moderator", {"/social/reports", "/social/appeals"}),
    ("support", {"/support?staff=true"}),
])
async def test_permission_matrix(venue, name, granted):
    v = venue
    admin = await administrator(v)
    actor = await delegate(v, admin, name)
    assert (await read(v, actor, PORTAL))["role"] == name
    for path in ["/admin/users", CONTENT, REPORT, REPORT + ".csv", "/admin/overview", "/admin/traces",
                 "/admin/metrics", "/admin/audit", "/admin/audit.csv", "/social/reports", "/social/appeals",
                 "/support?staff=true"]:
        r = await v.client.get(BASE + path, headers=actor)
        assert r.status_code == (200 if path in granted else 403), (name, path, r.text)
    target = (await wallet(v, actor))["user"]
    path = f"/admin/users/{target['id']}"
    await write(v, actor, path, 403, action="credit", amount="1")
    await write(v, actor, path + "/role", 403, role="analyst", previous_role=name)
    if name != "moderator":
        await write(v, actor, "/social/reports/1/resolve", 403, action="hide", password=PASSWORD, reason="blocked")
        await write(v, actor, "/social/appeals/1/resolve", 403, action="restore", password=PASSWORD, reason="blocked")
    if name != "operator":
        await write(v, actor, "/admin/settings", 403, revision=1, enrollment_open=False, claims_open=False)


async def test_grant_and_revoke_invalidate_credentials_and_protect_admins(venue):
    v = venue
    admin = await administrator(v)
    target = (await wallet(v))["user"]
    admin_id = (await wallet(v, admin))["user"]["id"]
    path = f"/admin/users/{target['id']}/role"
    token = await api_token(v, v.auth)
    await read(v, None, PORTAL, 401)
    await read(v, token, PORTAL, 403)
    assert (await read(v, v.auth, PORTAL))["permissions"] == []
    await write(v, admin, f"/admin/users/{admin_id}/role", 403, previous_role="member", role="operator")
    await write(v, admin, path, 422, previous_role="member", role="admin")
    change = dict(request_id=str(uuid4()), role="operator", previous_role="member")
    await write(v, admin, path, 403, **change, password="bad password")
    replies = await asyncio.gather(*(write(v, admin, path, **change) for _ in range(2)))
    assert replies[0]["id"] == replies[1]["id"] and replies[0]["replayed"] != replies[1]["replayed"]
    await write(v, admin, path, 409, **(change | {"role": "support"}))
    await write(v, admin, path, 409, previous_role="member", role="auditor")
    await read(v, token, "/portfolio", 401)
    actor = await login(v, target["email"])
    current = await read(v, admin, "/admin/users?q=" + target["email"])
    assert current["users"][0]["role"] == "operator"
    await read(v, await api_token(v, actor), CONTENT, 403)
    await write(v, admin, path, previous_role="operator", role="member")
    await read(v, actor, CONTENT, 401)
    await read(v, await login(v, target["email"]), CONTENT, 403)
    async with v.app.state.db.session_factory() as db:
        records = (await db.scalars(select(AdminAudit).where(
            AdminAudit.action == "set_role", AdminAudit.target == target["email"]).order_by(AdminAudit.id))).all()
        assert [r.intent["fields"]["role"] for r in records] == ["operator", "member"]
        assert all(PASSWORD not in str(r.intent) for r in records)


async def test_reactivation_and_cli_demotion_do_not_restore_previous_grants(venue):
    v = venue
    admin = await administrator(v)
    target = (await wallet(v))["user"]
    actor = await delegate(v, admin, "moderator")
    path = f"/admin/users/{target['id']}"
    assert (await v.client.post(BASE + "/security/recovery", headers=actor,
                                json={"current_password": PASSWORD})).status_code == 200
    assert (await read(v, actor, "/security"))["recovery_enabled"]
    await write(v, admin, path, action="disable")
    await read(v, actor, "/social/reports", 401)
    await write(v, admin, path + "/role", 409, previous_role="member", role="operator")
    await write(v, admin, path, action="enable")
    restored = await login(v, target["email"])
    await read(v, restored, "/social/reports", 403)
    assert not (await read(v, restored, "/security"))["recovery_enabled"]
    logs = await read(v, admin, "/admin/audit?action=set_role")
    assert logs["items"][0]["change"] == "moderator → member"
    await write(v, admin, path + "/role", previous_role="member", role="auditor")
    await role(v, target["email"])
    await role(v, target["email"], grant=False)
    await read(v, await login(v, target["email"]), "/admin/audit", 403)


def item(**fields):
    return dict(kind="activity", title="Practice challenge", body="Try the sandbox", start=NOW,
                end=NOW + 300, published=True) | fields


async def test_portal_cursors_cannot_reveal_drafts_or_expired_content(venue):
    v = venue
    async with v.app.state.db.session_factory() as db:
        hidden = uuid4().hex
        public = [Bulletin(**item(revision=1)) for _ in range(21)]
        db.add_all(public + [Bulletin(**item(revision=1, title=hidden, published=False)),
                             Bulletin(**item(revision=1, title=hidden, start=NOW - 1, end=NOW))])
        await db.commit()
    portal = await read(v, v.auth, PORTAL)
    assert hidden not in str(portal)
    first = portal["activities"]
    assert len(first) == 20 and first[-1]["id"] == portal["activities_before"]
    page = await read(v, v.auth, f"/community/content?kind=activity&before={portal['activities_before']}")
    assert hidden not in str(page)
    assert {b.id for b in public} <= {row["id"] for row in first + page["items"]}
    assert not {row["id"] for row in first}.intersection(row["id"] for row in page["items"])
    await read(v, v.auth, "/community/content", 422)
    await read(v, v.auth, "/community/content?kind=all", 422)


async def test_scheduled_publication_revision_locks_and_join_replay(venue):
    v = venue
    actor = await delegate(v, await administrator(v), "operator")
    visitor = await user(v.client)
    before = await wallet(v, visitor)
    await write(v, actor, CONTENT, 422, **item(end=NOW))
    await write(v, actor, CONTENT, 422, **item(title="invalid\0"))
    notice = await write(v, actor, CONTENT, **item(kind="announcement", start=NOW + 1))
    args = item(published=False, request_id=str(uuid4()))
    out = await write(v, actor, CONTENT, **args)
    assert (await write(v, actor, CONTENT, **args))["id"] == out["id"]
    await write(v, actor, CONTENT, 409, **(args | {"body": "changed request"}))
    edit = f"{CONTENT}/{out['id']}"
    join = f"/community/activities/{out['id']}/join"
    portal = await read(v, visitor, PORTAL)
    assert not any(i["id"] == notice["id"] for i in portal["announcements"])
    assert not any(i["id"] == out["id"] for i in portal["activities"])
    await write(v, visitor, join, 409, revision=1)
    await write(v, actor, edit, **item(revision=1))
    await write(v, actor, edit, 409, **item(revision=1))
    await write(v, visitor, join, 409, revision=1)
    await write(v, visitor, f"/community/activities/{notice['id']}/join", 409, revision=1)
    v.clock.now += 1
    request = dict(revision=2, request_id=str(uuid4()))
    await asyncio.gather(*(write(v, visitor, join, **request) for _ in range(2)))
    portal = await read(v, visitor, PORTAL)
    assert portal["announcements"][0]["id"] == notice["id"]
    activity = portal["activities"][0]
    assert activity["participants"] == 1 and activity["joined"]
    assert before["user"]["email"] not in str(portal)
    await write(v, actor, edit, 409, **item(revision=2, title="changed after opt-in"))
    await write(v, actor, edit, **item(revision=2, published=False))
    assert not any(i["id"] == out["id"] for i in (await read(v, visitor, PORTAL))["activities"])
    assert (await write(v, visitor, join, **request))["joined"]
    assert (await read(v, actor, CONTENT))["items"][0]["participants"] == 1
    v.clock.now = NOW + 300
    assert not any(i["id"] == notice["id"] for i in (await read(v, visitor, PORTAL))["announcements"])
    assert (await wallet(v, visitor))["sequence"] == before["sequence"]


async def test_switches_gate_real_claims_and_enrollment_without_losing_entitlements(venue):
    v = venue
    admin = await administrator(v)
    initial = (await read(v, v.auth, PORTAL))["settings"]
    await submit(v, order())
    claim = dict(reward="first_fill", request_id=str(uuid4()))
    await write(v, v.auth, "/community/claim", **claim)
    path = "/admin/settings"
    await write(v, admin, path, revision=initial["revision"], claims_open=False, enrollment_open=False)
    try:
        await write(v, admin, path, 409, **initial)
        assert (await write(v, v.auth, "/community/claim", **claim))["replayed"]
        for key in ("first_fill", "referral"):
            denied = await write(v, v.auth, "/community/claim", 409, reward=key)
            assert denied["error"]["code"] == "claims_closed"
        r = await v.client.post(BASE + "/community/contest", headers=v.auth, json={"week": week_start(NOW)})
        assert r.status_code == 409 and r.json()["error"]["code"] == "enrollment_closed"
    finally:
        await write(v, admin, path, **(initial | {"revision": initial["revision"] + 1}))
    r = await v.client.post(BASE + "/community/contest", headers=v.auth, json={"week": week_start(NOW)})
    assert r.status_code == 204


async def test_analytics_aggregate_only_distinct_accounts_and_audited_export(venue):
    v = venue
    admin = await administrator(v)
    auth = await delegate(v, admin, "analyst")
    visitor = await user(v.client)
    account = (await wallet(v, visitor))["user"]
    await read(v, auth, REPORT + "?days=1", 422)
    before = await read(v, auth, REPORT + "?days=7")
    fees = Decimal(0)
    for _ in range(2):
        await submit(v, order(), auth=visitor)
        fees += Decimal((await wallet(v, visitor))["history"]["entries"][0]["fee"])
        content = await write(v, admin, CONTENT, **item())
        await write(v, visitor, f"/community/activities/{content['id']}/join", revision=1)
    report = await read(v, auth, REPORT + "?days=7")
    totals = report["totals"]
    assert len(report["daily"]) == 7 and report["start"] == NOW // DAY * DAY - 6 * DAY
    for key, delta in (("traders", 1), ("fills", 2), ("participants", 1)):
        assert totals[key] == before["totals"][key] + delta
    assert Decimal(totals["fees"]) == Decimal(before["totals"]["fees"]) + fees
    export = await read(v, auth, REPORT + ".csv?days=7")
    assert account["email"] not in export + str(report) and account["id"] not in export + str(report)
    rows = list(csv.DictReader(StringIO(export)))
    assert len(rows) == 8 and rows[-1]["day_utc"] == "TOTAL" and int(rows[-1]["fills"]) == totals["fills"]
    await read(v, auth, "/admin/audit.csv", 403)
    logs = await read(v, admin, "/admin/audit?action=analytics_export")
    assert logs["items"][0]["target"] == "analytics/7d"
    await read(v, admin, "/admin/audit.csv")
    logs = await read(v, admin, "/admin/audit?action=audit_export")
    assert logs["items"][0]["target"] == "audit.csv"
    v.clock.now += 7 * DAY
    assert (await read(v, auth, REPORT + "?days=7"))["totals"]["participants"] == 0
