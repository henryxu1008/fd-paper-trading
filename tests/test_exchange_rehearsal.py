"""OKX Demo acceptance with disposable PostgreSQL and the real SDK stopped before the socket."""
import asyncio
import json
import time
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.paper_exchange import access, connections, demo_probe, demo_rehearsal, venue_control
from fd_paper_trading.paper_exchange.demo_records import PROOF_LIFETIME, latest
from fd_paper_trading.paper_exchange.sandbox import Sandbox, SandboxError
from test_exchange_connections import VERIFY, call, configure, intent
from test_exchange_developer import api, auth, payload
from test_exchange_sandbox import wire
from test_exchange_security import api_token
from test_paper_exchange import user, venue, wallet

ROOT = "/okx/rehearsals"
START = {**VERIFY, "confirmation": "OKX DEMO"}
SPEC = dict(instId="BTC-USDT", instType="SPOT", baseCcy="BTC", quoteCcy="USDT",
            tickSz="0.1", lotSz="0.00000001", minSz="0.00002", state="live")
PERM = dict(perm="read_only,trade", acctLv="1", enableSpotBorrow=False, autoLoan=False, uid="fake-remote-uid")
FUNDS = dict(details=[dict(ccy="USDT", availBal="9876543.123")])


def market():
    ts = str(int(time.time() * 1000))
    return [{"ts": ts}, SPEC, dict(instId="BTC-USDT", instType="SPOT", ts=ts, bidPx="50000", askPx="50000.1")]


def ok(*rows):
    return [dict(code="0", data=[row]) for row in rows]


@pytest.fixture
async def desk(venue, monkeypatch, wire):
    v = venue
    for key in ("KEY", "SECRET", "OWNER", "ENABLED", "PASSPHRASE"):
        monkeypatch.delenv("FD_SANDBOX_OKX_" + key, raising=False)
    v.calls, v.replies = wire
    v.uid = UUID((await call(v))["owner_id"])
    v.account = SimpleNamespace(owner=v.uid, venue="okx", site="global")
    v.initial = await wallet(v)
    v.state = v.app.state
    v.cid = uuid4()
    monkeypatch.setattr(connections, "uuid4", lambda: v.cid)
    monkeypatch.setattr(type(v.state.exchange_runtime), "leader", property(lambda _: True))
    v.ack = dict(ordId="507", clOrdId=v.cid.hex, sCode="0")
    return v


async def checked(v, monkeypatch):
    configure(monkeypatch, str(v.uid), "OKX")
    v.replies.extend(ok(*market(), PERM, FUNDS))
    review = await call(v, ROOT + "/preview", {})
    assert review["stage"] == "ready", review
    assert 0 < Decimal(review["market"]["value"]) <= 10
    assert not any(value in json.dumps(review) for value in ("9876543", "fake-remote-uid"))
    v.run_id = review["review_id"]
    v.path = ROOT + "/" + v.run_id
    v.live = dict(v.ack, cTime=str(int(time.time() * 1000)), instId="BTC-USDT", instType="SPOT",
                  tdMode="cash", ordType="post_only", side="buy", px=review["market"]["price"],
                  sz=review["market"]["quantity"], state="live", accFillSz="0")
    v.final = dict(v.live, state="canceled")
    return review


async def proven(v):
    async with v.state.db.session_factory() as db:
        return await venue_control.rehearsed(db, v.account)


