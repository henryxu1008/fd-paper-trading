"""Owner-scoped account and strategy evidence on a disposable local venue."""
import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import assistant_intent as nlp, assistant_records as records
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from test_exchange_assistant import URL, ask, facts
from test_exchange_review import report
from test_exchange_strategies import dca
from test_exchange_strategy_performance import performance, tick
from test_exchange_strategy_versions import candidate, history, shadow, start, switch
from test_paper_exchange import BASE, MONDAY, NOW, command, manage, order, submit, user, venue, wallet


@pytest.mark.parametrize("intent,phrases", [
    ("diagnosis", ["诊断我的账户", "診斷我的帳戶", "口座を診断", "Diagnose my account", "账户体检"]),
    ("compare", ["对比我的策略", "對比我的策略", "戦略を比較", "Compare my strategies", "策略对比"]),
    ("behavior", ["分析最近 7 天交易行为", "分析最近 7 天交易行為", "直近7日間の取引行動を分析",
                  "Analyze my trading behavior over the last 7 days", "交易习惯"]),
])
def test_multilingual_account_insights(intent, phrases):
    for phrase in phrases:
        assert nlp._offline(nlp.normalize(phrase)) == intent, phrase


async def test_diagnosis_joins_both_stress_scenarios_and_the_owner_review_without_trading(venue):
    v = venue
    other = await user(v.client)
    await submit(v, order())
    before = await wallet(v)
    data = await ask(v, "诊断我的账户最近7天")
    assert [c["source"] for c in data["citations"]] == ["portfolio", "review"]
    assert data["citations"][1]["start"] == MONDAY - 6 * DAY
    numbers = facts(data)
    assert numbers["positions"] == numbers["fills"] == 1 and numbers["closed"] == 0
    assert numbers["equity"] == Decimal(before["equity"])
    assert numbers["shock"] < 0 < numbers["up_shock"]
    for key, change in (("shock", "-5"), ("up_shock", "5")):
        scenario = await v.client.post(BASE + "/stress", headers=v.auth, json={"shock_pct": change})
        assert numbers[key] == Decimal(scenario.json()["change"])
    assert (await wallet(v)) == before
    peer = await ask(v, "Diagnose my account", auth=other)
    assert set(peer["findings"]) == {"empty", "idle"} and not peer["records"]
    async with v.app.state.db.session_factory() as db:
        assert list(await db.scalars(select(Wallet.user_id))) == [UUID(before["user"]["id"])]
    for question in ("昨天账户诊断", "诊断我的 ETH 账户", "分析最近 400 天交易行为", "比较最近 7 天策略"):
        unclear = await ask(v, question)
        assert unclear["findings"] == ["clarify"] and not unclear["facts"] and not unclear["draft"]
    v.clock.now = NOW - 2
    rewind = await ask(v, "账户诊断")
    assert "clock_gap" in rewind["findings"] and "equity" not in facts(rewind)
    assert facts(rewind)["fills"] == 0 and not rewind["records"]


async def test_behavior_cites_full_peak_and_longest_run_excludes_idle_and_future_dates(venue):
    v = venue
    # Two losing days separated by an idle day. Open-only days end the run.
    for days, sides in [(0, ["BUY", "SELL", "BUY", "SELL"]), (2, ["BUY", "SELL"]), (3, ["BUY"]),
                        (4, ["BUY"]), (5, ["BUY"]), (6, ["BUY"])]:
        v.clock.now = NOW + days * DAY
        for side in sides:
            await submit(v, order(side=side, quantity="0.001", quoted_at=v.clock.now))
    await submit(v, order(symbol="ETHUSDT", quantity="0.01", quoted_at=v.clock.now))
    data = await ask(v, "分析 BTC 最近 7 天交易行为")
    numbers = facts(data)
    assert numbers["fills"] == 10 and numbers["closed"] == 3 and numbers["active_days"] == 6
    assert numbers["peak_fills"] == 4 and numbers["peak_share"] == 40
    assert numbers["loss_streak"] == 2 and numbers["losses"] == 3 and numbers["wins"] == 0
    window, streak = data["citations"]
    assert (window["start"], window["at"]) == (MONDAY, v.clock.now)
    assert (streak["start"], streak["at"]) == (MONDAY, MONDAY + 3 * DAY - 1)
    assert "truncated" in data["findings"] and len(data["records"]) == 5
    peak = data["records"][0]
    assert peak["at"] == MONDAY and peak["symbol"] == "BTCUSDT" and facts(peak)["fills"] == 4
    v.clock.now = NOW
    past = await ask(v, "分析今天交易行为")
    assert facts(past)["loss_streak"] == 1 and facts(past)["fills"] == 4
    assert past["citations"][1]["at"] == NOW
    empty = await ask(v, "分析昨天交易行为")
    assert facts(empty)["active_days"] == 0 and not {"peak_share", "loss_streak"} & facts(empty).keys()
    assert len(empty["citations"]) == 1 and "idle" in empty["findings"]


