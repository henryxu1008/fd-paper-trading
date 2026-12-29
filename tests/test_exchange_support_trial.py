"""Trial desk scenarios on the real Django support schema inside disposable PostgreSQL."""
import asyncio
from dataclasses import replace
from uuid import uuid4

from sqlalchemy import text

from test_exchange_trial import (
    ADMIN, CUSTOMER, INVITES, PASSWORD, VERIFY, configured, customer, login, register, site, staff,
)
from test_paper_exchange import BASE, venue

DESK = "/exchange/support"


async def agent(v, email):
    v.app.state.trial = replace(v.app.state.trial, limit=6)
    invited = await v.client.post(INVITES, headers=v.admin, json={**VERIFY, "email": email, "batch": "staff"})
    assert invited.status_code == 201
    registered = await register(v, email, v.mail[-1][1])
    assert registered.status_code == 201
    uid = registered.json()["id"]
    await role(v, uid, "member", "support")
    return uid, await login(v, email)


async def role(v, uid, previous, current):
    result = await v.client.post("/exchange/admin/users/" + uid + "/role", headers=v.admin, json=dict(
        request_id=str(uuid4()), role=current, previous_role=previous, password=PASSWORD, reason="Trial operations"))
    assert result.status_code == 200, result.text


async def question(v, category="bug", auth=None):
    response = await v.client.post(DESK, headers=auth or v.member, json={
        "category": category, "title": "Private receipt", "text": "Customer notes", "request_id": str(uuid4()),
    })
    assert response.status_code == 200, response.text
    return response.json()


async def act(v, ticket, auth, action, status=200, staff=True, **values):
    result = await v.client.post(DESK + "/" + str(ticket["id"]), params={"staff": staff}, headers=auth,
                                 json={"action": action, "request_id": str(uuid4()), **values})
    assert result.status_code == status, (action, result.text)
    return result.json()


async def test_trial_feedback_authorized_queues_and_atomic_claim(customer):
    v = customer
    first = await agent(v, "agent-a@example.com")
    second = await agent(v, "agent-b@example.com")
    ticket = await question(v, category="onboarding")
    detail = DESK + "/" + str(ticket["id"])
    assert "batch" not in ticket and "assignee_id" not in ticket
    denied = await v.client.get(DESK, headers=v.member, params={"batch": "default"})
    assert denied.status_code == 403
    assert (await v.client.get(DESK, headers=v.member, params={"staff": True})).status_code == 403
    queue = await v.client.get(DESK, headers=first[1], params={"staff": True})
    item = queue.json()["items"][0]
    assert not item["assigned"] and item["title"] == "" and item["batch"] == "default"
    assert "agents" not in queue.json() and "assignee_id" not in item
    for private in ("Customer notes", "Private receipt", CUSTOMER, ADMIN, "agent-a@example.com"):
        assert private not in queue.text
    assert (await v.client.get(detail, headers=first[1], params={"staff": True})).status_code == 404
    await act(v, ticket, first[1], "reply", 404, text="Reading before claim")
    await act(v, ticket, first[1], "assign", 403, assignee_id=second[0])
    await act(v, ticket, v.admin, "assign", 409, assignee_id=v.uid)

    claim = {"action": "assign", "request_id": str(uuid4())}
    results = await asyncio.gather(*(v.client.post(detail, params={"staff": True}, headers=auth, json=claim)
                                     for _, auth in (first, second)))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner, loser = (first, second) if results[0].status_code == 200 else (second, first)
    assigned = (await v.client.get(detail, params={"staff": True}, headers=winner[1])).json()
    assert assigned["mine"] and assigned["title"] == "Private receipt"
    assert assigned["first_response_at"] is None
    hidden = (await v.client.get(DESK, headers=loser[1], params={"staff": True})).json()
    assert hidden == {"items": [], "more": False, "batches": []}
    await act(v, ticket, winner[1], "unassign", 403)
    await act(v, ticket, loser[1], "resolve", 404, text="not mine")
    admin_view = (await v.client.get(DESK, headers=v.admin, params={"staff": True})).json()
    assert admin_view["items"][0]["assignee_id"] == winner[0]
    assert {a["id"] for a in admin_view["agents"]} == {winner[0], loser[0]}
    await act(v, ticket, v.admin, "assign", assignee_id=loser[0])
    assert (await v.client.get(detail, params={"staff": True}, headers=winner[1])).status_code == 404
    await act(v, ticket, winner[1], **claim, status=404)
    returned = await act(v, ticket, v.admin, "unassign")
    assert not returned["assigned"]
    await act(v, ticket, winner[1], **claim, status=404)
    await role(v, loser[0], "support", "member")
    await act(v, ticket, v.admin, "assign", 409, assignee_id=loser[0])
    assert (await v.client.get(DESK, headers=loser[1], params={"staff": True})).status_code == 401