async def test_public_preview_requires_owner_and_never_signs_or_creates_an_order(desk, monkeypatch):
    v = desk
    developer = auth(await api(v, v.auth, "/keys", payload("trade")))
    token = await api_token(v, v.auth)
    for headers, status in (({}, 401), (developer, 401), (token, 403)):
        for endpoint, body in (("/preview", {}), (f"/{uuid4()}/run", START), (f"/{uuid4()}/resume", VERIFY)):
            await call(v, ROOT + endpoint, body, headers=headers, status=status)
    await call(v, ROOT + "/preview", {"host": "example.invalid"}, status=422)
    assert not v.calls
    v.replies.extend(ok(*market()))
    data = await call(v, ROOT + "/preview", {})
    assert data["stage"] == "missing" and not data["review_id"]
    assert data["market"]["price"] == "49000"
    assert len(v.calls) == 3 and all(c.method == "GET" and c.headers["x-simulated-trading"] == "1"
                                     and "OK-ACCESS-KEY" not in c.headers for c in v.calls)
    assert not (await call(v))["orders"] and not await proven(v)
    configure(monkeypatch, str(v.uid), "OKX")
    monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    v.replies.extend(ok(*market(), PERM, FUNDS))
    result = await call(v, ROOT + "/preview", {})
    assert not result["review_id"] and result["stage"] == "disabled"
    assert not any(c.method != "GET" for c in v.calls)


@pytest.mark.parametrize(("bad", "reason"), [
    (dict(perm="read_only,trade,withdraw"), "permissions"),
    (dict(perm="read_only"), "permissions"),
    (dict(enableSpotBorrow=True), "mode"),
    (dict(autoLoan=True), "mode"),
    (dict(autoLoan=None), "mode"),
    (dict(acctLv="4"), "mode"),
    (dict(details=[dict(ccy="BTC", availBal="10000")]), "funds"),
])
async def test_unsafe_demo_account_never_gets_review_id(desk, monkeypatch, bad, reason):
    v = desk
    configure(monkeypatch, str(v.uid), "OKX")
    v.replies.extend(ok(*market(), PERM | bad, FUNDS | bad))
    result = await call(v, ROOT + "/preview", {})
    assert result["stage"] == reason and not result["review_id"]
    assert not await proven(v)


async def test_slow_success_cannot_replace_a_newer_failed_preflight(desk, monkeypatch):
    v = desk
    configure(monkeypatch, str(v.uid), "OKX")
    started, release = asyncio.Event(), asyncio.Event()
    proposal = demo_probe._proposal(*market(), int(time.time() * 1000), int(time.time() * 1000))

    async def delayed(adapter, symbol):
        if started.is_set():
            raise SandboxError("stale")
        started.set()
        await asyncio.wait_for(release.wait(), 10)
        return proposal

    monkeypatch.setattr(demo_probe, "probe", delayed)
    v.replies.extend(ok(PERM, FUNDS))
    first = asyncio.create_task(call(v, ROOT + "/preview", {}, status=409))
    await asyncio.wait_for(started.wait(), 10)
    newer = await call(v, ROOT + "/preview", {})
    release.set()
    await first
    assert newer["stage"] == "stale" and not newer["review_id"]
    assert all(c.method == "GET" for c in v.calls) and not (await call(v))["orders"]


async def test_signed_rehearsal_persists_each_receipt_and_scopes_proof(desk, monkeypatch):
    v = desk
    review = await checked(v, monkeypatch)
    await call(v, "/okx/orders", intent(request_id=v.run_id), status=409)
    await call(v, v.path + "/resume", VERIFY, status=409)
    await call(v, v.path + "/run", dict(START, side="SELL"), status=422)
    await call(v, v.path + "/run", dict(START, confirmation="LIVE"), status=422)
    await call(v, v.path + "/run", dict(START, current_password="bad"), status=403)
    other = await user(v.client)
    await call(v, v.path + "/run", START, status=409, headers=other)
    assert not await proven(v)
    v.replies.extend(ok(v.ack, v.live, v.ack, v.final))
    result = await call(v, v.path + "/run", START)
    assert result["result"] == "passed" and result["status"] == "canceled"
    assert result["observed_at"] <= result["cancel_at"] <= result["finished_at"]
    assert (await call(v))["okx_rehearsal"] == result
    assert not (await call(v, headers=other))["okx_rehearsal"]
    assert await proven(v)
    assert await call(v, v.path + "/run", START) == result
    assert await call(v, v.path + "/resume", VERIFY) == result
    assert await wallet(v) == v.initial
    assert not v.replies and len(v.calls) == 9
    for i, req in enumerate(v.calls):
        assert req.url.host == "openapi.okx.com" and req.headers["x-simulated-trading"] == "1"
        assert bool(req.headers.get("OK-ACCESS-SIGN")) == (i >= 3)
    assert [r.method for r in v.calls[-4:]] == ["POST", "GET", "POST", "GET"]
    assert json.loads(v.calls[-4].body.decode()) == dict(
        instId="BTC-USDT", clOrdId=v.cid.hex, tdMode="cash", side="buy", ordType="post_only",
        sz=review["market"]["quantity"], px=review["market"]["price"],
    )
    assert dict(v.calls[-3].url.query) == json.loads(v.calls[-2].body.decode()) == dict(instId="BTC-USDT", ordId="507")
    monkeypatch.setattr(access, "now", lambda: result["finished_at"] + PROOF_LIFETIME)
    assert not await proven(v)
    async with v.state.db.session_factory() as db:
        assert (await latest(db, v.uid))["result"] == "expired"
    await call(v, status=401)


