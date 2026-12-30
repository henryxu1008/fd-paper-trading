"""Consent, sequencing and cash proofs for the station's simulated fill channels."""
import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, update

from fd_paper_trading.paper_exchange import fill_channels, migrate, privacy_export
from fd_paper_trading.paper_exchange.models import CopyPlan
from fd_paper_trading.paper_exchange.sweeper import ExchangeSweeper
from test_exchange_accounting import read
from test_exchange_risk import Samples
from test_paper_exchange import BASE, command, manage, order, submit, user, venue, wallet

PATH = "/fill-channels"


async def share(v, product="spot", **fields):
    owner = (await wallet(v))["user"]["id"]
    return await command(v, PATH, owner=owner, consent=True, symbol="BTCUSDT", product=product, **fields)


async def subscribe(v, channel, follower, status=200, **values):
    fields = dict(quoted_at=v.clock.now, budget="400", stop_pct="20", fixed="80", slippage_pct="1",
                  leverage=3 if channel["product"] == "futures" else 1)
    return await command(v, PATH + "/" + channel["id"] + "/copy", status, follower, **(fields | values))


async def sweep(v):
    count, failed = await ExchangeSweeper(v.app).sweep()
    assert failed == 0
    return count


async def test_idle_fill_discovery_uses_committed_journal_and_detects_withdrawal(venue):
    v, follower = venue, await user(venue.client)
    grant = await share(v)
    await subscribe(v, grant, follower)
    engine = v.app.state.db.engine.sync_engine

    async def discover():
        calls = []

        def record(_conn, _cursor, sql, *args):
            calls.append(sql)

        event.listen(engine, "before_cursor_execute", record)
        try:
            followers = (await ExchangeSweeper(v.app)._pending())[3]
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(calls) == 3
        assert not any("exchange_wallets" in sql or "FOR UPDATE" in sql or "FOR SHARE" in sql for sql in calls)
        return followers

    assert not await discover()
    # An unrelated receipt advances the journal without opening a position.
    await submit(v, order(symbol="ETHUSDT"))
    assert len(await discover()) == 1
    assert await sweep(v) == 1
    assert not await discover()
    assert not (await wallet(v, follower))["copies"][0]["fills"]
    # No new receipt accompanies a withdrawal. A flat plan still needs a refund.
    assert (await v.client.delete(BASE + PATH + "/" + grant["id"], headers=v.auth)).status_code == 200
    assert len(await discover()) == 1
    assert await sweep(v) == 1
    state = await wallet(v, follower)
    assert not state["copies"] and Decimal(state["available"]) == 10000


async def test_opt_in_scope_revoke_replay_and_wallet_isolation(venue):
    v, follower = venue, await user(venue.client)
    owner = (await wallet(v))["user"]["id"]
    path = BASE + PATH
    assert (await v.client.get(path)).status_code == 401
    for values in (dict(consent=False, owner=owner), dict(consent=True, owner=str(uuid4()))):
        await command(v, PATH, 403, product="spot", symbol="BTCUSDT", **values)
    await submit(v, order())
    key = str(uuid4())
    published = await share(v, request_id=key)
    assert published["mine"] and published["active"]
    assert await share(v, request_id=key) == published
    await command(v, PATH, 409, owner=owner, consent=True, symbol="ETHUSDT", product="spot")
    feed = path + "/" + published["id"]
    listing = (await v.client.get(path, headers=follower)).json()
    assert listing["mine"] is None and len(listing["items"]) == 1
    assert not listing["items"][0]["mine"] and owner not in str(listing)
    await subscribe(v, published, v.auth, 409)
    await subscribe(v, published, follower, 400, leverage=5)
    await subscribe(v, published, follower, 400, slippage_pct="3.5")
    await subscribe(v, published, follower, 400, budget="12000")
    await submit(v, order())
    assert len((await v.client.get(feed, headers=follower)).json()["signals"]) == 1
    subkey = str(uuid4())
    a, b = await asyncio.gather(*(subscribe(v, published, follower, request_id=subkey) for _ in range(2)))
    assert a["id"] == b["id"] and a["replayed"] != b["replayed"]
    assert not (await ExchangeSweeper(v.app)._pending())[3]  # No idle follower transaction.
    await submit(v, order(symbol="ETHUSDT"))
    await submit(v, order(product="futures", leverage=3, side="LONG"))
    await sweep(v)
    assert not (await wallet(v, follower))["copies"][0]["fills"]
    await submit(v, order())
    await asyncio.gather(sweep(v), sweep(v))
    state = await wallet(v, follower)
    plan = state["copies"][0]
    assert not state["active"] and not state["holdings"] and Decimal(state["available"]) == 9600
    assert plan["fills"] == 1 and 0 < Decimal(plan["quantity"]) < Decimal("0.01")
    assert "cursor" not in str(plan) and "source_size" not in str(plan)
    public = (await v.client.get(feed, headers=follower)).json()["signals"]
    assert len(public) == 2 and all(set(r) == {"occurred_at", "price", "side", "kind"} for r in public)
    assert (await v.client.delete(feed, headers=follower)).status_code == 404
    assert (await v.client.get(feed, headers=follower)).status_code == 200
    await submit(v, order(side="SELL", quantity="0.005"))
    await sweep(v)
    reduced = (await wallet(v, follower))["copies"][0]
    assert reduced["fills"] == 2 and 0 < Decimal(reduced["quantity"]) < Decimal(plan["quantity"])
    await command(v, "/copies/" + plan["id"], auth=follower, operation="pause")
    assert (await v.client.delete(feed, headers=v.auth)).status_code == 200
    assert (await v.client.delete(feed, headers=v.auth)).status_code == 200  # Same-owner retry.
    assert (await v.client.get(feed, headers=follower)).status_code == 404
    assert not (await share(v, request_id=key))["active"]
    assert (await share(v))["id"] != published["id"]
    await sweep(v)
    result = await wallet(v, follower)
    assert not result["copies"] and result["history"]["entries"][0]["reason"] == "SOURCE_ENDED"
    await read(v, auth=follower, force=True)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