async def test_strategy_comparison_matches_only_the_current_funded_activation_and_exact_receipts(venue):
    v = venue
    path = await start(v)
    first = path.split("/")[-1]
    solo = await ask(v, "策略对比")
    assert set(solo["findings"]) == {"need_pair", "no_fills"}
    assert facts(solo["records"][0])["fills"] == 0
    second = (await command(v, "/strategies", **dca(symbol="ETHUSDT", quoted_at=v.clock.now, mirror=True)))["id"]
    await candidate(v, path)
    await shadow(v, path)
    ids = [first, second]
    initial = await ask(v, "Compare my strategies", compare_ids=ids)
    assert "mixed_symbols" in initial["findings"]
    assert [r["reference"] for r in initial["records"]] == ids
    assert facts(initial["records"][0])["fills"] == 0 and "fill_order" not in initial["records"][0]
    assert facts(initial["records"][1])["fills"] == 1
    await tick(v)
    await switch(v, path)
    await tick(v)
    await switch(v, path, 1, "rollback")
    current = (await history(v, path))["release"]
    await tick(v)
    await command(v, "/copies/" + first, operation="stop")
    before = await wallet(v)
    result = await ask(v, "对比我的策略", compare_ids=ids[::-1])
    assert (await wallet(v)) == before and not result["draft"]
    assert [r["reference"] for r in result["records"]] == ids[::-1]
    last = result["records"][1]
    assert last["status"] == "STOPPED" and last["version"] == 1 and last["release"] == current != first
    history_page = await performance(v, path + "/performance")
    assert last["fill_order"] == history_page["rows"][0]["order_id"]
    expected = next(row for row in history_page["releases"] if row["release"] == current)
    numbers = facts(last)
    assert numbers["closed"] == 1 and numbers["fills"] == expected["fills"] == 2
    for key in ("fees", "realized_pnl"):
        assert numbers[key] == Decimal(expected[key])
    assert "small_sample" in result["findings"]
    async with v.app.state.db.session_factory.begin() as db:
        sale = await db.scalar(select(Entry).where(Entry.kind == "COPY_SELL"))
        sale.detail = {k: val for k, val in sale.detail.items() if k != "realized_pnl"}
    incomplete = await ask(v, "策略对比", compare_ids=ids)
    assert "incomplete_release" in incomplete["findings"]
    assert "realized_pnl" not in facts(incomplete["records"][0])
    assert facts(incomplete["records"][1])["fills"] == facts(result["records"][0])["fills"]


