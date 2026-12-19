"""Customer support uses upstream queues, tickets and status history in a separate schema."""

import asyncio
from uuid import uuid4

from sqlalchemy import text

from test_exchange_security import api_token, login, role
from test_paper_exchange import BASE, user, venue, wallet

SUPPORT = BASE + "/support"


async def test_live_support_ticket_isolation_and_lifecycle(venue):
    v = venue
    person = await user(v.client)
    staff_email = (await wallet(v))["user"]["email"]
    await role(v, staff_email)
    agent = await login(v, staff_email)
    stranger = await user(v.client)
    assert (await v.client.get(SUPPORT, headers=await api_token(v, person))).status_code == 403
    assert (await v.client.get(SUPPORT + "?staff=1", headers=person)).status_code == 403
    question = {"title": "Order", "text": "Quoted {{ticket}} <b>price</b>", "category": "trading",
                "request_id": str(uuid4())}
    for key in ("text", "title"):
        invalid = await v.client.post(SUPPORT, json={**question, key: "bad\0input"}, headers=person)
        assert invalid.status_code == 422
    results = await asyncio.gather(*(v.client.post(SUPPORT, json=question, headers=person) for _ in range(2)))
    first, second = results
    assert first.status_code == 200 and first.json() == second.json()
    ticket = first.json()
    url = SUPPORT + "/" + str(ticket["id"])
    assert (await v.client.post(SUPPORT, headers=person, json={**question, "text": "Other"})).status_code == 409
    duplicate = {"request_id": question["request_id"], "action": "reply", "text": question["text"]}
    assert (await v.client.post(url, headers=person, json=duplicate)).status_code == 409
    assert ticket["state"] == "open" and ticket["messages"][0]["text"] == question["text"]
    assert (await v.client.get(url, headers=stranger)).status_code == 404
    assert (await v.client.get(url, headers=agent)).status_code == 404
    assert (await v.client.get(SUPPORT, headers=stranger)).json()["items"] == []
    listed = await v.client.get(SUPPORT + "?staff=1&view=open", headers=agent)
    assert listed.json()["items"][0]["id"] == ticket["id"]

    async def send(auth, action, msg=None, expected=200):
        r = await v.client.post(url + ("?staff=1" if auth == agent else ""), headers=auth,
                                json={"request_id": str(uuid4()), "action": action, "text": msg})
        assert r.status_code == expected, r.text
        return r.json()

    await send(stranger, "reply", "guess", 404)
    await send(person, "resolve", "invalid", 403)
    assert (await send(agent, "assign"))["mine"]
    response = {"request_id": str(uuid4()), "action": "reply", "text": "Checking"}
    for _ in range(2):
        post = await v.client.post(url + "?staff=1", headers=agent, json=response)
        assert post.json()["messages"][-1]["staff"] and len(post.json()["messages"]) == 2
    conflict = await v.client.post(url + "?staff=1", headers=agent, json={**response, "action": "resolve"})
    assert conflict.status_code == 409
    assert (await send(person, "reply", "Thanks"))["messages"][-1]["text"] == "Thanks"
    assert (await send(agent, "resolve", "Done"))["state"] == "resolved"
    assert (await send(person, "close"))["state"] == "closed"
    await send(agent, "reply", "late", 409)
    assert (await send(person, "reopen"))["state"] == "open"
    detail = await v.client.get(url, headers=person)
    assert len(detail.json()["messages"]) == 6 and staff_email not in detail.text
    assert detail.headers["cache-control"] == "no-store"
    async with v.app.state.db.engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM fd_support.helpdesk_ticket WHERE id=:id"), {"id": ticket["id"]}) == 1
        assert not await db.scalar(text("SELECT to_regclass('public.helpdesk_ticket')"))


async def test_support_message_cursors_are_exclusive_and_scoped_to_public_posts(venue):
    v = venue
    question = {"title": "History", "text": "First", "category": "account", "request_id": str(uuid4())}
    created = (await v.client.post(SUPPORT, json=question, headers=v.auth)).json()
    url = SUPPORT + "/" + str(created["id"])
    first_id = created["messages"][0]["id"]
    # Insert a long history in one operation, including a private note in the middle.
    async with v.app.state.db.engine.begin() as db:
        await db.execute(text("""
            INSERT INTO fd_support.helpdesk_followup (ticket_id, date, public, comment)
            SELECT :ticket, now(), n <> 30, 'Message ' || n FROM generate_series(1, 103) n ORDER BY n
        """), {"ticket": created["id"]})

    async def page(**params):
        response = await v.client.get(url, headers=v.auth, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    latest = await page()
    middle = await page(before=latest["messages"][0]["id"])
    oldest = await page(before=middle["messages"][0]["id"])
    assert latest["more"] and middle["more"] and not oldest["more"]
    assert [len(chunk["messages"]) for chunk in (latest, middle, oldest)] == [50, 50, 3]
    posts = oldest["messages"] + middle["messages"] + latest["messages"]
    assert [post["text"] for post in posts] == ["First", *(f"Message {n}" for n in range(1, 104) if n != 30)]
    assert (await page(before=first_id))["messages"] == []

    # Forward polling catches up over multiple pages, even when IDs are not consecutive.
    cursor, updates = first_id, []
    for more in (True, True, False):
        batch = await page(after=cursor)
        assert batch["more"] is more
        updates.extend(batch["messages"])
        cursor = updates[-1]["id"]
    assert updates == posts[1:]
    assert (await page(after=cursor))["messages"] == []
    assert (await v.client.get(url, headers=await user(v.client), params={"after": cursor})).status_code == 404
    for params in ({"before": 0}, {"after": -1}, {"after": 2**31}, {"after": first_id, "before": cursor}):
        assert (await v.client.get(url, headers=v.auth, params=params)).status_code == 422

    # Retrying the same action with a newer read cursor must not create another message.
    payload = {"request_id": str(uuid4()), "action": "close"}
    closed = (await v.client.post(url, headers=v.auth, params={"after": cursor}, json=payload)).json()
    assert closed["state"] == "closed" and len(closed["messages"]) == 1
    last_id = closed["messages"][0]["id"]
    retry = await v.client.post(url, headers=v.auth, params={"after": last_id}, json=payload)
    assert retry.status_code == 200 and retry.json()["messages"] == []
    assert (await page(after=cursor))["messages"] == closed["messages"]