async def test_contract_copies_are_isolated_and_partial_closes_reconcile(venue, side):
    v, follower = venue, await user(venue.client)
    channel = await share(v, "futures")
    receipt = await subscribe(v, channel, follower)
    original = await submit(v, order(product="futures", side=side, leverage=10))
    second = await submit(v, order(product="futures", side=side, leverage=10))
    await asyncio.gather(sweep(v), sweep(v))
    state = await wallet(v, follower)
    plan = state["copies"][0]
    assert not state["active"] and Decimal(state["available"]) == 9600
    assert plan["fills"] == 2 and len(plan["channel"]["positions"]) == 2
    assert original["id"] not in str(state) and second["id"] not in str(state)
    for lot in plan["channel"]["positions"]:
        assert lot["side"] == side and lot["leverage"] == 3
        assert Decimal(lot["margin"]) + Decimal(lot["fee"]) <= 80
    await read(v, auth=follower, force=True)
    await submit(v, manage(quantity="0.004"), "/" + original["id"] + "/close")
    await sweep(v)
    reduced = (await wallet(v, follower))["copies"][0]
    assert reduced["fills"] == 3 and len(reduced["channel"]["positions"]) == 2
    assert Decimal(reduced["quantity"]) < Decimal(plan["quantity"])
    await submit(v, manage(), "/" + original["id"] + "/close")
    await sweep(v)
    assert len((await wallet(v, follower))["copies"][0]["channel"]["positions"]) == 1
    await command(v, "/copies/" + receipt["id"], auth=follower, operation="stop")
    state = await wallet(v, follower)
    assert not state["copies"] and not state["holdings"]
    history = state["history"]["entries"]
    assert history[0]["kind"] == "COPY_STOP" and history[1]["kind"] == "COPY_CLOSE"
    assert Decimal(history[0]["plan_pnl"]) == sum(Decimal(e["realized_pnl"]) for e in history if e["kind"] == "COPY_CLOSE")
    await read(v, auth=follower, force=True)
    assert len((await wallet(v))["active"]) == 1


async def test_reset_withdraws_grant_and_stale_request_cannot_restore_consent(venue):
    v, follower = venue, await user(venue.client)
    key = str(uuid4())
    channel = await share(v, request_id=key)
    await subscribe(v, channel, follower)
    seq = (await wallet(v))["sequence"]
    await command(v, "/assets", 409, operation="reset", expected_sequence=seq + 1, confirm="RESET")
    assert (await v.client.get(BASE + PATH + "/" + channel["id"], headers=follower)).status_code == 200
    await command(v, "/assets", operation="reset", expected_sequence=seq, confirm="RESET")
    assert not (await share(v, request_id=key))["active"]
    await submit(v, order())
    await sweep(v)
    assert not (await wallet(v, follower))["copies"]
    assert (await v.client.get(BASE + PATH + "/" + channel["id"], headers=follower)).status_code == 404
    assert (await share(v))["id"] != channel["id"]


async def test_recent_preview_has_a_bounded_scan_without_changing_follower_delivery(venue, monkeypatch):
    v, follower = venue, await user(venue.client)
    channel = await share(v)
    await subscribe(v, channel, follower)
    await submit(v, order())
    await submit(v, order(symbol="ETHUSDT"))
    monkeypatch.setattr(fill_channels, "RECENT_SCAN", 1)
    page = (await v.client.get(BASE + PATH + "/" + channel["id"], headers=follower)).json()
    assert page["signals"] == []
    await sweep(v)
    assert (await wallet(v, follower))["copies"][0]["fills"] == 1


