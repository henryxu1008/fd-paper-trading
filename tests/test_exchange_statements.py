"""Synthetic, isolated reconciliation proof. No user keys or exchange traffic."""
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from fd_paper_trading.paper_exchange import access, venue_accounts as service, venue_statement as statements
from fd_paper_trading.paper_exchange.venue_client import VenueError
from test_exchange_venue_accounts import balance, configure, entry, event
from test_exchange_venue_client import binance_read, client, ok, okx_read, wire
from test_exchange_venue_execution import PATH, account, armed, desk, post, ticket
from test_paper_exchange import BASE, user, venue, wallet


def change(id, amount, at, asset="USDT", **extra):
    return dict(id=str(id), kind="transfer", amount=amount, at=at, asset=asset) | extra


async def report(v, query="", auth=None, expected=200):
    response = await v.client.get(PATH + "/desk/statements" + query, headers=auth or v.auth)
    assert response.status_code == expected, response.text
    if response.is_success:
        assert "no-store" in response.headers["cache-control"]
    else:
        assert "statement" not in response.json()
    assert all(s not in response.text for s in ("dummy-", "123456789", "binding", "read_key"))
    return response.json()


def by_asset(statement):
    return {r["asset"]: r for r in statement["lines"]}


async def test_cash_reader_spot_wallet_only_and_no_raw_fields_or_mutating_calls(wire):
    calls, handlers = wire
    binance_read(handlers)
    at = int(time.time()) - 10
    row = dict(id="88", coin="USDT", walletType=0, status=1, amount="10", insertTime=at * 1000 + 401,
               address="forbidden", txId="forbidden")
    handlers["GET", "/sapi/v1/capital/deposit/hisrec"] = [row, row | {"id": "89", "walletType": 1}, row | {"id": "90", "status": 0}]
    handlers["GET", "/sapi/v1/capital/withdraw/history"] = [row | dict(
        status=6, completeTime=datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S"), transactionFee="0.5")]
    handlers["GET", "/sapi/v1/asset/transfer"] = lambda r: dict(total=1, rows=[dict(
        type=r.url.query["type"], status="CONFIRMED", amount="5", asset="BTC", timestamp=at * 1000 + 305,
        tranId=44 if r.url.query["type"] == "MAIN_FUNDING" else 45,
    )])
    api = client()
    await api.identity()
    raw = await api.read(at - 1)
    assert raw["movements"] == [
        change(88, "10", at, kind="deposit", fee="0", millisecond=401),
        change(88, "-10", at, kind="withdrawal", fee="-0.5"),
        change(44, "-5", at, "BTC", fee="0", millisecond=305),
        change(45, "5", at, "BTC", fee="0", millisecond=305),
    ]
    assert raw["complete"] and all(c.method == "GET" for c in calls)
    assert "forbidden" not in str(raw)
    handlers["GET", "/sapi/v1/capital/deposit/hisrec"] = [row, row | {"amount": "12"}]
    await api.identity()
    with pytest.raises(VenueError, match="conflict"):
        await api.read(at - 1)


async def test_okx_distinguishes_funding_pnl_from_cash_and_trading_account_transfers(wire):
    calls, handlers = wire
    okx_read(handlers)
    at = int(time.time()) - 4
    path = "GET", "/api/v5/account/bills-archive"
    original = handlers[path]
    bill = dict(type="1", subType="11", billId="123", ts=str(at * 1000 + 11), ccy="BTC", balChg="0.7")
    handlers[path] = lambda r: ok(bill) if r.url.query.get("type") == "1" else original(r)
    api = client("okx")
    await api.identity()
    raw = await api.read(0)
    assert raw["movements"] == [change(123, "0.7", at, "BTC", fee="0", millisecond=11)]
    assert all(0 <= e["millisecond"] < 1000 for e in raw["events"] if e["kind"] != "order")
    assert all(e["cash_change"] == "0" and e["fee"] == "-0.018" for e in raw["events"] if e["kind"] == "funding")
    assert all(c.method == "GET" for c in calls)
    bill["subType"] = "12"
    await api.identity()
    with pytest.raises(VenueError):
        await api.read(0)


async def test_exact_native_amounts_fees_duplicates_curve_and_ticket_access(armed):
    v = armed
    data = v.client_stub.read.return_value
    at = access.now()
    fill = event("fill", product="spot", quantity="0.01", price="100.123", quote="1.001", fee="-0.001",
                 fee_asset="BTC", order_id="12", at=at)
    data.update(events=[fill, fill], movements=[
        change(61, "0.01", at, "OTHER", kind="deposit"), change(62, "-3", at, fee="-0.01", kind="withdrawal"),
    ], balances=[balance("BTC", "0.009", "100.12"), balance("USDT", "995.989", "1"), balance("OTHER", "0.01", None)])
    for _ in range(2):
        await post(v, "sync")
    page = await report(v)
    item = page["statement"]
    assert item["count"] == 3 and len(item["entries"]) == 3 and not item["blocked"]
    assert item["points"][-1]["unpriced"] == ["OTHER"]
    assert Decimal(item["points"][-1]["usdt"]) == Decimal("996.89008")
    assert item["points"][-1]["usdt"] == (await desk(v))["total_usdt"]
    lines = by_asset(item)
    assert lines["USDT"] == dict(asset="USDT", opening="1000", trade="-1.001", fee="-0.01", external="-3",
                                 expected="995.989", closing="995.989", funding="0", pnl="0", difference="0")
    assert lines["BTC"]["fee"] == "-0.001" and lines["BTC"]["difference"] == "0"
    await post(v, f"statements/{item['reference']}/ticket", expected=409)
    # The ledger reconciles even without a quote. Portfolio admission must
    # still refuse to treat a nonzero unpriced holding as zero exposure.
    row = await desk(v)
    assert row["matched"] and not row["writable"]
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_not_awaited()
    data["balances"][2]["price"] = "2"
    await post(v, "sync")
    assert (await desk(v))["writable"] and await wallet(v) == v.initial
    data["balances"][1] = balance("USDT", "995.999", "1")
    await post(v, "sync")
    await post(v, "sync")
    page = await report(v)
    assert page["unresolved"]["day"] == item["day"]
    assert by_asset(page["statement"])["USDT"]["difference"] == "0.010"
    assert not (await desk(v))["writable"]
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_not_called()
    other = await user(v.client)
    await report(v, auth=other, expected=404)
    path = f"statements/{item['reference']}/ticket"
    await post(v, path, expected=404, auth=other)
    await post(v, f"statements/{uuid4()}/ticket", expected=404)
    case = await post(v, path)
    assert case == await post(v, path)
    info = await v.client.get(BASE + "/support/" + str(case["ticket_id"]), headers=v.auth)
    assert info.status_code == 200 and info.json()["category"] == "assets" and item["reference"] in info.text
    assert all(s not in info.text for s in ("BTC", "995.999", "desk", "dummy-"))
    assert not (await desk(v))["matched"]
    data["movements"].append(change(63, "0.010", page["statement"]["gaps"][0]["at"]))
    await post(v, "sync")
    assert (await desk(v))["writable"]
    assert case == await post(v, path)
    assert (await report(v))["statement"]["ticket_id"] == case["ticket_id"]


async def test_partial_history_and_gap_crossing_utc_midnight_require_correct_date_receipt(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    now = 1_800_000_000 // statements.DAY * statements.DAY - 600
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        opening = now
        now += 200
        first = now // statements.DAY
        data.update(balances=[balance("USDT", "1011", "1")])
        await service.sync(db, a)
        checkpoint = await db.get(service.VenueSnapshot, (v.uid, a.binding))
        assert checkpoint.cursor == opening
        now += 800
        await service.sync(db, a)
        page = await statements.report(db, a)
        assert page["unresolved"]["day"] == first
        assert by_asset(page["statement"])["USDT"]["opening"] == "1011"
        assert not (await service.latest(db, a))["matched"]
        data["movements"] = [change("late", "11", opening + 10)]
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        page = await statements.report(db, a, first)
        assert not page["unresolved"] and page["statement"]["entries"][0]["id"] == "late"
        now += 9 * statements.DAY
        through = now - 2 * statements.DAY
        data.update(complete=False, history_through=through, movements=[change(5, "2", through - 1)],
                    balances=[balance("USDT", "1234", "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        assert (await statements.report(db, a))["statement"]["count"] == 0
        data.pop("history_through")
        data.update(complete=True, movements=[], balances=[balance("USDT", "1013", "1")])
        await service.sync(db, a)
        assert v.client_stub.read.await_args.args[0] == through - 60
        assert (await service.latest(db, a))["matched"]
        assert (await statements.report(db, a))["statement"]["count"] == 1


async def test_cumulative_order_proof_and_restored_cash_are_independent_of_market_price(armed):
    v = armed
    a, = service.accounts(v.uid)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory.begin() as db:
        row = await db.get(service.VenueSnapshot, (v.uid, a.binding))
        row.data = dict(row.data, complete=False, matched=False, changes=["restore_required"])
    v.client_stub.read.side_effect = VenueError("unavailable")
    await post(v, "sync", expected=503)
    assert "restore_required" in (await desk(v))["changes"]
    v.client_stub.read.side_effect = None
    at = access.now()
    order = event("order", product="spot", filled="0.1", quantity="0.1", price="10", fee=None, fee_asset=None, at=at)
    data.update(events=[order], balances=[balance("USDT", "999", "1"), balance("BTC", "0.1", "10")])
    for _ in range(2):
        await post(v, "sync")
        row = await desk(v)
        assert {"restore_required", "fill_mismatch", "ledger_difference"} <= set(row["changes"])
        assert not row["writable"]
    data["events"].append(event("fill", product="spot", order_id="473", quantity="0.1", price="10", fee="0", at=at))
    data["balances"][1]["price"] = "21.11"
    await post(v, "sync")
    assert (await desk(v))["writable"]
    assert not (await report(v))["unresolved"]


@pytest.mark.parametrize("boundary", [True, False])
async def test_cash_position_and_funding_checks_ignore_unrealized_equity(armed, monkeypatch, boundary):
    v = armed
    start = (await report(v))["statement"]["opened_at"]
    now = access.now() + 5
    monkeypatch.setattr(access, "now", lambda: now)
    at = start if boundary else now
    v.client_stub.read.return_value.update(
        balances=[dict(balance("USDT", "1008", "1"), cash="1001.99")],
        positions=[dict(symbol="BTCUSDT", side="SHORT", quantity="1", mark_price="61000", leverage="2",
                        notional="610", margin_mode="cross", liquidation_price="90000", margin_ratio="1.5")],
        events=[event("fill", order_id="51", side="SELL", at=at, pnl="2"),
                event("funding", quantity=None, price=None, status="settled", side=None, fee="-0.02", cash_change="0", at=at)],
    )
    await post(v, "sync")
    item = (await report(v))["statement"]
    assert not item["blocked"] and item["points"][-1]["usdt"] == "1008"
    assert by_asset(item)["SWAP:BTCUSDT"]["trade"] == "-1"
    assert by_asset(item)["USDT"]["pnl"] == "2"
    assert by_asset(item)["USDT"]["funding"] == "0"
    assert next(e for e in item["entries"] if e["kind"] == "funding")["payment"] == "-0.02"


async def test_first_partial_observation_does_not_become_opening_or_double_charge_old_history(account):
    v = account
    data = v.client_stub.read.return_value
    data.update(complete=False, balances=[balance("USDT", "1", "1")])
    await post(v, "sync")
    assert not (await report(v))["days"]
    at = access.now() - 1  # strictly before the opening observation
    data.update(complete=True, balances=[balance("USDT", "51", "1")],
                movements=[change(i, "1", at) for i in range(50)])
    await post(v, "sync")
    assert (await report(v))["statement"]["count"] == 0
    data.update(balances=[balance("USDT", "102", "1")],
                movements=[change(i, "1", access.now()) for i in range(50, 101)])
    await post(v, "sync")
    item = (await report(v))["statement"]
    assert not item["blocked"] and item["count"] == 51 and len(item["entries"]) == 50
    last = (await report(v, "?offset=50"))["statement"]["entries"]
    assert len(last) == 1 and last[0] not in item["entries"]
    await report(v, "?offset=-1", expected=422)
    await report(v, "?day=0", expected=404)


async def test_partial_execution_invalidates_previous_cash_until_missing_order_id_arrives(armed):
    from fd_paper_trading.paper_exchange.order_wire import Snapshot

    v = armed
    v.client_stub.place.return_value = Snapshot("partial", "41", "0.0002")
    await post(v, "orders", ticket())
    assert (await desk(v))["changes"] == ["resync_fill"]
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_awaited_once()
    trade = event("fill", product="spot", quantity="0.0002", price="50000", at=access.now(), fee="0")
    data = v.client_stub.read.return_value
    data.update(balances=[balance("USDT", "990", "1"), balance("BTC", "0.0002", "50000")], events=[trade])
    await post(v, "sync")
    assert {"fill_mismatch", "missing_receipt"} <= set((await desk(v))["changes"])
    trade["order_id"] = "41"
    await post(v, "sync")
    assert (await desk(v))["writable"]
    item = (await report(v))["statement"]
    assert not item["blocked"] and item["count"] == 1 and item["entries"][0]["order_id"] == "41"


async def test_offsetting_unexplained_transfers_do_not_hide_intraday_discrepancy(armed):
    v = armed
    data = v.client_stub.read.return_value
    data.update(balances=[balance("USDT", "1070", "1")])
    await post(v, "sync")
    data.update(balances=[balance("USDT", "1000", "1")])
    await post(v, "sync")
    reversed_at = (await report(v))["statement"]["through"]
    await post(v, "sync")
    day = (await report(v))["statement"]
    assert by_asset(day)["USDT"]["difference"] == "0"
    assert day["issues"] == ["intraday_gap"] and day["blocked"]
    assert day["gaps"][0]["difference"] == "70"
    await post(v, "orders", ticket(), 409)
    # Use the observation timestamps, independent of time spent in HTTP
    # and database calls across second boundaries.
    data["movements"] = [change("1", "70", day["gaps"][0]["at"]), change("2", "-70", reversed_at)]
    await post(v, "sync")
    assert (await desk(v))["writable"]
    assert not (await report(v))["statement"]["gaps"]


async def test_only_receipts_covering_the_observed_time_can_resolve_a_gap(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    start = 1_800_000_000 // statements.DAY * statements.DAY + 600
    now = start
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        for delta, quantity in [(30, "1070"), (40, "1000")]:
            now = start + delta
            data.update(balances=[balance("USDT", quantity, "1")])
            await service.sync(db, a)
        # Earlier and later pairs replay through 1070 but neither accounts
        # for the observed increase at second 30.
        now = start + 90
        data["movements"] = [change(i, "70" if i % 2 else "-70", start + t)
                             for i, t in enumerate([10, 12, 60, 70], 1)]
        await service.sync(db, a)
        statement = (await statements.report(db, a))["statement"]
        assert statement["blocked"] and by_asset(statement)["USDT"]["difference"] == "0"
        assert statement["gaps"][0]["at"] == start + 30
        assert not (await service.latest(db, a))["matched"]
        data["movements"].extend([change(5, "70", start + 25), change(6, "-70", start + 35)])
        await service.sync(db, a)
        statement = (await statements.report(db, a))["statement"]
        assert statement["count"] == 6 and not statement["gaps"]
        assert (await service.latest(db, a))["matched"]


@pytest.mark.parametrize(("credit_ms", "debit_ms", "blocked"), [
    (None, None, False), (0, 999, False), (300, 300, False), (500, None, False), (802, 7, True),
])
async def test_same_second_receipts_respect_settlement_time_instead_of_lexical_id_order(
    account, monkeypatch, credit_ms, debit_ms, blocked,
):
    v = account
    a, = service.accounts(v.uid)
    now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now += 10
        observed = now
        data["balances"] = [balance("USDT", "1070", "1")]
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        now += 10
        data["balances"] = [balance("USDT", "1000", "1")]
        await service.sync(db, a)
        data["movements"] = [change(10, "-70", observed, millisecond=debit_ms),
                             change(9, "70", observed, millisecond=credit_ms)]
        await service.sync(db, a)
        item = (await statements.report(db, a))["statement"]
        assert by_asset(item)["USDT"]["difference"] == "0"
        assert item["blocked"] == bool(item["gaps"]) == blocked
        assert (await service.latest(db, a))["matched"] != blocked
        if credit_ms is not None and debit_ms is not None:
            assert [e["millisecond"] for e in item["entries"]] == sorted([credit_ms, debit_ms], reverse=True)


def test_same_instant_replay_keeps_fee_and_principal_atomic():
    from fd_paper_trading.paper_exchange import venue_book as book

    at = 1800000000
    events = [
        book.posting(change(10, "20", at, fee="0")),
        book.posting(change(11, "-10", at, kind="withdrawal", fee="-1")),
        book.posting(change(12, "9", at, fee="0")),
        book.posting(change(9, "3", at, fee="0")),
    ]
    opening = {"USDT": "1000"}
    lines = book.statement(opening, {"USDT": "1021"}, events)
    # +9 and +3 may have arrived before the others. A -10 alone cannot
    # have been observed because the withdrawal also charged a fee of 1.
    gaps = [dict(asset="USDT", at=at, observed=value) for value in ("1012", "990")]
    assert book.checkpoints(gaps, opening, lines, events, at) == gaps[1:]


@pytest.mark.parametrize("provider", ["binance", "okx"])
async def test_balances_have_their_own_acquisition_window_before_slow_history(wire, monkeypatch, provider):
    from types import SimpleNamespace
    from fd_paper_trading.paper_exchange import venue_client, venue_client_read

    _, handlers = wire
    (binance_read if provider == "binance" else okx_read)(handlers)
    path = ("GET", "/api/v3/account" if provider == "binance" else "/api/v5/account/balance")
    history = ("GET", "/api/v3/exchangeInfo" if provider == "binance" else "/api/v5/public/instruments")
    response, markets = handlers[path], handlers[history]
    start = now = int(time.time())

    def balances(_):
        nonlocal now
        now = start + 2
        return response

    def slow(req):
        nonlocal now
        now = start + 15
        return markets(req) if callable(markets) else markets

    clock = SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
    monkeypatch.setattr(venue_client, "time", clock)
    monkeypatch.setattr(venue_client_read, "time", clock)
    handlers[path], handlers[history] = balances, slow
    if provider == "okx":
        positions = handlers["GET", "/api/v5/account/positions"]

        def swaps(_):
            nonlocal now
            now = start + 4
            return positions

        handlers["GET", "/api/v5/account/positions"] = swaps
    api = client(provider)
    await api.identity()
    result = await api.read(start - 60)
    assert now == start + 15
    assert result["observed_from"] == start
    if provider == "okx":
        assert result["cash_through"] == start + 2 and result["observed_at"] == start + 4
    else:
        assert result["observed_at"] == start + 2


@pytest.mark.parametrize("reports_window", [True, False])
async def test_late_transfer_during_balance_read_across_midnight_does_not_advance_history_cursor(
    account, monkeypatch, reports_window,
):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1800000000 // statements.DAY * statements.DAY
    opening = now = midnight - 90
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value

    async def capture(*args, **kwargs):
        nonlocal now
        # Read began before midnight. Cash arrived before the balance
        # response. Paginating history finished another 15 seconds later.
        now = midnight + 17
        timing = dict(observed_from=midnight - 1, observed_at=midnight + 2) if reports_window else {}
        return data | dict(balances=[balance("USDT", "1070", "1")]) | timing

    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now = midnight - 3
        v.client_stub.read.side_effect = capture
        await service.sync(db, a)
        row = await db.get(service.VenueSnapshot, (v.uid, a.binding))
        assert row.cursor == opening
        item = (await statements.report(db, a))["statement"]
        assert item["blocked"] and item["day"] == midnight // statements.DAY
        assert item["through"] == item["gaps"][0]["at"] == midnight + (2 if reports_window else 17)
        if reports_window:
            assert item["gaps"][0]["observed_from"] == midnight - 1
        now = midnight + 25
        v.client_stub.read.side_effect = None
        data.update(balances=[balance("USDT", "1070", "1")], movements=[change(9, "70", midnight + 1)])
        await service.sync(db, a)
        assert v.client_stub.read.await_args.args[0] == opening - 60
        assert (await service.latest(db, a))["matched"]
        assert not (await statements.report(db, a))["unresolved"]
        now = midnight + 40
        v.client_stub.read.side_effect = lambda *args, **kwargs: data | dict(observed_at=now + 1)
        with pytest.raises(VenueError, match="unavailable"):
            await service.sync(db, a)
        await db.refresh(row)
        assert row.cursor == midnight + 25 and not row.data["matched"]


def test_checkpoint_accepts_only_states_reached_during_the_balance_read():
    from fd_paper_trading.paper_exchange import venue_book as book

    events = [book.posting(change(i, amount, at, fee="0")) for i, (amount, at) in enumerate(
        [("555", 90), ("-555", 91), ("70", 101), ("-70", 102), ("85", 110), ("-85", 111)],
    )]
    opening = {"USDT": "1000"}
    lines = book.statement(opening, opening, events)
    gaps = [dict(asset="USDT", at=103, observed_from=100, observed=observed)
            for observed in ("1555", "1070", "1085")]
    assert book.checkpoints(gaps, opening, lines, events, 120) == [gaps[0], gaps[2]]


def test_cash_and_position_observations_keep_distinct_time_bounds():
    from fd_paper_trading.paper_exchange import venue_book as book

    opening = {"USDT": "1000", "SWAP:BTCUSDT": "0"}
    balances = {"USDT": "1070", "SWAP:BTCUSDT": "1"}
    lines = book.statement(opening, balances, [])
    gaps = book.checkpoints([], opening, lines, [], 106, observed_from=100, cash_through=102)
    assert [(g["asset"], g["observed_from"], g["at"]) for g in gaps] == [
        ("USDT", 100, 102), ("SWAP:BTCUSDT", 102, 106),
    ]
    # Only the position was acquired while this settlement was visible.
    receipt = dict(at=104, legs=[dict(asset="USDT", amount="70", role="pnl"),
                                 dict(asset="SWAP:BTCUSDT", amount="1", role="trade")])
    lines = book.statement(opening, balances, [receipt])
    assert book.checkpoints(gaps, balances, lines, [receipt], 110) == [gaps[0]]


@pytest.mark.parametrize(("elapsed", "carry"), [(0, True), (10, True), (10, False)])
async def test_opening_history_includes_a_transfer_after_the_balance_was_sampled(
    account, monkeypatch, elapsed, carry,
):
    v = account
    a, = service.accounts(v.uid)
    opening = now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    data["movements"] = [
        change(1, "13", opening - 1),
        change(2, "7", opening, millisecond=100),
        change(3, "70", opening, millisecond=900),
    ]
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        assert (await statements.report(db, a))["statement"]["count"] == 0
        assert (await service.latest(db, a))["changes"] == ["opening_pending"]
        now += elapsed
        # Overlap can omit the receipt on the next read.
        data.update(balances=[balance("USDT", "1070" if carry else "1000", "1")], movements=[])
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        for _ in range(2):
            item = (await statements.report(db, a))["statement"]
            assert not item["blocked"] and not item["gaps"]
            assert by_asset(item)["USDT"]["external"] == ("70" if carry else "0")
            assert [e["id"] for e in item["entries"]] == (["3"] if carry else [])
            data["movements"] = [change(3, "70", opening, millisecond=900)]
            now += 2
            await service.sync(db, a)
        if not carry:
            # An unreceipted change much later cannot reuse opening history.
            now += 90
            data["balances"] = [balance("USDT", "1070", "1")]
            await service.sync(db, a)
            assert not (await service.latest(db, a))["matched"]


async def test_opening_uncertainty_survives_partial_history_restart_and_midnight(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    now = midnight - 2
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    data.update(complete=False, movements=[change(7, "800", now)])
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now += 1
        data.update(complete=True, movements=[change(1, "70", now)])
        await service.sync(db, a)
        assert (await service.latest(db, a))["changes"] == ["opening_pending"]
        # Another read of the same balance within the same second is no proof.
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
    async with v.state.db.session_factory() as db:
        now = midnight + 10
        data.update(movements=[], balances=[balance("USDT", "1100", "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        now += 10
        # The next observed amount alone happens to match the pending
        # receipt. It cannot justify the first independent observation.
        data.update(balances=[balance("USDT", "1070", "1")])
        await service.sync(db, a)
        item = await statements.report(db, a)
        assert item["unresolved"] and item["statement"]["count"] == 0
        now += 10
        data["movements"] = [change(2, "30", midnight + 5), change(3, "-30", midnight + 12)]
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        page = await statements.report(db, a)
        assert not page["unresolved"] and len(page["days"]) == 2
        assert page["statement"]["count"] == 3
        assert by_asset(page["statement"])["USDT"]["external"] == "70"
        day = page["days"][-1]["day"]
        assert (await statements.report(db, a, day))["statement"]["count"] == 0


@pytest.mark.parametrize(("milliseconds", "expected"), [((100, 900), {1}), ((900, 100), None),
                                                         ((None, None), {1}), ((100, 100), {1})])
def test_opening_requires_a_whole_receipt_and_a_possible_time_order(milliseconds, expected):
    from fd_paper_trading.paper_exchange import venue_book as book

    at = 1_800_000_000
    rows = [book.posting(change(i, amount, at, fee=fee, millisecond=ms))
            for i, (amount, fee, ms) in enumerate([("7", "0", milliseconds[0]), ("71", "-1", milliseconds[1])])]
    lines = book.statement({"USDT": "1000"}, {"USDT": "1070"}, [])
    assert book.receipts_after_sample(rows, lines, at) == expected
    lines = book.statement({"USDT": "1000"}, {"USDT": "1071"}, [])
    assert book.receipts_after_sample(rows, lines, at) is None


def test_opening_checks_all_assets_and_rejects_ambiguous_receipts():
    from fd_paper_trading.paper_exchange import venue_book as book

    at = 1_800_000_000
    change_a = book.posting(change(1, "10", at, fee="0"))
    change_b = book.posting(change(2, "10", at, fee="0"))
    lines = book.statement({"USDT": "1000"}, {"USDT": "1010"}, [])
    assert book.receipts_after_sample([change_a, change_b], lines, at) is None
    trade = book.posting(event("fill", product="spot", order_id="25", quantity="1", price="10",
                               side="SELL", at=at, fee="0"))
    assert book.receipts_after_sample([trade], lines, at) is None
    lines = book.statement({"USDT": "1000", "BTC": "1"}, {"USDT": "1010"}, [])
    assert book.receipts_after_sample([trade], lines, at) == {0}
    # Movements after the cash read cannot already be part of its opening,
    # even if they precede the end of the slower positions read.
    unchanged = book.statement({"USDT": "1000"}, {"USDT": "1000"}, [])
    assert book.receipts_after_sample([change_a], unchanged, at - 1) is None


def test_large_opening_group_preserves_ties_and_complete_batches():
    from fd_paper_trading.paper_exchange import venue_book as book

    at = 1_800_000_000
    lines = book.statement({"USDT": "1000"}, {"USDT": "1005"}, [])
    events = [book.posting(change(i, "1", at, fee="0", millisecond=i)) for i in range(15)]
    assert book.receipts_after_sample(events, lines, at) == set(range(10, 15))
    assert book.receipts_after_sample([e | {"millisecond": 3} for e in events], lines, at) is None


@pytest.mark.parametrize("timing", ["before", "after", "late", "unexplained"])
@pytest.mark.parametrize("latency", [0, 2])
async def test_last_sample_of_the_day_does_not_steal_the_next_settlement(account, monkeypatch, timing, latency):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    now = midnight - 20
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now = midnight - 1 - latency
        receipt = change(7, "70", now + latency // 2, millisecond=912)

        async def read(*args, **kwargs):
            nonlocal now
            start = now
            now += latency
            return data | dict(observed_from=start, observed_at=now)

        v.client_stub.read.side_effect = read
        if timing in {"before", "after"}:
            data["movements"] = [receipt]
        if timing == "before":
            data["balances"] = [balance("USDT", "1070", "1")]
        await service.sync(db, a)
        now = midnight + 5
        v.client_stub.read.side_effect = None
        data.update(balances=[balance("USDT", "1070", "1")], movements=[receipt] if timing == "late" else [])
        await service.sync(db, a)
        current = await statements.report(db, a)
        previous = await statements.report(db, a, midnight // statements.DAY - 1)
        assert (await service.latest(db, a))["matched"] == (timing != "unexplained")
        assert previous["statement"]["count"] == int(timing == "before")
        assert current["statement"]["count"] == int(timing in {"after", "late"})
        if timing != "unexplained":
            assert current["unresolved"] is None
            assert all(by_asset(s["statement"])["USDT"]["difference"] == "0" for s in (previous, current))


async def test_late_opening_receipt_inside_the_acquisition_window_remains_eligible(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    start = now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value

    async def slow(*args, **kwargs):
        nonlocal now
        now += 8
        return data | dict(observed_from=start + 1, observed_at=start + 4)

    async with v.state.db.session_factory() as db:
        v.client_stub.read.side_effect = slow
        await service.sync(db, a)
        v.client_stub.read.side_effect = None
        now += 10
        data.update(movements=[change(1, "70", start + 2), change(2, "1", start)],
                    balances=[balance("USDT", "1070", "1")])
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        item = (await statements.report(db, a))["statement"]
        assert item["opened_at"] == start + 1
        assert [r["id"] for r in item["entries"]] == ["1"]


@pytest.mark.parametrize(("lag", "already_paid"), [(0, True), (2, True), (0, False), (2, False)])
async def test_late_opening_history_uses_the_first_independent_close_even_after_restart(
    account, monkeypatch, lag, already_paid,
):
    v = account
    a, = service.accounts(v.uid)
    start = now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value

    async def slow(*args, **kwargs):
        nonlocal now
        now += lag
        return data | dict(observed_from=start, observed_at=now)

    async with v.state.db.session_factory() as db:
        v.client_stub.read.side_effect = slow
        await service.sync(db, a)
        v.client_stub.read.side_effect = None
        now += 10
        data["balances"] = [balance("USDT", "1000" if already_paid else "1070", "1")]
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"] == already_paid
    async with v.state.db.session_factory() as db:
        now += 10
        data["movements"] = [change(7, "70", start + lag // 2)]
        for _ in range(2):
            await service.sync(db, a)
            row = (await statements.report(db, a))["statement"]
            assert not row["blocked"] and not row["gaps"]
            assert row["count"] == int(not already_paid)
            assert (await service.latest(db, a))["matched"]
        # A later unexplained change cannot move an opening payment forward.
        if already_paid:
            now += 10
            data["balances"] = [balance("USDT", "1070", "1")]
            await service.sync(db, a)
            assert not (await service.latest(db, a))["matched"]


async def test_delayed_opening_payment_must_not_explain_a_later_unrelated_increase(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    start = now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now += 30
        await service.sync(db, a)
        now += 30
        data.update(movements=[change(7, "70", start)], balances=[balance("USDT", "1070", "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        row = (await statements.report(db, a))["statement"]
        assert row["count"] == 0 and by_asset(row)["USDT"]["difference"] == "70"
        data["movements"].append(change(8, "70", now - 1))
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        assert [r["id"] for r in (await statements.report(db, a))["statement"]["entries"]] == ["8"]


@pytest.mark.parametrize("delay", [0, 1])
async def test_late_offset_in_the_opening_second_is_preserved_when_a_change_was_observed(account, monkeypatch, delay):
    v = account
    a, = service.accounts(v.uid)
    start = now = 1_800_000_000
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        for value in ("1000", "1070"):
            data["balances"] = [balance("USDT", value, "1")]
            await service.sync(db, a)
        now += delay
        data["balances"] = [balance("USDT", "1000", "1")]
        await service.sync(db, a)
        now += 20
        assert not (await service.latest(db, a))["matched"]
        data["movements"] = [change(1, "70", start, millisecond=50), change(2, "-70", start + delay, millisecond=850)]
        await service.sync(db, a)
        item = (await statements.report(db, a))["statement"]
        assert not item["blocked"] and not item["gaps"] and item["count"] == 2


async def test_late_receipt_at_yesterdays_close_cannot_cover_an_unrelated_change_today(account, monkeypatch):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    now = midnight - 30
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now = midnight - 1
        await service.sync(db, a)
        now = midnight + 10
        await service.sync(db, a)
        now += 60
        data.update(balances=[balance("USDT", "1070", "1")], movements=[change(1, "70", midnight - 1)])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        assert (await statements.report(db, a))["statement"]["blocked"]


@pytest.mark.parametrize(("lag", "side"), [(0, "incoming"), (2, "incoming"), (2, "outgoing")])
async def test_late_evidence_retries_both_sides_of_a_retained_utc_cut(account, monkeypatch, lag, side):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    now = midnight - 30
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    earlier_total = "1030" if side == "outgoing" else "1000"
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        now = midnight - 1
        data.update(movements=[change(7, "70", now)], balances=[balance("USDT", earlier_total, "1")])
        await service.sync(db, a)
        now = midnight + 10
        data.update(movements=[], balances=[balance("USDT", "1100", "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        now += 10
        data.update(movements=[change(9, "-10", now - 2)], balances=[balance("USDT", "1090", "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
    async with v.state.db.session_factory() as db:
        now += lag * statements.DAY
        when = midnight + 5 if side == "incoming" else midnight - 10
        data["movements"] = [change(8, "30", when)]
        for _ in range(2):
            await service.sync(db, a)
            assert (await service.latest(db, a))["matched"]
            before = await statements.report(db, a, midnight // statements.DAY - 1)
            after = await statements.report(db, a, midnight // statements.DAY)
            assert before["unresolved"] is None
            assert [r["id"] for r in before["statement"]["entries"]] == (["8"] if side == "outgoing" else [])
            assert {r["id"] for r in after["statement"]["entries"]} == (
                {"7", "8", "9"} if side == "incoming" else {"7", "9"}
            )
            for item in (before, after):
                assert not item["statement"]["gaps"]
                assert by_asset(item["statement"])["USDT"]["difference"] == "0"


@pytest.mark.parametrize(("at_opening", "second"), [(True, "30"), (False, "30"), (False, "70")])
async def test_two_sequential_samples_with_payments_after_both_reads(account, monkeypatch, at_opening, second):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    now = midnight - 30
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        if not at_opening:
            await service.sync(db, a)
        now = midnight - 1
        data["movements"] = [change(7, "70", now)]
        await service.sync(db, a)
        now = midnight + 20
        data.update(balances=[balance("USDT", "1070", "1")], movements=[change(3, second, now)])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
        now += statements.DAY
        data.update(balances=[balance("USDT", str(1070 + int(second)), "1")], movements=[])
        for _ in range(2):
            await service.sync(db, a)
            assert (await service.latest(db, a))["matched"]
            for day, ids in [(-1, []), (0, ["7"]), (1, ["3"])]:
                item = (await statements.report(db, a, midnight // statements.DAY + day))["statement"]
                assert [r["id"] for r in item["entries"]] == ids
                assert not item["blocked"] and not item["gaps"]


@pytest.mark.parametrize(("observed", "later", "cash", "old_ids", "new_ids"), [
    (["1070", "1000"], "1000", ["70", "-70"], {"1", "2"}, set()),
    (["1070"], "1070", ["70"], {"1"}, set()),
    (["1070"], "1000", ["70", "-70"], {"1"}, {"2"}),
    (["1070", "1000"], "1020", ["70", "-70", "20"], {"1", "2"}, {"3"}),
])
async def test_opening_evidence_is_not_lost_when_receipts_arrive_on_another_day(
    account, monkeypatch, observed, later, cash, old_ids, new_ids,
):
    v = account
    a, = service.accounts(v.uid)
    midnight = 1_800_000_000 // statements.DAY * statements.DAY
    start = now = midnight - 1
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        for amount in observed:
            data.update(balances=[balance("USDT", amount, "1")])
            await service.sync(db, a)
        day = (await statements.report(db, a))["statement"]
        assert day["blocked"] and day["gaps"][0]["observed"] == "1070"
        now = midnight + 10
        data.update(balances=[balance("USDT", later, "1")])
        await service.sync(db, a)
        assert not (await service.latest(db, a))["matched"]
    async with v.state.db.session_factory() as db:
        now += 60
        data["movements"] = [change(i, value, start) for i, value in enumerate(cash, 1)]
        for _ in range(2):
            await service.sync(db, a)
            assert (await service.latest(db, a))["matched"]
            for index, ids in [(-1, old_ids), (0, new_ids)]:
                item = (await statements.report(db, a, midnight // statements.DAY + index))["statement"]
                assert {p["id"] for p in item["entries"]} == ids
                assert not item["blocked"] and not item["gaps"]
                assert by_asset(item)["USDT"]["difference"] == "0"


@pytest.mark.parametrize("sign", [1, -1])
async def test_unexplained_intermediate_balance_survives_convergence_to_a_larger_receipt(
    account, monkeypatch, sign,
):
    v = account
    a, = service.accounts(v.uid)
    now = start = 1_800_000_000 // statements.DAY * statements.DAY + 3600
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    async with v.state.db.session_factory() as db:
        await service.sync(db, a)
        # A single transfer cannot explain a balance half way to the
        # resulting total, even if the next reading reaches that total.
        data["movements"] = [change(1, str(20 * sign), start + 20)]
        for offset, amount in [(30, 10), (40, 20), (50, 20)]:
            now = start + offset
            data["balances"] = [balance("USDT", str(1000 + amount * sign), "1")]
            await service.sync(db, a)
        day = (await statements.report(db, a))["statement"]
        assert by_asset(day)["USDT"]["difference"] == "0"
        assert day["blocked"] and day["issues"] == ["intraday_gap"]
        assert [(g["at"], g["observed"]) for g in day["gaps"]] == [(start + 30, str(1000 + sign * 10))]
        assert not (await service.latest(db, a))["matched"]
        # Only receipts covering that intermediate reading clear it.
        data["movements"].extend([change(2, str(-sign * 10), start + 25), change(3, str(sign * 10), start + 35)])
        now += 20
        await service.sync(db, a)
        assert (await service.latest(db, a))["matched"]
        assert not (await statements.report(db, a))["unresolved"]