@pytest.mark.parametrize("mode", ["expired", "rotated", "disabled", "replaced", "failed_refresh", "site"])
async def test_changed_preview_rejected_before_submission(desk, monkeypatch, mode):
    v = desk
    review = await checked(v, monkeypatch)
    if mode == "expired":
        monkeypatch.setattr(access, "now", lambda: review["market"]["expires_at"])
    elif mode == "rotated":
        monkeypatch.setenv("FD_SANDBOX_OKX_KEY", "fixture-rotated")
    elif mode == "site":
        monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "us")
    elif mode == "disabled":
        monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    elif mode == "failed_refresh":
        v.replies.extend(ok(*market(), PERM | {"perm": "read_only"}))
        failed = await call(v, ROOT + "/preview", {})
        assert failed["stage"] == "permissions" and not failed["review_id"]
    else:
        v.replies.extend(ok(*market(), PERM, FUNDS))
        second = await call(v, ROOT + "/preview", {})
        assert second["review_id"] != v.run_id
    await call(v, v.path + "/run", START, status=403 if mode == "disabled" else 409)
    assert all(c.method == "GET" for c in v.calls) and not (await call(v))["orders"]


@pytest.mark.parametrize("site", ["us", "eea"])
async def test_regional_proof_is_site_scoped_and_cannot_unlock_global_production(desk, monkeypatch, site):
    v = desk
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", site)
    assert (await call(v))["okx_site"] == site
    await call(v, ROOT + "/preview", {"site": "global"}, status=422)
    assert not v.calls
    review = await checked(v, monkeypatch)
    assert review["market"]["site"] == site
    v.replies.extend([*ok(v.ack), TimeoutError()])
    first = await call(v, v.path + "/run", START)
    assert first["result"] == "pending" and first["site"] == site
    # Same key text on a different site must not authorize a lookup or cancellation.
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "global")
    await call(v, v.path + "/resume", VERIFY, status=409)
    monkeypatch.setattr(access, "now", lambda: first["started_at"] + 60)
    assert await demo_rehearsal.recover(v.state) == (1, 1)
    assert len(v.calls) == 7
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", site)
    monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    v.replies.extend(ok(v.live, v.ack, v.final))
    final = await call(v, v.path + "/resume", VERIFY)
    assert final["result"] == "passed" and final["site"] == site
    assert not await proven(v)
    assert len(v.calls) == 10 and all(r.url.host == f"{site}.okx.com" for r in v.calls)
    assert [r.method for r in v.calls[5:]] == ["POST", "GET", "GET", "POST", "GET"]
    for i, request in enumerate(v.calls):
        assert request.headers["x-simulated-trading"] == "1"
        assert bool(request.headers.get("OK-ACCESS-SIGN")) == (i >= 3)
    report = await v.client.get("/api/v1/exchange/venues/release-report", headers=v.auth)
    assert report.status_code == 200
    proof = report.json()["okx_demo"]
    assert proof["site"] == site and proof["result"] == "passed" and "request_id" not in proof


