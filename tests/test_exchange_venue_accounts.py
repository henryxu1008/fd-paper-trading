"""No venue network calls. Exercise real snapshot and event persistence with disposable Postgres."""

import json
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import access, venue_accounts as service
from fd_paper_trading.paper_exchange.venue_client import VenueClient, VenueError
from test_paper_exchange import venue, wallet


@pytest.fixture
def configure(monkeypatch, tmp_path):
    path = tmp_path / "dummy-accounts.json"
    monkeypatch.setenv("FD_VENUE_ACCOUNTS_FILE", str(path))

    def save(*rows):
        path.write_text(json.dumps(rows), encoding="utf-8")
        path.chmod(0o600)

    for prefix in ("READER", "OTHER", "WRITER"):
        for suffix in ("KEY", "SECRET", "PASSPHRASE"):
            name = f"FD_FIXTURE_{prefix}_{suffix}"
            monkeypatch.setenv(name, f"dummy-{name}")
    return save


def entry(owner, **changes):
    return dict(id="test", venue="okx", owner=str(owner), uid="123456789", read_env="FD_FIXTURE_READER") | changes


def balance(asset, total, price):
    return dict(asset=asset, total=total, free=total, locked="0", price=price)


def event(kind, **changes):
    return dict(id="473", symbol="BTCUSDT", product="swap", kind=kind, side="BUY", quantity="1", price="60000",
                status="filled", fee="-0.01", fee_asset="USDT", at=1790000000) | changes


def snapshot(**changes):
    return dict(
        complete=True,
        balances=[balance("BTC", "0.1", "60000"), balance("USDT", "50", "1"), balance("OTHER", "1", None)],
        positions=[dict(symbol="BTCUSDT", side="LONG", quantity="1", mark_price="61000", leverage="2",
                        notional="610", margin_mode="isolated", liquidation_price="31000", margin_ratio="1.5")],
        instruments=[dict(symbol="BTCUSDT", product="swap", tick="0.1", step="1", minimum="1", contract_size="0.01",
                          leverage="2", margin_mode="isolated", mark_price="61000", position_mode="net")],
        events=[event("order", status="open"), event("fill"), event("liquidation", status="settled"),
                event("funding", quantity=None, price=None, status="settled", side=None, fee="0.4")],
    ) | changes


@pytest.fixture
def remote(monkeypatch):
    identity, read = AsyncMock(return_value="123456789"), AsyncMock(return_value=snapshot())
    monkeypatch.setattr(VenueClient, "identity", identity)
    monkeypatch.setattr(VenueClient, "read", read)
    return identity, read


def test_operator_config_omits_secrets_and_defaults_to_read_only(configure, monkeypatch):
    uid = uuid4()
    row = entry(uid)
    configure(row)
    assert not service.accounts(uuid4())
    [account] = service.accounts(uid)
    assert not account.can_write and account.key_id() and not account.key_id(write=True)
    assert "dummy-" not in repr(account) and "123456789" not in repr(account)
    with pytest.raises(VenueError, match="configuration"):
        account.client(write=True)
    configure(row | dict(max_order="100", max_daily="500", write_env="FD_FIXTURE_WRITER"))
    [active] = service.accounts(uid)
    assert active.can_write and active.max_order == Decimal(100)
    assert active.key_id() != active.key_id(write=True)
    assert active.binding == account.binding
    monkeypatch.setenv("FD_SANDBOX_OKX_KEY", "dummy-FD_FIXTURE_WRITER_KEY")
    with pytest.raises(VenueError, match="configuration"):
        service.accounts(uid)
    monkeypatch.delenv("FD_SANDBOX_OKX_KEY")
    monkeypatch.delenv("FD_FIXTURE_WRITER_PASSPHRASE")
    assert not service.accounts(uid)[0].can_write
    monkeypatch.delenv("FD_VENUE_ACCOUNTS_FILE")
    assert service.accounts(uid) == []


def test_conflicting_aliases_or_credentials_and_unknown_fields_fail_closed(configure, monkeypatch):
    uid = uuid4()
    row = entry(uid)
    other = entry(uid, uid="2222", read_env="FD_FIXTURE_OTHER", id="other")
    for rows in (
        (row, other | {"id": row["id"]}), (row, other | {"uid": row["uid"]}),
        (row, other | {"read_env": row["read_env"]}), (row | {"write_env": row["read_env"]},),
        (row | {"secret": "private-value"},), (row | {"max_order": "1e2"},),
        (row | {"allow_auto": "true"},), (row | {"max_leverage": 126},),
        (row | {"read_env": "FD_SANDBOX_BINANCE"},), (row | {"venue": "unsupported"},),
    ):
        configure(*rows)
        with pytest.raises(VenueError, match="configuration") as exc:
            service.accounts(uid)
        assert exc.value.__context__ is None
    configure(row, other)
    monkeypatch.setenv("FD_FIXTURE_OTHER_KEY", "dummy-FD_FIXTURE_READER_KEY")
    with pytest.raises(VenueError, match="configuration"):
        service.accounts(uid)