@pytest.mark.parametrize("empty", [False, True])
async def test_late_signals_do_not_reopen_and_gap_requires_recovery(venue, empty):
    v, follower = venue, await user(venue.client)
    channel = await share(v)
    plan_id = (await subscribe(v, channel, follower))["id"]
    await submit(v, order())
    # A missing predecessor is not permission to advance to a later event.
    original = fill_channels.read_batch

    async def gap(*args):
        return [] if empty else (await original(*args))[1:]

    await submit(v, order())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fill_channels, "read_batch", gap)
        await sweep(v)
        p = (await wallet(v, follower))["copies"][0]
        assert p["fills"] == 0 and p["diagnostics"][0]["reason"] == "SEQUENCE_GAP"
    await sweep(v)
    assert (await wallet(v, follower))["copies"][0]["fills"] == 2
    await submit(v, order())
    v.clock.advance(36)
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["fills"] == 2 and p["reason"] == "SIGNAL_EXPIRED"
    await command(v, "/copies/" + plan_id, auth=follower, operation="pause")
    await submit(v, order(quoted_at=v.clock.now))
    await submit(v, order(side="SELL", quantity="0.04", quoted_at=v.clock.now))
    await command(v, "/copies/" + plan_id, auth=follower, operation="resume")
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["fills"] == 3 and not Decimal(p["quantity"])
    await read(v, auth=follower, force=True)


async def test_contract_funding_pause_thin_exit_stale_revoke_and_recovery(venue):
    v, follower = venue, await user(venue.client)
    tape = Samples(v)
    tape.publish(0, 1000)
    channel = await share(v, "futures")
    pid = (await subscribe(v, channel, follower))["id"]
    opened = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="1"))
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["fills"] == 1 and Decimal(p["quantity"]) > Decimal("0.2")
    await command(v, "/copies/" + pid, auth=follower, operation="pause")
    tape.publish(8 * 3600, 1000)
    await sweep(v)
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert Decimal(p["channel"]["positions"][0]["funding"]) < 0
    assert sum(e["kind"] == "COPY_FUNDING" for e in (await wallet(v, follower))["history"]["entries"]) == 1
    await read(v, auth=follower, force=True)
    await submit(v, manage(quoted_at=v.clock.now), "/" + opened["id"] + "/close")
    tape.publish(8 * 3600 + 1, 1000, depth=0.01)
    await sweep(v)
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["fills"] == 2 and p["channel"]["closing"]
    v.clock.advance(10)
    await v.client.delete(BASE + PATH + "/" + channel["id"], headers=v.auth)
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["status"] == "EXITING" and p["reason"] == "SOURCE_ENDED"
    tape.publish(8 * 3600 + 12, 1000)
    await sweep(v)
    assert not (await wallet(v, follower))["copies"]
    await read(v, auth=follower, force=True)


async def test_new_risk_capped_and_source_key_not_exported(venue):
    v, follower = venue, await user(venue.client)
    tape = Samples(v)
    tape.publish(0, 1000)
    channel = await share(v, "futures")
    await subscribe(v, channel, follower, stop_pct="1")
    await submit(v, order(product="futures", side="LONG", leverage=5, quantity="1"))
    tape.publish(1, 1020)
    await sweep(v)
    p = (await wallet(v, follower))["copies"][0]
    assert p["reason"] == "SLIPPAGE_LIMIT" and p["fills"] == 0
    second = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="1", quoted_at=v.clock.now))
    await sweep(v)
    state = await wallet(v, follower)
    uid = UUID(state["user"]["id"])
    async with v.app.state.db.session_factory() as db:
        statement = privacy_export.projections(uid)["plans"]
        projection = (await db.execute(statement)).mappings().one()
        assert second["id"] not in str(projection)
        assert not {"cursor", "links", "source_size", "skip_through"}.intersection(projection["spec"])
    # Reconciliation verifies individual lots, not just aggregate quantity.
    async with v.app.state.db.session_factory() as db:
        row = await db.scalar(select(CopyPlan).where(CopyPlan.user_id == uid))
        old = row.spec
        lot = old["contracts"]["1"]
        row.spec = dict(old, contracts={"1": dict(lot, side="SHORT")})
        await db.commit()
    await read(v, auth=follower, force=True, ok=False)
    async with v.app.state.db.session_factory() as db:
        await db.execute(update(CopyPlan).where(CopyPlan.user_id == uid).values(spec=old))
        await db.commit()
    tape.publish(2, 990)
    await sweep(v)
    state = await wallet(v, follower)
    assert not state["copies"] and state["history"]["entries"][0]["reason"] == "STOP_LOSS"
    await read(v, auth=follower, force=True)


async def test_channel_restore_refuses_incompatible_downgrade(venue):
    v = venue
    await share(v)
    database = v.app.state.db
    async with database.engine.begin() as conn:
        with pytest.raises(RuntimeError, match="compatible release"):
            await migrate.rollback(conn, database.exchange_source, "venue_94_quotes")
        assert await migrate.current(conn) == migrate.HEAD