async def test_pair_must_be_different_local_owned_plans_from_this_round_or_return_nothing(venue):
    v = venue
    first = (await start(v)).split("/")[-1]
    other = await user(v.client)
    foreign = (await command(v, "/strategies", auth=other, **dca(quoted_at=NOW)))["id"]
    for rejected in (foreign, str(uuid4())):
        denied = await ask(v, "策略对比", compare_ids=[first, rejected])
        assert denied["findings"] == ["no_plans"] and not denied["records"] and not denied["facts"]
    await command(v, "/copies/" + first, operation="stop")
    await command(v, "/assets", operation="reset", expected_sequence=(await wallet(v))["sequence"], confirm="RESET")
    later = (await start(v)).split("/")[-1]
    ids = [first, later]
    denied = await ask(v, "比较我的策略", compare_ids=ids)
    assert denied["findings"] == ["no_plans"] and not denied["records"]
    assert [r["reference"] for r in (await ask(v, "策略对比"))["records"]] == [later]
    for fields in ({"compare_ids": []}, {"compare_ids": [later, later.upper()]}, {"compare_ids": [first]},
                   {"compare_ids": ids + [foreign]}, {"compare_ids": ids, "order_id": first},
                   {"compare_ids": ids, "plan_id": later}):
        response = await v.client.post(URL, headers=v.auth, json={"question": "策略对比", **fields})
        assert response.status_code == 422
    for question, reason in (("暂停策略并对比", "read_only"), ("比较OKX的策略", "paper_only"),
                             ("SMA 5/20", "clarify"), ("分析交易行为", "clarify")):
        data = await ask(v, question, compare_ids=ids)
        assert data["findings"] == [reason] and not data["records"] and not data["draft"]


async def test_default_comparison_is_bounded_and_explicit_pair_is_independent_of_page(venue):
    v = venue
    ids = []
    for _ in range(6):
        ids.append((await start(v)).split("/")[-1])
        v.clock.advance(2)
    result = await ask(v, "策略对比")
    assert "truncated" in result["findings"]
    assert [r["reference"] for r in result["records"]] == ids[:-6:-1]
    first = await ask(v, "策略对比", compare_ids=ids[:2])
    assert [r["reference"] for r in first["records"]] == ids[:2]
    assert "truncated" not in first["findings"]
    await tick(v)
    async with v.app.state.db.session_factory.begin() as db:
        row = await db.scalar(select(Entry).where(
            Entry.kind == "COPY_BUY", Entry.detail["copy_id"].astext == ids[0]))
        row.detail = {k: val for k, val in row.detail.items() if k != "strategy_release"}
    partial = await ask(v, "策略对比", compare_ids=ids[:2])
    assert "incomplete_release" in partial["findings"]
    missing, known = partial["records"]
    assert "fills" not in facts(missing) and "fill_order" not in missing and "release" not in missing
    assert facts(known)["fills"] == 1 and known["fill_order"].startswith("copy-")
    v.clock.now -= 2
    future = await ask(v, "策略对比", compare_ids=ids[:2])
    assert future["findings"] == ["clock_gap"] and not future["records"]