@pytest.mark.parametrize("mode", ["late_fill", "partial", "missing_ack", "never_open", "wrong_order", "bad_size"])
async def test_no_false_proof_on_ambiguous_or_filled_results(desk, monkeypatch, mode):
    v = desk
    await checked(v, monkeypatch)
    if mode in ("late_fill", "partial"):
        final = (dict(v.final, state="filled", accFillSz=v.live["sz"]) if mode == "late_fill"
                 else dict(v.final, accFillSz="0.00001"))
        v.replies.extend(ok(v.ack, v.live, v.ack, final))
    elif mode == "missing_ack":
        v.replies.extend([*ok(v.ack, v.live), TimeoutError(), *ok(v.final)])
    elif mode == "never_open":
        v.replies.extend(ok(v.ack, v.final))
    else:
        bad = dict(v.final, ordId="256") if mode == "wrong_order" else dict(v.final, sz="1")
        v.replies.extend(ok(v.ack, v.live, v.ack, bad))
    result = await call(v, v.path + "/run", START)
    assert result["result"] == ("pending" if mode in ("wrong_order", "bad_size") else "failed")
    assert not await proven(v)
    assert await wallet(v) == v.initial


async def test_lost_placement_and_cancel_confirmation_recover_by_original_id_only(desk, monkeypatch):
    v = desk
    await checked(v, monkeypatch)
    v.replies.extend([TimeoutError(), *ok(v.live, v.ack), TimeoutError()])
    first = await call(v, v.path + "/run", START)
    assert first["result"] == "pending" and first["status"] == "cancel_pending"
    assert dict(v.calls[6].url.query) == dict(instId="BTC-USDT", clOrdId=v.cid.hex)
    retry = await call(v, v.path + "/run", START)
    assert retry == first and len(v.calls) == 9
    monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    monkeypatch.setattr(access, "now", lambda: first["started_at"] + 60)
    v.replies.extend(ok(v.final))
    assert await demo_rehearsal.recover(v.state) == (1, 0)
    assert await demo_rehearsal.recover(v.state) == (0, 0)
    assert len(v.calls) == 10 and v.calls[-1].method == "GET"
    assert await proven(v)


async def test_parallel_replay_and_one_shot_recovery_cannot_place_again(desk, monkeypatch):
    v = desk
    await checked(v, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()
    original = Sandbox.place

    async def wait(self, *args, **kw):
        started.set()
        await asyncio.wait_for(release.wait(), 15)
        return await original(self, *args, **kw)

    monkeypatch.setattr(Sandbox, "place", wait)
    v.replies.extend([*ok(v.ack), TimeoutError()])
    pending = asyncio.create_task(call(v, v.path + "/run", START))
    await asyncio.wait_for(started.wait(), 10)
    assert (await call(v, v.path + "/run", START))["result"] == "pending"
    release.set()
    assert (await pending)["result"] == "pending"
    v.replies.extend(ok(v.live, v.ack, v.final))
    assert (await call(v, v.path + "/resume", VERIFY))["result"] == "passed"
    assert len([r for r in v.calls if r.method == "POST" and r.url.path.endswith("/order")]) == 1


@pytest.mark.parametrize("broken", ["clock", "stale", "crossed", "minimum", "state", "inst", "step", "type"])
def test_preflight_fails_closed_on_unsafe_observations(broken):
    clock, spec, ticker = market()
    now = int(clock["ts"])
    if broken == "clock":
        clock["ts"] = str(now - 30_000)
    elif broken == "stale":
        ticker["ts"] = str(now - 16_000)
    elif broken == "crossed":
        ticker["askPx"] = "49000"
    else:
        spec = spec | {"minimum": {"minSz": "1"}, "state": {"state": "suspend"},
                       "inst": {"instId": "ETH-USDT"}, "step": {"lotSz": "0"}, "type": {"minSz": True}}[broken]
    with pytest.raises(SandboxError):
        demo_probe._proposal(clock, spec, ticker, now, now)
