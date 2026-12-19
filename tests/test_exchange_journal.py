"""Exercise private annotations, ledger aggregation and optimistic updates on PostgreSQL."""

import asyncio
import csv
import io
from decimal import Decimal
from uuid import uuid4

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange.review import PAGE_SIZE
from test_exchange_review import report
from test_exchange_security import api_token
from test_paper_exchange import BASE, NOW, command, manage, order, submit, user, venue, wallet

PATH = BASE + "/journal"


def draft(**changes):
    return {"notes": "  Check the breakout  ", "emotion": "calm", "rating": 4,
            "tags": ["  复盘 ", "ＢＴＣ"], "version": None, **changes}


async def save(v, key, **changes):
    r = await v.client.put(f"{PATH}/{key}", headers=v.auth, json=draft(**changes))
    assert r.status_code == 200, r.text
    assert "no-store" in r.headers["cache-control"]
    return r.json()


async def listing(v, auth=None, csv_file=False, **filters):
    path = PATH + ("/export" if csv_file else "/search")
    r = await v.client.post(path, headers=auth or v.auth, json=filters)
    assert r.status_code == 200, r.text
    assert "no-store" in r.headers["cache-control"]
    if csv_file:
        assert r.headers["content-disposition"] == 'attachment; filename="fd-paper-journal.csv"'
        return list(csv.DictReader(io.StringIO(r.text, newline="")))
    return r.json()


async def test_annotations_are_private_and_do_not_change_wallet_or_order(venue):
    v = venue
    other, token = await user(v.client), await api_token(v, v.auth)
    key = (await submit(v, order()))["id"]
    path = f"{PATH}/{key}"
    before, history = await wallet(v), await report(v, "/orders")
    new = (await v.client.get(path, headers=v.auth)).json()
    assert new["order_id"] == key and new["created_at"] == NOW
    assert new["notes"] == "" and new["rating"] is new["version"] is new["updated_at"] is None
    assert (await listing(v))["summary"] == {"count": 0, "settled": 0, "avg_rating": None, "realized_pnl": None}
    note = await save(v, key)
    assert note["notes"] == "Check the breakout" and note["tags"] == ["复盘", "BTC"]
    assert (await v.client.get(path, headers=v.auth)).json() == note
    assert (await listing(v))["items"] == [note]
    assert (await listing(v, auth=other))["items"] == []
    assert await listing(v, auth=other, csv_file=True) == []
    for auth, status in (({}, 401), (token, 403), (other, 404)):
        for method, kwargs in (
            ("GET", {}), ("PUT", {"json": draft()}), ("DELETE", {"params": {"version": note["version"]}}),
        ):
            r = await v.client.request(method, path, headers=auth, **kwargs)
            assert r.status_code == status and note["notes"] not in r.text
        if auth != other:
            for action in ("search", "export"):
                r = await v.client.post(f"{PATH}/{action}", headers=auth, json={})
                assert r.status_code == status
    assert await wallet(v) == before
    assert await report(v, "/orders") == history


async def test_partial_executions_share_one_revision_and_reprice_when_closed(venue):
    v = venue
    ask = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()["detail"]["book"]["asks"][0]
    size = Decimal(str(ask["quantity"])) + Decimal("0.01")
    child = await submit(v, order(product="futures", side="LONG", leverage=2,
                                  quantity=str(size), limit_price=ask["price"]))
    parent = child["execution"]["parent_id"]
    key = child["id"]
    assert key != parent
    new = await save(v, key)
    assert new["order_id"] == parent and new["status"] == "PARTIAL"
    assert new["realized_pnl"] is None
    assert (await v.client.get(f"{PATH}/{parent}", headers=v.auth)).json() == new
    assert (await v.client.put(f"{PATH}/{parent}", headers=v.auth, json=draft())).status_code == 409
    await command(v, f"/orders/{parent}/cancel")
    await submit(v, manage(quantity="0.001"), f"/{key}/close")
    partial = await listing(v)
    await submit(v, manage(), f"/{key}/close")
    result = await listing(v, product="futures")
    [original] = (await report(v, "/orders"))["items"]
    [item] = result["items"]
    assert item["status"] == original["status"]
    assert item["version"] == new["version"]
    assert Decimal(item["realized_pnl"]) == Decimal(original["realized_pnl"])
    assert partial["summary"]["realized_pnl"] != result["summary"]["realized_pnl"]
    assert result["summary"] == {"count": 1, "settled": 1, "avg_rating": "4.00",
                                 "realized_pnl": item["realized_pnl"]}


