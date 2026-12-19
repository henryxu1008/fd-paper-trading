"""Exercise social authorization, revocation, replay and moderation on real PostgreSQL."""

import asyncio
import json
from uuid import uuid4

from sqlalchemy import func, select

from fd_paper_trading.paper_exchange.social_models import Bookmark, Item
from test_exchange_security import PASSWORD, api_token, login, role
from test_exchange_strategies import publish
from test_paper_exchange import BASE, command, user, venue, wallet

ROOT = BASE + "/social"


async def read(v, path="/posts", *, auth=None, status=200, **params):
    response = await v.client.get(ROOT + path, headers=auth or v.auth, params=params)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


async def write(v, path="/posts", *, auth=None, status=200, **params):
    params.setdefault("request_id", str(uuid4()))
    response = await v.client.post(ROOT + path, headers=auth or v.auth, json=params)
    assert response.status_code == status, response.text
    return response.json()


async def start(v, **params):
    return (await write(v, text="My practice diary", consent=True, **params))["id"]


async def operator(v):
    auth = await user(v.client)
    email = (await wallet(v, auth))["user"]["email"]
    await role(v, email)
    return await login(v, email)


async def test_explicit_consent_private_identity_owner_lock_and_replay(venue):
    v = venue
    for path in ("/posts", "/posts/1/comments", "/reports", "/profile/Paper-AABBCCDD0011"):
        assert (await v.client.get(ROOT + path)).status_code == 401
    viewer = await user(v.client)
    account = await wallet(v)
    alias = (await read(v))["me"]
    assert alias.startswith("Paper-")
    await read(v, "/profile/" + alias, auth=viewer, status=404)
    await write(v, text="private", status=400)
    await write(v, text="  ", consent=True, status=400)
    await write(v, text="bad\0data", consent=True, status=400)
    await write(v, text="long" * 126, consent=True, status=422)
    await write(v, text="no impersonation", consent=True, author=alias, status=422)
    await write(v, text="no automatic posts", consent=True, auth=await api_token(v, v.auth), status=403)
    request = dict(text="  Hello\n<plain text> ", consent=True, request_id=str(uuid4()))
    a, b = await asyncio.gather(write(v, **request), write(v, **request))
    assert a["id"] == b["id"] and a["replayed"] != b["replayed"]
    await write(v, **(request | {"text": "edited"}), status=409)
    feed = await read(v, author=alias, auth=viewer)
    post, = feed["items"]
    assert post["author"] == alias and not post["mine"] and post["text"] == "Hello\n<plain text>"
    assert not post["reported"] and not post["saved"] and post["trader"] is None
    assert account["user"]["id"] not in json.dumps(feed) and account["user"]["email"] not in json.dumps(feed)
    assert (await read(v, view="mine"))["items"][0]["mine"]
    assert (await wallet(v))["sequence"] == account["sequence"]
    assert (await read(v, "/profile/" + alias, auth=viewer)) == {
        "author": alias, "mine": False, "posts": 1, "comments": 0, "traders": [],
    }


async def test_public_signal_requires_owner_and_revocation_does_not_resurrect(venue):
    v = venue
    plan_id, signal, name = await publish(v)
    viewer = await user(v.client)
    me = (await read(v))["me"]

    async def listing():
        response = await v.client.get(BASE + "/traders?days=30", headers=viewer)
        return next(row for row in response.json()["items"] if row["id"] == signal)

    assert (await listing())["social_author"] is None
    await start(v)
    assert (await listing())["social_author"] is None
    await write(v, text="others", consent=True, publication_id=signal, auth=viewer, status=409)
    await write(v, text="private", consent=True, publication_id=plan_id.replace("-", ""), status=409)
    item = await start(v, publication_id=signal)
    trader = await listing()
    assert trader["social_author"] == me and trader["alias"] == name and trader["performance"] is None
    assert "quantity" not in trader["params"] and plan_id not in json.dumps(trader)
    assert (await read(v, auth=viewer, author=me))["items"][0]["trader"] == trader
    assert (await read(v, "/profile/" + me, auth=viewer))["traders"] == [trader]
    await write(v, f"/posts/{item}/save", auth=viewer, saved=True)
    thread = f"/posts/{item}/comments"
    comment = (await write(v, thread, text="Nice!", auth=viewer, consent=True))["id"]
    assert len((await read(v, thread))["items"]) == 1

    path = "/strategies/" + plan_id
    await command(v, path + "/unpublish")
    assert not (await read(v, auth=viewer, view="saved"))["items"]
    assert not (await read(v, "/profile/" + me, auth=viewer))["traders"]
    await read(v, thread, auth=viewer, status=404)
    await write(v, thread, auth=viewer, text="Another", consent=True, status=404)
    await write(v, f"/items/{comment}/report", reason="Spam", status=404)
    new = await command(v, path + "/publish", alias=name, share_performance=True)
    signal = new["execution"]["publication_id"]
    assert (await listing())["social_author"] is None
    assert len((await read(v, auth=viewer, author=me))["items"]) == 1
    fresh = await start(v, publication_id=signal)
    assert (await listing())["performance"] == {"fills": 0, "exits": 0, "wins": 0, "realized_pct": None}
    await write(v, f"/items/{fresh}/withdraw")
    assert (await listing())["social_author"] is None
    # A community withdrawal changes no running strategy or subscription.
    assert (await wallet(v))["copies"][0]["publication_id"] == signal