async def test_assistant_quota_covers_persistent_snapshot_after_disconnect(venue, monkeypatch):
    v = venue
    owner = UUID((await wallet(v))["user"]["id"])
    state = v.app.state
    pool = state.workspace_limits.compute
    entered, finish, complete = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def analyze(view, *args):
        assert await view.session.scalar(text("SHOW transaction_read_only")) == "on"
        entered.set()
        await finish.wait()
        assert await view.session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        complete.set()

    monkeypatch.setattr(records, "review_report", analyze)
    task = asyncio.create_task(ask(v, "分析交易行为"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert pool.usage(owner)["used"] == 1
        blocked = await v.client.post(URL, headers=v.auth, json={"question": "策略对比"})
        assert blocked.status_code == 429
    finally:
        finish.set()
        await state.exchange_assistant.drain()
    assert complete.is_set() and pool.usage(owner)["used"] == 0


async def test_corrupt_realization_links_the_exact_fill_instead_of_a_false_zero_or_a_prior_delta(venue):
    v = venue
    other = await user(v.client)
    await wallet(v)
    v.clock.advance(DAY)
    await submit(v, order(quoted_at=v.clock.now))
    sale = await submit(v, order(side="SELL", quoted_at=v.clock.now))
    original = (await report(v, "/review"))["summary"]
    async with v.app.state.db.session_factory.begin() as db:
        fill = await db.scalar(select(Entry).where(Entry.kind == "SELL"))
        sequence = fill.sequence
        fill.detail = {k: val for k, val in fill.detail.items() if k != "realized_pnl"}
    # The legacy fallback for one settlement is still safe.
    assert (await report(v, "/review"))["summary"] == original
    async with v.app.state.db.session_factory.begin() as db:
        fill = await db.scalar(select(Entry).where(Entry.kind == "SELL"))
        fill.detail = dict(fill.detail, realized_pnl="unreadable")
    for path in ("/review", "/review.csv"):
        denied = await v.client.get(BASE + path, headers=v.auth)
        assert denied.status_code == 409 and denied.json()["error"]["code"] == "evidence_gap"
    for question in ("复盘最近7天交易", "分析交易行为", "诊断我的账户"):
        data = await ask(v, question)
        assert "evidence_gap" in data["findings"] and not data["records"]
        assert not {"realized_pnl", "loss_streak", "win_rate", "pnl_change"} & facts(data).keys()
        bad = data["citations"][-1]
        assert bad["source"] == "orders" and bad["sequence"] == sequence and bad["reference"] == sale["id"]
        assert "unreadable" not in str(data)
    [receipt] = (await report(v, "/orders", order_id=sale["id"]))["items"]
    assert receipt["realized_pnl"] is None and receipt["entries"][0]["realized_pnl"] is None
    assert "evidence_gap" not in (await ask(v, "分析交易行为", auth=other))["findings"]
    assert "evidence_gap" not in (await ask(v, "分析 ETH 交易行为"))["findings"]
    v.clock.advance(DAY)
    for side in ("BUY", "SELL"):
        await submit(v, order(side=side, quoted_at=v.clock.now))
    current = await ask(v, "生成最近1天复盘报告")
    assert {"evidence_gap", "no_baseline"} <= set(current["findings"])
    assert facts(current)["closed"] == 1 and "pnl_change" not in facts(current)
    assert current["citations"][-1]["sequence"] == sequence


async def test_legacy_final_close_cannot_double_count_a_prior_partial_outside_the_window(venue):
    v = venue
    opened = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="0.02"))
    close = f"/{opened['id']}/close"
    await submit(v, manage(quantity="0.007"), close)
    v.clock.advance(2)
    await submit(v, manage(quoted_at=v.clock.now), close)
    assert (await report(v, "/review", start=v.clock.now))["summary"]["closed"] == 1
    async with v.app.state.db.session_factory.begin() as db:
        fill = await db.scalar(select(Entry).where(Entry.kind == "CLOSED"))
        fill.detail = {k: val for k, val in fill.detail.items() if k != "realized_pnl"}
    response = await v.client.get(BASE + "/review", headers=v.auth, params={"start": v.clock.now})
    assert response.status_code == 409
    data = await ask(v, "分析交易行为")
    assert data["citations"][-1]["reference"] == opened["id"]
    assert "realized_pnl" not in facts(data)
    [card] = (await report(v, "/orders", order_id=opened["id"]))["items"]
    assert card["realized_pnl"] is None and card["entries"][-1]["realized_pnl"] is None


async def test_missing_fee_is_not_zero_or_a_reliable_comparison(venue):
    v = venue
    # Ensure the account already existed at the start of the prior window.
    await wallet(v)
    v.clock.advance(DAY)
    for side in ("BUY", "SELL"):
        await submit(v, order(side=side, quoted_at=v.clock.now))
    async with v.app.state.db.session_factory.begin() as db:
        fill = await db.scalar(select(Entry).where(Entry.kind == "BUY"))
        fill.fee = None
    data = await ask(v, "分析最近7天交易行为")
    assert "fee_gap" in data["findings"]
    assert "fees" not in facts(data) and "fees" not in facts(data["records"][0])
    assert facts(data)["closed"] == 1
    reviewed = await report(v, "/review")
    assert reviewed["summary"]["fees"] is None and reviewed["daily"][-1]["fees"] is None
    assert reviewed["daily"][-2]["fees"] == "0"
    v.clock.advance(DAY)
    for side in ("BUY", "SELL"):
        await submit(v, order(side=side, quoted_at=v.clock.now))
    comparison = await ask(v, "生成最近1天复盘报告")
    assert "fee_gap" in comparison["findings"]
    assert "pnl_change" in facts(comparison) and "fees_change" not in facts(comparison)
    assert facts(comparison)["fees"] > 0