async def test_multiple_accounts_isolated_with_unpriced_assets_and_deduplicated_history(
    venue, configure, remote, monkeypatch,
):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid), entry(uid, venue="binance", read_env="FD_FIXTURE_OTHER", id="secondary"))
    first, second = service.accounts(uid)
    identity, read = remote
    other = snapshot(balances=[balance("USDT", "5", "1")], events=[], positions=[], instruments=[])
    # Same id for different event kinds and duplicate fills from overlapping pages.
    initial = snapshot()
    initial["events"].append(event("fill"))
    read.side_effect = [initial, other, snapshot()]
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, first)
        previous = await service.latest(db, first)
        assert previous["complete"] and previous["matched"]
        await service.sync(db, second)
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, first)
        assert read.await_args.args == (previous["synced_at"] - 60,)
        assert all(args.kwargs == {"write": False} for args in identity.await_args_list)
        data = await service.overview(db, uid)
        assert Decimal(data["total_usdt"]) == 6055
        okx, binance = data["accounts"]
        assert okx["unpriced"] == ["OTHER"] and Decimal(okx["total_usdt"]) == 6050
        assert len(okx["events"]) == 4 and not binance["events"]
        assert {e["kind"] for e in okx["events"]} == {"order", "fill", "funding", "liquidation"}
        assert okx["positions"][0]["liquidation_price"] == "31000"
        assert okx["instruments"][0]["contract_size"] == "0.01"
        for value in ("dummy-", first.uid, first.key_id(), first.binding):
            assert value not in str(data)
        assert not (await service.overview(db, uuid4()))["accounts"]
        monkeypatch.delenv("FD_FIXTURE_READER_KEY")
        updated = await service.overview(db, uid)
        assert not updated["accounts"][0]["matched"] and updated["accounts"][1]["matched"]
        # A local alias reassigned to a different external UID cannot inherit its data.
        configure(entry(uid, uid="111"))
        assert (await service.overview(db, uid))["accounts"][0]["balances"] == []


async def test_uid_errors_partial_results_and_outages_preserve_cursor_and_block_trading(
    venue, configure, remote, monkeypatch,
):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid))
    [account] = service.accounts(uid)
    identity, read = remote
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, account)
        previous = await service.latest(db, account)
        identity.return_value = "1234"
        with pytest.raises(VenueError, match="conflict"):
            await service.sync(db, account)
        read.assert_awaited_once_with(0, history_symbols=())
        assert not (await service.latest(db, account))["matched"]
        identity.return_value = account.uid
        monkeypatch.setattr(access, "now", lambda: previous["synced_at"] + 600)
        read.side_effect = [RuntimeError("sensitive-value"), snapshot(complete=False), snapshot()]
        with pytest.raises(VenueError, match="unavailable") as exc:
            await service.sync(db, account)
        assert exc.value.__context__ is None
        failed = await service.latest(db, account)
        assert failed["balances"] == previous["balances"] and not failed["complete"]
        assert "sensitive-value" not in str(failed)
        await service.sync(db, account)
        assert not (await service.latest(db, account))["matched"]
        await service.sync(db, account)
        assert read.await_args.args == (previous["synced_at"] - 60,)
        assert (await service.latest(db, account))["matched"]


async def test_repeated_balance_needs_receipt_and_conflicting_fills_are_not_overwritten(venue, configure, remote):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid))
    [account] = service.accounts(uid)
    _, read = remote
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, account)
        update = snapshot(events=[event("order", at=1790000001)])
        update["balances"][0].update(total="0.2", free="0.1", locked="0.1")
        read.return_value = update
        await service.sync(db, account)
        changed = await service.latest(db, account)
        assert "BTC +0.1" in changed["changes"] and not changed["matched"]
        await service.sync(db, account)
        assert "ledger_difference" in (await service.latest(db, account))["changes"]
        update["movements"] = [dict(id="1", kind="transfer", at=changed["synced_at"], asset="BTC", amount="0.1")]
        await service.sync(db, account)
        assert (await service.latest(db, account))["matched"]
        read.return_value = update | {"events": [event("fill", fee="-9000")]}
        await service.sync(db, account)
        [disputed] = (await service.overview(db, uid))["accounts"]
        assert not disputed["matched"] and "event_conflict" in disputed["changes"]
        by_kind = {e["kind"]: e for e in disputed["events"]}
        assert by_kind["order"]["status"] == "filled" and by_kind["fill"]["fee"] == "-0.01"
        assert len((await db.scalars(select(service.VenueEvent).where(service.VenueEvent.user_id == uid))).all()) == 4