async def test_comments_bookmarks_and_owner_withdrawal(venue):
    v = venue
    other = await user(v.client)
    ident = await start(v)
    thread = f"/posts/{ident}/comments"
    save = f"/posts/{ident}/save"
    await write(v, thread, text="reply", auth=other, status=400)
    comment = (await write(v, thread, text="reply", consent=True, auth=other))["id"]
    reply, = (await read(v, thread))["items"]
    assert not reply["mine"] and reply["text"] == "reply"
    assert (await read(v, "/profile/" + reply["author"]))["comments"] == 1
    await write(v, f"/posts/{comment}/comments", consent=True, text="no nesting", status=404)
    await write(v, f"/posts/{comment}/save", saved=True, status=404)
    await write(v, f"/items/{comment}/withdraw", status=404)
    await write(v, f"/items/{ident}/withdraw", auth=other, status=404)
    await asyncio.gather(*(write(v, save, saved=True, auth=other) for _ in range(2)))
    post, = (await read(v, auth=other, view="saved"))["items"]
    assert post["saved"] and post["comments"] == 1
    assert not (await read(v, view="saved"))["items"]
    await write(v, save, saved=False, auth=other)
    assert not (await read(v, view="saved", auth=other))["items"]
    await write(v, save, saved=True, auth=other)
    await write(v, f"/items/{comment}/withdraw", auth=other)
    assert not (await read(v, thread))["items"]
    assert not (await read(v, view="mine"))["items"][0]["comments"]
    await write(v, f"/items/{ident}/withdraw")
    assert not (await read(v, auth=other, view="saved"))["items"]
    await read(v, thread, status=404)
    await write(v, save, saved=True, auth=other, status=404)


async def test_report_queue_resolution_audit_and_races(venue):
    v = venue
    other, witness = await user(v.client), await user(v.client)
    admin = await operator(v)
    ident = await start(v)
    first = f"/items/{ident}/report"
    await write(v, first, reason="Self-report", status=400)
    flag = await write(v, first, reason="Unclear", auth=other)
    await write(v, first, reason="Duplicate", auth=other, status=409)
    await read(v, "/reports", status=403)
    queue = (await read(v, "/reports", auth=admin))["items"]
    assert queue[0]["id"] == flag["id"] and queue[0]["kind"] == "post" and queue[0]["reason"] == "Unclear"
    action = f"/reports/{flag['id']}/resolve"
    params = dict(reason="Looks fine", action="dismiss", password=PASSWORD)
    await write(v, action, status=403, **params)
    await write(v, action, auth=admin, status=403, **(params | {"password": "incorrect"}))
    await write(v, action, auth=admin, **params)
    await write(v, action, auth=admin, status=409, **params)
    assert (await read(v, view="mine"))["items"][0]["id"] == ident

    thread = f"/posts/{ident}/comments"
    comment = (await write(v, thread, auth=other, text="flag this", consent=True))["id"]
    a, b = await asyncio.gather(*(write(v, f"/items/{comment}/report", reason="Off topic", auth=x)
                                  for x in (v.auth, witness)))
    reply, = (await read(v, thread))["items"]
    assert reply["reported"] and not (await read(v, thread, auth=other))["items"][0]["reported"]
    decision = dict(action="hide", reason="Off topic", password=PASSWORD, request_id=str(uuid4()))
    action = f"/reports/{a['id']}/resolve"
    x, y = await asyncio.gather(*(write(v, action, auth=admin, **decision) for _ in range(2)))
    assert x["replayed"] != y["replayed"]
    assert not (await read(v, thread))["items"]
    closed = (await read(v, "/reports", auth=admin, view="closed"))["items"]
    assert {r["id"] for r in closed if r["status"] == "hidden" and r["item_id"] == comment} == {a["id"], b["id"]}
    assert next(r for r in closed if r["id"] == flag["id"])["status"] == "dismissed"
    audit = await v.client.get(BASE + "/admin/audit", headers=admin)
    rows = [r for r in audit.json()["items"] if r["target"] == f"social/{comment}/report/{a['id']}"]
    assert len(rows) == 1 and rows[0]["action"] == "social_hide" and PASSWORD not in str(rows)