async def test_trial_feedback_sla_followup_rating_and_reopening(customer):
    v = customer
    ticket = await question(v, "suggestion")
    assert ticket["due_at"] - ticket["created"] == 24 * 3600
    assert not ticket["overdue"] and ticket["first_response_at"] is None
    reread = await v.client.get(DESK + "/" + str(ticket["id"]), headers=v.member)
    assert reread.json()["due_at"] == ticket["due_at"]
    async with v.factory() as db:
        assert await db.scalar(text(
            "SELECT due_date = created + interval '24 hours' FROM fd_support.helpdesk_ticket WHERE id=:id"
        ), {"id": ticket["id"]})
    await act(v, ticket, v.admin, "followup", 409, text="Too soon")
    await act(v, ticket, v.member, "rate", 409, staff=False, rating=5)
    await act(v, ticket, v.member, "rate", 422, staff=False, rating=6)
    await act(v, ticket, v.member, "reply", 422, staff=False, rating=5, text="Bad score field")
    async with v.factory.begin() as db:
        await db.execute(text("UPDATE fd_support.helpdesk_ticket SET due_date=created-interval '1 hour'"))
    response = await act(v, ticket, v.admin, "reply", text="Looking into it")
    assert response["overdue"] and response["first_response_at"] >= response["created"]
    solved = await act(v, ticket, v.admin, "resolve", text="Please retry")
    assert solved["resolved_at"] >= solved["first_response_at"]
    assert solved["messages"][-1]["kind"] == "resolve"
    await act(v, ticket, v.member, "followup", 403, staff=False, text="Not staff")
    revisit = await act(v, ticket, v.admin, "followup", text="How did that go?")
    assert revisit["messages"][-1]["kind"] == "followup" and revisit["state"] == "resolved"
    await act(v, ticket, v.admin, "rate", 403, rating=5)
    reopened = await act(v, ticket, v.member, "reply", staff=False, text="Still blocked")
    assert reopened["state"] == "open" and reopened["resolved_at"] is None
    await act(v, ticket, v.admin, "resolve", text="Fixed")
    score = {"action": "rate", "rating": 4, "text": "Thanks", "request_id": str(uuid4())}
    first = await act(v, ticket, v.member, staff=False, **score)
    assert first["state"] == "closed" and first["rating"] == 4 and first["closed_at"] >= first["resolved_at"]
    assert first["messages"][-1]["kind"] == "rating" and first["messages"][-1]["rating"] == 4
    assert first == await act(v, ticket, v.member, staff=False, **score)
    await act(v, ticket, v.member, "rate", 409, staff=False, rating=1)
    assert "batch" not in first and ADMIN not in str(first)
    result = (await v.client.get(DESK, headers=v.admin, params={
        "staff": True, "category": "suggestion", "batch": "default", "view": "done"})).json()
    assert result["items"][0]["rating"] == 4 and result["batches"] == ["default"]
    for field, value in (("batch", "staff"), ("category", "onboarding")):
        assert (await v.client.get(DESK, headers=v.admin, params={"staff": True, field: value})).json()["items"] == []
    again = await act(v, ticket, v.member, "reopen", staff=False)
    assert again["rating"] is None and again["closed_at"] is None
    closed = await act(v, ticket, v.member, "close", staff=False)
    assert closed["rating"] is None and closed["messages"][-1]["kind"] == "close"
    assert [m["rating"] for m in closed["messages"] if m["kind"] == "rating"] == [4]


async def test_batch_filter_matches_the_invitation_and_disabled_agents_cannot_receive_tickets(customer):
    v = customer
    uid, support = await agent(v, "agent@example.com")
    original = await question(v)
    named = await question(v, auth=support)
    for name, expected in (("default", original), ("STAFF", named)):
        result = await v.client.get(DESK, headers=v.admin, params={"staff": True, "batch": name})
        assert result.status_code == 200, result.text
        assert result.json()["batches"] == ["default", "staff"]
        assert [row["id"] for row in result.json()["items"]] == [expected["id"]]
    invalid = await v.client.get(DESK, headers=v.admin, params={"staff": True, "batch": "unknown!"})
    assert invalid.status_code == 422
    await act(v, original, v.admin, "assign", assignee_id=uid)
    response = await v.client.post("/exchange/admin/users/" + uid, headers=v.admin, json=dict(
        request_id=str(uuid4()), password=PASSWORD, reason="Pause trial access", action="disable"))
    assert response.status_code == 200
    assert (await v.client.get(DESK, headers=support, params={"staff": True})).status_code == 401
    assert (await v.client.get(DESK, headers=v.admin, params={"staff": True})).json()["agents"] == []
    await act(v, original, v.admin, "unassign")
    await act(v, original, v.admin, "assign", status=409, assignee_id=uid)


async def test_personal_venue_rejects_trial_extensions(venue):
    v = venue
    url = BASE + "/support"
    query = dict(category="bug", title="First", text="Private", request_id=str(uuid4()))
    assert (await v.client.post(url, headers=v.auth, json=query)).status_code == 422
    query["category"] = "other"
    ordinary = (await v.client.post(url, headers=v.auth, json=query)).json()
    assert "batch" not in ordinary and "first_response_at" not in ordinary
    payload = dict(action="rate", rating=4, request_id=str(uuid4()))
    assert (await v.client.post(url + "/" + str(ordinary["id"]), headers=v.auth, json=payload)).status_code == 422