@pytest.mark.parametrize("provider", ["binance", "okx"])
async def test_disappeared_order_requires_a_matching_terminal_observation(venue, configure, remote, provider):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid, venue=provider))
    [account] = service.accounts(uid)
    _, read = remote
    resting = event("order", product="spot", status="partial")
    read.side_effect = [
        snapshot(events=[resting]), snapshot(events=[]), snapshot(events=[]),
        snapshot(events=[{**resting, "status": "canceled", "at": resting["at"] + 1}]),
    ]
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, account)
        before = await service.latest(db, account)
        assert before["matched"]
        for _ in range(2):
            await service.sync(db, account)
            [row] = (await service.overview(db, uid))["accounts"]
            assert not row["complete"] and not row["matched"]
            assert row["events"][0]["status"] == "unknown"
        await service.sync(db, account)
        assert read.await_args.args == (before["synced_at"] - 60,)
        [row] = (await service.overview(db, uid))["accounts"]
        assert row["complete"] and row["matched"] and row["events"][0]["status"] == "canceled"


async def test_sync_commits_lease_before_io_and_rejects_key_rotation_in_flight(venue, configure, remote, monkeypatch):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid))
    [account] = service.accounts(uid)
    _, read = remote
    sessions = venue.app.state.db.session_factory

    async def observe(since, *, history_symbols):
        assert since == 0 and not history_symbols
        async with sessions() as other:
            current = await service.latest(other, account)
            assert current["changes"] == ["syncing"] and not current["matched"]
            with pytest.raises(VenueError, match="busy"):
                await service.sync(other, account)
        monkeypatch.setenv("FD_FIXTURE_READER_SECRET", "dummy-rotated")
        return snapshot()

    async with sessions() as db:
        read.side_effect = observe
        with pytest.raises(VenueError, match="configuration"):
            await service.sync(db, account)
        read.assert_awaited_once()
        [row] = (await service.overview(db, uid))["accounts"]
        assert row["synced_at"] is None and not row["balances"] and not row["events"]


async def test_rejects_malformed_or_duplicate_balances_instead_of_double_counting(venue, configure, remote):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid))
    [account] = service.accounts(uid)
    _, read = remote
    valid = balance("USDT", "9", "1")
    async with venue.app.state.db.session_factory() as db:
        for invalid in ([valid, valid], [valid | {"total": "NaN"}], [valid | {"raw": "sensitive"}]):
            read.return_value = snapshot(balances=invalid)
            with pytest.raises(VenueError):
                await service.sync(db, account)
            summary = await service.overview(db, uid)
            assert summary["total_usdt"] == "0" and "sensitive" not in str(summary)
        read.return_value = snapshot(balances=[valid | {"locked": "1"}])
        await service.sync(db, account)
        saved = await service.latest(db, account)
        assert not saved["matched"] and "balance_mismatch" in saved["changes"]


async def test_catch_up_advances_only_confirmed_history_and_uses_cash_for_position_accounts(
    venue, configure, remote, monkeypatch,
):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid))
    [account] = service.accounts(uid)
    _, read = remote
    async with venue.app.state.db.session_factory() as db:
        start = access.now()
        monkeypatch.setattr(access, "now", lambda: start)
        read.return_value = snapshot(balances=[balance("USDT", "12", "1") | {"cash": "10"}])
        await service.sync(db, account)
        through = start + 7 * 86400
        monkeypatch.setattr(access, "now", lambda: through + 1200)
        read.return_value = snapshot(balances=[balance("USDT", "15", "1") | {"cash": "10"}],
                                     complete=False, history_through=through)
        await service.sync(db, account)
        assert read.await_args.args == (start - 60,)
        assert not (await service.latest(db, account))["matched"]
        read.return_value = snapshot(balances=[balance("USDT", "14", "1") | {"cash": "10"}])
        await service.sync(db, account)
        assert read.await_args.args == (through - 60,)
        [summary] = (await service.overview(db, uid))["accounts"]
        assert summary["matched"] and summary["total_usdt"] == "14"


@pytest.mark.parametrize("status", ["open", "canceled"])
async def test_legacy_import_can_gain_native_terms_once_but_never_change_oco_group(venue, configure, remote, status):
    uid = UUID((await wallet(venue))["user"]["id"])
    configure(entry(uid, venue="binance"))
    [account] = service.accounts(uid)
    _, read = remote
    legacy = event("order", product="spot", status=status, filled="0", fee=None, fee_asset=None, at=access.now())
    read.return_value = snapshot(events=[legacy], positions=[], instruments=[])
    async with venue.app.state.db.session_factory() as db:
        await service.sync(db, account)
        native = legacy | dict(native_type="STOP_LOSS_LIMIT", trigger="61000.0", list_id="72")
        read.return_value["events"] = [native]
        await service.sync(db, account)
        assert (await service.latest(db, account))["matched"]
        key = uid, account.binding, "order:spot:BTCUSDT:473"
        stored = await db.get(service.VenueEvent, key)
        assert stored.data["list_id"] == "72"
        read.return_value["events"] = [native | dict(trigger="61000.00")]
        await service.sync(db, account)
        assert (await service.latest(db, account))["matched"]
        for bad in (legacy, native | dict(list_id="73"), native | dict(trigger="62000")):
            read.return_value["events"] = [bad]
            await service.sync(db, account)
            assert "event_conflict" in (await service.latest(db, account))["changes"]
            await db.refresh(stored)
            assert (stored.data["list_id"], stored.data["trigger"]) == ("72", "61000.0")