async def test_disabled_profile_and_old_discussions_stay_private_after_reactivation(venue):
    v = venue
    admin = await operator(v)
    owner = (await wallet(v))["user"]
    alias = (await read(v))["me"]
    ident = await start(v)
    other = await user(v.client)
    await write(v, f"/posts/{ident}/comments", auth=other, text="hello", consent=True)
    for state in ("disable", "enable"):
        data = dict(request_id=str(uuid4()), action=state, reason="Review", password=PASSWORD)
        response = await v.client.post(BASE + "/admin/users/" + owner["id"], json=data, headers=admin)
        assert response.status_code == 200, response.text
        await read(v, "/profile/" + alias, auth=other, status=404)
        await read(v, f"/posts/{ident}/comments", auth=other, status=404)
        assert not (await read(v, author=alias, auth=other))["items"]
    assert not (await read(v, auth=await login(v, owner["email"]), view="mine"))["items"]


async def test_simultaneous_first_read_post_and_competing_moderators(venue):
    v = venue
    first, ident = await asyncio.gather(read(v), start(v))
    author = first["me"]
    assert (await read(v, view="mine"))["items"][0]["author"] == author
    viewer = await user(v.client)
    await write(v, f"/posts/{ident}/save", saved=True, auth=viewer)
    thread = f"/posts/{ident}/comments"
    await write(v, thread, text="Feedback", consent=True, auth=viewer)
    flag = await write(v, f"/items/{ident}/report", auth=viewer, reason="Duplicate post")
    a, b = await operator(v), await operator(v)

    async def decide(auth):
        return await v.client.post(ROOT + f"/reports/{flag['id']}/resolve", headers=auth, json={
            "request_id": str(uuid4()), "password": PASSWORD, "action": "hide", "reason": "Confirmed duplicate",
        })

    results = await asyncio.gather(decide(a), decide(b))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert next(r for r in results if r.status_code == 409).json()["error"]["code"] == "report_closed"
    assert not (await read(v, view="saved", auth=viewer))["items"]
    await read(v, thread, auth=viewer, status=404)
    await read(v, "/profile/" + author, auth=viewer, status=404)
    await write(v, thread, text="Too late", consent=True, auth=viewer, status=404)


async def test_keyset_pagination_and_throttle_are_independent_of_trading(venue):
    v = venue
    ident = await start(v)
    owner = (await read(v, view="mine"))["items"][0]["author"]
    async with v.app.state.db.session_factory.begin() as db:
        uid = (await db.get(Item, ident)).user_id
        for i in range(26):
            db.add(Item(user_id=uid, text=f"practice {i}", created_at=1))
    first = await read(v, author=owner)
    assert len(first["items"]) == 20 and first["before"] == first["items"][-1]["id"]
    await start(v)
    second = await read(v, author=owner, before=first["before"])
    assert len(second["items"]) == 7 and second["before"] is None and second["items"][-1]["id"] == ident
    assert not ({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]})
    async with v.app.state.db.session_factory() as db:
        assert not await db.scalar(select(func.count()).select_from(Bookmark).where(Bookmark.user_id == uid))
    for _ in range(15):
        v.app.state.social_limiter.allow(uid)
    await write(v, text="slow down", consent=True, status=429)
    assert v.app.state.exchange_limiter.allow(uid)