async def test_filters_tag_attribution_and_quoted_csv_export(venue):
    v = venue
    buy = await submit(v, order())
    sell = await submit(v, order(side="SELL"))
    eth = await submit(v, order(symbol="ETHUSDT"))
    await save(v, buy["id"])
    private = '=SUM(2,3)\n"50%_risk"'
    item = await save(v, sell["id"], notes=private, rating=2, tags=["＝rule", "BTC"], emotion="impulsive")
    await save(v, eth["id"], notes="500xrisk", rating=3, tags=[])
    all_rows = await listing(v)
    assert all_rows["summary"] == {"count": 3, "avg_rating": "3.00", "settled": 1,
                                    "realized_pnl": item["realized_pnl"]}
    assert all_rows["by_tag"][0] == {"tag": "BTC", "count": 2, "avg_rating": "3.00", "settled": 1,
                                     "realized_pnl": item["realized_pnl"]}
    assert [row["count"] for row in all_rows["by_emotion"]] == [2, 1]
    assert len((await listing(v, q="btc"))["items"]) == 2
    for filters in (dict(symbol="BTCUSDT", emotion="impulsive", tag="BTC"),
                    dict(q="50%_RISK"), dict(tag="=rule")):
        assert (await listing(v, **filters))["items"] == [item]
        [csv_row] = await listing(v, csv_file=True, **filters)
        assert csv_row["order_id"] == sell["id"]
        assert csv_row["notes"] == "'" + private
        assert csv_row["tags"] == "'=rule, BTC"
        assert csv_row["realized_pnl"] == item["realized_pnl"]
    assert not (await listing(v, tag="btc"))["items"]


async def test_concurrent_saves_and_delete_recreate_reject_stale_revisions(venue):
    v = venue
    key = (await submit(v, order()))["id"]
    path = f"{PATH}/{key}"

    async def compete(version):
        rows = await asyncio.gather(*(
            v.client.put(path, headers=v.auth, json=draft(notes=text, version=version))
            for text in ("my first idea", "my second idea")
        ))
        ok, stale = sorted(rows, key=lambda r: r.status_code)
        assert ok.status_code == 200 and stale.status_code == 409
        assert stale.json()["error"]["code"] == "journal_conflict"
        assert (await v.client.get(path, headers=v.auth)).json() == ok.json()
        return ok.json()["version"]

    initial = await compete(None)
    current = await compete(initial)
    assert current != initial
    assert (await v.client.delete(path, headers=v.auth, params={"version": initial})).status_code == 409
    assert (await v.client.delete(path, headers=v.auth, params={"version": current})).status_code == 204
    assert not (await listing(v))["items"]
    new = await save(v, key)
    assert new["version"] not in (initial, current)
    stale = await v.client.put(path, headers=v.auth, json=draft(notes="obsolete", version=current))
    assert stale.status_code == 409
    assert (await listing(v))["items"] == [new]


async def test_journal_validation_rejects_unsafe_or_ambiguous_fields(venue):
    v = venue
    path = f"{PATH}/{(await submit(v, order()))['id']}"
    for fields in (
        {"rating": 0}, {"rating": 6}, {"rating": True}, {"emotion": "unknown"}, {"notes": " \n "},
        {"notes": "a\0b"}, {"notes": "n" * 2001}, {"tags": ["a", "ａ"]}, {"tags": [" a ", "a"]},
        {"tags": [""]}, {"tags": ["a，b"]}, {"tags": ["a\nb"]}, {"tags": ["a\ufeffb"]},
        {"tags": ["a" * 21]}, {"tags": list("abcdef")}, {"version": 42}, {"realized_pnl": "123"},
    ):
        assert (await v.client.put(path, headers=v.auth, json=draft(**fields))).status_code == 422, fields
    for fields in ({"before": 0}, {"user_id": str(uuid4())}, {"q": "\0"}, {"tag": "abc、xyz"}):
        r = await v.client.post(PATH + "/search", headers=v.auth, json=fields)
        assert r.status_code == 422
    assert (await v.client.put(f"{PATH}/{uuid4()}", headers=v.auth, json=draft())).status_code == 404
    assert (await v.client.get(f"{PATH}/copy-%00", headers=v.auth)).status_code == 404
    assert not (await listing(v))["items"]


async def test_copy_fill_identity_and_results_survive_practice_reset(venue):
    v = venue
    plan = await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    await command(v, "/copies/" + plan["id"], operation="stop")
    original = (await report(v, "/orders", source="copy"))["items"]
    saved = []
    for trade in original:
        item = await save(v, trade["id"])
        assert item["order_id"].startswith("copy-")
        for field in ("product", "symbol", "side", "status", "created_at", "realized_pnl"):
            assert trade[field] == item[field]
        saved.append(item)
    state = await wallet(v)
    await command(v, "/assets", operation="reset", expected_sequence=state["sequence"], confirm="RESET")
    data = await listing(v)
    assert data["items"] == saved
    assert data["summary"]["count"] == 2 and data["summary"]["settled"] == 1
    assert data["summary"]["realized_pnl"] == original[0]["realized_pnl"]


async def test_page_cursor_does_not_truncate_stats_export_or_tag_filter(venue):
    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    items = []
    for index in range(PAGE_SIZE + 1):
        key = (await submit(v, order(limit_price="20000", quantity="0.001")))["id"]
        items.append(await save(v, key, tags=[str(index)]))
    first = await listing(v)
    second = await listing(v, before=first["before"])
    assert first["items"] == items[:0:-1] and second["items"] == [items[0]]
    assert second["before"] is None
    assert first["summary"] == second["summary"] and first["summary"]["count"] == PAGE_SIZE + 1
    assert len(second["by_tag"]) == 30
    assert (await listing(v, tag="9"))["items"] == [items[9]]
    assert len(await listing(v, csv_file=True, before=first["before"])) == PAGE_SIZE + 1
