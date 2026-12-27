"""Offline and opt-in local model paths against a disposable venue."""

import asyncio
import json
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text as sql

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange import assistant_intent as nlp
from fd_paper_trading.paper_exchange import assistant_records as records
from fd_paper_trading.paper_exchange.assistant import _window
from fd_paper_trading.paper_exchange.assistant_draft import draft
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry, Wallet
from fd_paper_trading.paper_exchange.strategies import validate
from test_exchange_security import SEC, api_token
from test_exchange_strategies import dca
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet

URL = BASE + "/assistant"


async def ask(v, question, *, auth=None, **fields):
    response = await v.client.post(URL, json={"question": question, **fields}, headers=auth or v.auth)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def facts(report):
    return {item["key"]: Decimal(item["value"]) for item in report["facts"]}


@pytest.mark.parametrize(("text", "intent"), [
    ("解读当前行情", "market"), ("分析我的持仓风险", "portfolio"), ("复盘最近7天的交易", "review"),
    ("為 ETH 生成雙均線策略 5/20，預算1000 USDT", "strategy"), ("目前的持倉風險", "portfolio"),
    ("Review my trades over the last 7 days", "review"), ("Analyze my portfolio", "portfolio"),
    ("Draft an SMA 5/20 strategy with a 1,000 USDT budget", "strategy"),
    ("直近7日間の取引を振り返る", "review"), ("保有ポジションのリスク", "portfolio"),
    ("複盤最近 7 天交易", "review"), ("解讀當前行情", "market"),
    ("予算1000 USDTで移動平均線 5/20 の戦略を作成", "strategy"),
    ("hello", "unknown"), ("what is my password?", "unknown"), ("立即买入", "unknown"),
    ("查询最近 7 天交易订单", "orders"), ("查詢訂單", "orders"), ("分析订单异常", "anomalies"),
    ("Show my orders for the last 7 days", "orders"), ("直近7日間の注文を表示", "orders"),
    ("解释我的策略", "explain"), ("Explain my strategy", "explain"), ("私の戦略を解説", "explain"),
    ("分析最近 7 天交易异常", "anomalies"), ("Analyze trading anomalies over the last 7 days", "anomalies"),
    ("直近7日間の取引異常を分析", "anomalies"), ("生成最近 7 天复盘报告", "report"),
    ("Generate a 7 day trading report", "report"), ("直近7日間の取引レポート", "report"),
    ("复盘最近 7 天 BTC 交易", "review"), ("分析 BTC 最近 7 天交易异常", "anomalies"),
    ("查询最近 7 天 ETHUSDT 交易订单", "orders"), ("生成 ETH 最近 7 天复盘报告", "report"),
    ("请解释我的 DCA 策略", "explain"), ("我的交易有什么异常吗", "anomalies"),
    ("解释我的布林带策略", "explain"), ("解释我的 MACD 策略", "explain"), ("我的订单异常分析", "anomalies"),
])
def test_multilingual_local_retrieval(text, intent):
    assert nlp._offline(nlp.normalize(text)) == intent


def test_utc_windows_exclude_future_and_unrecognized_periods():
    monday = NOW - NOW % DAY
    for text in ("本周", "今日", "this week"):
        assert _window(text, NOW) == (monday, NOW + 1)
    assert _window("昨日", NOW) == (monday - DAY, monday)
    assert _window("上周订单", NOW) == (monday - 7 * DAY, monday)
    assert _window("交易周报", NOW) == _window("weekly report", NOW) == (monday - 6 * DAY, NOW + 1)
    assert _window("上月", 1709251200) == (1706745600, 1709251200)  # February 2024
    assert _window("366 days", NOW) == (monday - 365 * DAY, NOW + 1)
    for text in ("-10 天", "7-30 days", "48 hours", "0日", "1.5天", "367 天", "昨天和今天的交易", "昨天 7 天"):
        assert _window(text, NOW) is None


@pytest.mark.parametrize("text", [
    "SMA 60/5", "SMA 2/61", "SMA 1.5/20", "SMA 5/20/30", "SMA 5/20 500", "SMA 5/20 1e3 USDT",
    "SMA 5/20 budget -10", "SMA 5/20 0 USDT", "SMA 5/20 9 USDT", "SMA 5/20 1000000000 USDT",
    "SMA 5/20 1000 USDT 2000 USDT", "SMA 5/20 quantity 0.0000001", "SMA 5/20 qty 2",
    "SMA 5/20 快线3", "SMA 5/20 30%", "SMA -3/10", "SMA 5/20 1000.0000001 USDT",
    "SMA 5/20 budget NaN", "SMA 5/20 预算1万", "SMA 5/20 budget 1k", "SMA 5/20 quantity NaN",
    "SMA 5/20 预算 100 BTC", "SMA 5/20 budget 200 USDC", "SMA 5/20 预算 300元",
    "SMA 5/20 budget 100 eth", "SMA 5/20 100 USDTxyz",
    "SMA 5/20 budget 1000 JPY", "SMA 5/20 quantity 0.01 USDT",
])
def test_bad_or_ambiguous_numbers_never_default(text):
    with pytest.raises(ValueError):
        draft(text, "BTCUSDT", "sma_cross", Decimal("50000"))


@pytest.mark.parametrize(("text", "template", "expected"), [
    ("SMA 5/20, quantity 0.01, budget 2000", "sma_cross", {"fast": 5, "slow": 20, "quantity": .01}),
    ("RSI 14/25/75", "rsi_reversion", {"oversold": 25, "overbought": 75}),
    ("布林带 18/2.5", "bollinger_breakout", {"period": 18, "std_mult": 2.5}),
    ("MACD 10/25/8", "macd_cross", {"fast": 10, "slow": 25, "signal": 8}),
    ("DCA every 3 bars", "dca", {"interval_bars": 3}),
])
def test_only_validated_catalog_parameters(text, template, expected):
    intent, cost = draft(text, "BTCUSDT", template, Decimal("50000"))
    assert validate(intent).params == intent["params"]
    assert expected.items() <= intent["params"].items()
    assert 1 < cost <= Decimal(intent["budget"])


async def test_interactive_only_and_no_request_can_enroll_trade_or_save_a_plan(venue):
    v = venue
    body = {"question": "BTC DCA"}
    for headers, status in [({}, 401), (await api_token(v, v.auth), 403)]:
        assert (await v.client.get(URL, headers=headers)).status_code == status
        assert (await v.client.post(URL, headers=headers, json=body)).status_code == status
    for extra in ({"user_id": "elsewhere"}, {"execute": True}, {"use_model": 1},
                  {"question": "   "}, {"question": "a" * 501}):
        assert (await v.client.post(URL, headers=v.auth, json={**body, **extra})).status_code == 422

    async def counts():
        async with v.app.state.db.session_factory() as db:
            return [await db.scalar(select(func.count()).select_from(table)) for table in (Wallet, Entry, CopyPlan)]

    before = await counts()
    assert (await ask(v, "分析我的持仓风险"))["findings"] == ["empty"]
    assert (await ask(v, "review"))["findings"] == ["idle"]
    report = await ask(v, "为 ETH 生成双均线 5/20 策略，预算 1000 USDT", symbol="BTCUSDT")
    assert report["engine"] == "local" and report["source"] == "local_synthetic" and report["at"] == NOW
    assert [item["source"] for item in report["citations"]] == ["market", "strategies"]
    assert report["draft"]["template"] == "sma_cross" and report["draft"]["symbol"] == "ETHUSDT"
    assert report["draft"]["params"]["fast"] == 5 and report["draft"]["params"]["slow"] == 20
    assert report["draft"]["budget"] == "1000"
    explicit = await ask(v, "为 ETH 生成双均线 5/20 策略，预算 1000 USDT，每次买入 0.001")
    assert explicit["draft"]["params"]["quantity"] == .001
    check = await v.client.post(BASE + "/strategies/backtest", headers=v.auth, json=report["draft"])
    assert check.status_code == 200, check.text
    assert await counts() == before


async def test_review_and_stress_use_only_the_signed_in_account(venue):
    v = venue
    stranger = await user(v.client)
    await submit(v, order())
    initial = await wallet(v)
    report = await ask(v, "分析我的持仓风险")
    assert report["findings"] == ["exposed"]
    assert facts(report)["equity"] == Decimal(initial["equity"])
    stress = await v.client.post(BASE + "/stress", headers=v.auth, json={"shock_pct": "-5"})
    assert facts(report)["shock"] == Decimal(stress.json()["change"]) < 0
    assert (await ask(v, "分析我的持仓风险", auth=stranger))["findings"] == ["empty"]
    assert await wallet(v) == initial
    await submit(v, order(side="SELL"))
    review = await ask(v, "Review my trades over the last 7 days")
    assert facts(review)["fills"] == 2 and facts(review)["closed"] == 1
    assert "small_sample" in review["findings"]
    assert review["citations"][0]["start"] == (NOW // DAY - 6) * DAY
    assert facts(await ask(v, "复盘最近7天 ETH 交易"))["fills"] == 0
    assert facts(await ask(v, "复盘最近7天交易", auth=stranger))["fills"] == 0


async def test_quotes_and_ambiguous_questions(venue, monkeypatch):
    v = venue
    report = await ask(v, "解读比特币的走势", symbol="ETHUSDT")
    assert report["symbol"] == "BTCUSDT" and facts(report)["price"] > 0
    assert report["citations"][0]["at"] == NOW
    for query, issue in (("涨跌情况 BTC ETH", "unsupported"), ("ABCUSDT price", "unsupported"),
                         ("AAPL SMA 5/20", "unsupported"), ("MACD SMA 策略", "clarify"),
                         ("双均线 5/20 预算 -100", "invalid"), ("复盘 999 天", "clarify"),
                         ("生成 Python 策略", "clarify"), ("hello", "clarify")):
        data = await ask(v, query)
        assert data["draft"] is None and data["findings"] == [issue], (query, data)


async def test_stale_marks_are_cited_but_never_used_for_strategy_sizing(venue, monkeypatch):
    v = venue
    row = {"symbol": "BTCUSDT", "source": "binance_spot", "observed_at": NOW - 600,
           "quality": "stale", "open": False, "price": "123.45"}
    fake = AsyncMock(return_value={"markets": [row], "time": NOW})
    monkeypatch.setattr(v.app.state.exchange_feed, "market", fake)
    stale = await ask(v, "BTC RSI strategy")
    assert stale["findings"] == ["stale"] and stale["draft"] is None
    assert stale["citations"][0]["at"] == NOW - 600
    row.update(price="0", observed_at=0)
    assert (await ask(v, "BTC price"))["findings"] == ["unavailable"]


async def test_opt_in_loopback_classification_never_sees_account_data_or_controls_values(venue, monkeypatch):
    v = venue
    who = (await wallet(v))["user"]
    monkeypatch.setenv("PAPER_ASSISTANT_MODEL", "test:local")
    v.app.state.exchange_assistant = nlp.Assistant(v.app.state.telemetry)
    assert (await v.client.get(URL, headers=v.auth)).json() == {"model_available": True}
    outgoing = []
    choice = {"intent": "strategy"}

    async def infer(client, path, payload):
        outgoing.append((path, payload))
        assert str(client.base_url) == "http://127.0.0.1:11434"
        assert not client.trust_env and not client.follow_redirects
        if path == "/api/show":
            return httpx.Response(200, request=httpx.Request("POST", path), json={"model_info": {"ok": True}})
        assert path == "/api/chat"
        assert payload["format"]["additionalProperties"] is False and "tools" not in payload
        return httpx.Response(200, request=httpx.Request("POST", path), json={
            "message": {"content": json.dumps(choice)},
        })

    real = httpx.AsyncClient.post

    async def post(client, *args, **kwargs):
        if client is v.client:
            return await real(client, *args, **kwargs)
        return await infer(client, args[0], kwargs["json"])

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert (await ask(v, "持仓"))["engine"] == "local"
    assert not outgoing
    result = await ask(v, "SMA 5/20 350 USDT", use_model=True)
    assert result["engine"] == "ollama" and result["draft"]["budget"] == "350"
    assert all(secret not in json.dumps(outgoing) for secret in (who["id"], who["email"], v.auth["Authorization"]))
    choice["budget"] = "1"
    result = await ask(v, "SMA 5/20 350 USDT", use_model=True)
    assert result["engine"] == "fallback" and result["draft"]["budget"] == "350"


async def test_cloud_models_refused_and_timeouts_degrade_offline(monkeypatch):
    for model in ("model:cloud", "http://example.com", "example.com/model", ""):
        monkeypatch.setenv("PAPER_ASSISTANT_MODEL", model)
        assert not nlp.Assistant(None).model
    monkeypatch.setenv("PAPER_ASSISTANT_MODEL", "model:local")
    assistant = nlp.Assistant(None)
    _classify = nlp._classify
    monkeypatch.setattr(nlp, "_classify", AsyncMock(side_effect=TimeoutError()))
    assert await assistant.classify("持仓", True) == ("portfolio", "fallback")
    show = AsyncMock(return_value=httpx.Response(200, request=httpx.Request("POST", "/api/show"), json={
        "remote_host": "example.com", "model_info": {"ok": True},
    }))
    monkeypatch.setattr(httpx.AsyncClient, "post", show)
    with pytest.raises(ValueError):
        await _classify("model:local", "持仓")
    show.assert_awaited_once_with("/api/show", json={"model": "model:local"})


async def test_block_concurrent_requests_and_recheck_login_after_inference(venue, monkeypatch):
    v = venue
    started, release = asyncio.Event(), asyncio.Event()

    async def pause(*args):
        started.set()
        await release.wait()
        return "portfolio", "local"

    monkeypatch.setattr(v.app.state.exchange_assistant, "classify", pause)
    request = dict(headers=v.auth, json={"question": "持仓"})
    task = asyncio.create_task(v.client.post(URL, **request))
    try:
        await asyncio.wait_for(started.wait(), 4)
        assert (await v.client.post(URL, **request)).status_code == 429
        assert (await v.client.post(SEC + "/logout", headers=v.auth)).status_code == 204
    finally:
        release.set()
    assert (await task).status_code == 401


async def test_order_cards_use_owner_local_ledger_and_read_only_transaction(venue, monkeypatch):
    v = venue
    other = await user(v.client)
    mine = await submit(v, order(limit_price="20000"))
    theirs = await submit(v, order(), auth=other)
    before = await wallet(v)
    load = records.order_evidence.load

    async def observe(view, rows):
        assert not hasattr(view, "command") and not hasattr(view, "_lock")
        assert await view.session.scalar(sql("SHOW transaction_read_only")) == "on"
        assert await view.session.scalar(sql("SHOW transaction_isolation")) == "repeatable read"
        return await load(view, rows)

    monkeypatch.setattr(records.order_evidence, "load", observe)
    monkeypatch.setattr(v.app.state.exchange_feed, "market", AsyncMock(side_effect=AssertionError))
    response = await ask(v, "查询最近 7 天交易订单")
    assert response["owner_id"] == before["user"]["id"] and response["draft"] is None
    assert response["citations"][0]["source"] == "orders"
    [row] = response["records"]
    assert row["reference"] == mine["id"] and row["reason"] == "pending" and row["at"] == NOW
    assert row["kind"] == "order" and facts(row)["filled"] == 0 and "price" not in facts(row)
    assert theirs["id"] not in json.dumps(response) and "request_id" not in json.dumps(response)
    for key in (theirs["id"], str(uuid4())):
        missing = await ask(v, "Show my order", order_id=key)
        assert missing["findings"] == ["no_orders"] and not missing["records"]
    assert not (await ask(v, "查询 ETH 订单", order_id=mine["id"]))["records"]
    assert await wallet(v) == before
    v.clock.advance(40 * DAY)
    assert not (await ask(v, "查询订单"))["records"]
    assert (await ask(v, "查询订单", order_id=mine["id"]))["records"] == [row]


async def test_partial_order_keeps_one_parent_and_its_anomaly_evidence_after_cancel(venue):
    v = venue
    market = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()
    ask_level = market["detail"]["book"]["asks"][0]
    size = Decimal(str(ask_level["quantity"])) + Decimal("0.01")
    child = await submit(v, order(quantity=str(size), limit_price=ask_level["price"]))
    parent = child["execution"]["parent_id"]
    await command(v, f"/orders/{parent}/cancel")
    answer = await ask(v, "分析订单异常", order_id=parent)
    assert facts(answer)["sampled"] == facts(answer)["flagged"] == 1
    [record] = answer["records"]
    assert record["reference"] == parent and record["reason"] == "partial"
    assert record["status"] == "CANCELLED" and facts(record)["quantity"] == size
    assert facts(record)["filled"] == size - Decimal("0.01")
    assert 0 < facts(record)["fill_pct"] < 100
    assert (await ask(v, "查询订单", order_id=child["id"]))["records"] == [record]
    stranger = await user(v.client)
    assert not (await ask(v, "查询订单", order_id=child["id"], auth=stranger))["records"]


@pytest.mark.parametrize("side, price, arrival, reason", [
    ("BUY", "100.1", "100", "adverse"), ("SELL", "99.9", "100", "adverse"),
    ("SELL", "100.1", "100", "settled"), ("BUY", "100.099", "100", "settled"),
    ("BUY", "100.1", None, "missing_price"),
])
def test_signed_anomaly_threshold_never_invents_a_missing_benchmark(side, price, arrival, reason):
    order_row = dict(id=str(uuid4()), created_at=NOW, updated_at=NOW, symbol="BTCUSDT", side=side, product="spot",
                     quantity="1", filled="1", price=price, fee="0.01", realized_pnl=None, status="FILLED",
                     entries=[dict(kind=side, time=NOW, arrival_price=arrival)])
    card, gap = records._order_record(records.order_evidence.Evidence(local=order_row))
    assert card["reason"] == reason and gap == (arrival is None)
    assert ("slippage_bps" in facts(card)) == (arrival is not None)


async def test_filter_limits_and_exact_reference_never_fall_back(venue):
    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    ids = [(await submit(v, order(limit_price="20000", quantity="0.001")))["id"] for _ in range(31)]
    answer = await ask(v, "Analyze order anomalies")
    assert set(answer["findings"]) == {"truncated", "no_fills"}
    assert facts(answer) == {"sampled": 30, "flagged": 0}
    assert [r["reference"] for r in answer["records"]] == ids[:-6:-1]
    assert (await ask(v, "查询订单", order_id=ids[0]))["records"][0]["reference"] == ids[0]
    for fields in ({"order_id": ids[0], "plan_id": str(uuid4())}, {"order_id": "live-1"}, {"plan_id": "bad"}):
        response = await v.client.post(URL, headers=v.auth, json=dict(question="查询订单", **fields))
        assert response.status_code == 422
    for query in ("解释我的策略", "查询最近7天交易订单", "生成 DCA 策略"):
        answer = await ask(v, query, order_id=ids[0])
        assert answer["findings"] == ["clarify"] and not answer["records"] and not answer["draft"]


async def test_plan_records_only_show_the_funded_release_and_refer_to_copy_fills(venue):
    v = venue
    other = await user(v.client)
    pid = (await command(v, "/strategies", **dca(quoted_at=NOW)))["id"]
    assert (await ask(v, "解释我的策略", plan_id=pid, auth=other))["findings"] == ["no_plans"]
    started = await ask(v, "解释我的策略", plan_id=pid)
    [row] = started["records"]
    assert row["reason"] == "START" and row["template"] == "dca"
    assert row["params"] == dca()["params"] and row["version"] == 1
    assert row["reference"] == pid and facts(row)["budget"] == 1000
    assert (await ask(v, "我的策略为什么没有买入", plan_id=pid))["records"] == [row]
    assert (await ask(v, "解释我的 MACD 策略", plan_id=pid))["findings"] == ["no_plans"]
    assert (await ask(v, "解释我的 MACD 和 DCA 策略"))["findings"] == ["clarify"]
    v.clock.now = (NOW // STEP + 1) * STEP
    await v.app.state.exchange_sweeper.sweep()
    [executed] = (await ask(v, "Explain my DCA strategy"))["records"]
    assert executed["reason"] == "SIGNAL" and facts(executed)["signal"] == Decimal("0.001")
    [copy] = (await ask(v, "查询订单"))["records"]
    assert copy["reference"].startswith("copy-") and copy["benchmark"] == "signal_close"
    assert (await ask(v, "查询订单", order_id=copy["reference"]))["records"] == [copy]
    async with v.app.state.db.session_factory() as db:
        plan = await db.get(CopyPlan, UUID(pid))
        event = plan.diagnostics[0]
        plan.diagnostics = [dict(event, lane="shadow", reason="shadow-private"),
                            dict(event, release=str(uuid4()), reason="earlier-private")]
        await db.commit()
    missing = await ask(v, "解释我的策略")
    assert missing["findings"] == ["no_evidence"] and missing["records"][0]["reason"] == "no_evidence"
    assert "private" not in json.dumps(missing) and "signal" not in facts(missing["records"][0])


async def test_same_tick_reset_excludes_old_closed_orders_and_stopped_plans(venue):
    v = venue
    pid = (await command(v, "/strategies", **dca(quoted_at=NOW)))["id"]
    await command(v, f"/copies/{pid}", operation="stop")
    old = await submit(v, order())
    await submit(v, order(side="SELL"))
    assert (await ask(v, "解释我的策略", plan_id=pid))["records"][0]["status"] == "STOPPED"
    await command(v, "/assets", operation="reset", expected_sequence=(await wallet(v))["sequence"], confirm="RESET")
    new = await submit(v, order())
    assert not (await ask(v, "查询订单", order_id=old["id"]))["records"]
    assert not (await ask(v, "解释我的策略", plan_id=pid))["records"]
    snapshot = await ask(v, "查询订单")
    assert [r["reference"] for r in snapshot["records"]] == [new["id"]]
    assert snapshot["findings"] == ["reset_window"]
    report = await ask(v, "生成复盘报告")
    assert facts(report)["fills"] == 1 and "no_baseline" in report["findings"]
    assert "pnl_change" not in facts(report)


async def test_report_uses_equal_utc_cutoffs_with_a_real_prior_account(venue):
    v = venue
    await wallet(v)
    v.clock.advance(DAY)
    for side in ("BUY", "SELL"):
        await submit(v, order(quoted_at=v.clock.now, side=side))
    baseline = await ask(v, "复盘今天交易")
    v.clock.advance(60)
    for side in ("BUY", "SELL"):
        await submit(v, order(quoted_at=v.clock.now, side=side))
    v.clock.advance(DAY - 60)
    for side in ("BUY", "SELL"):
        await submit(v, order(quoted_at=v.clock.now, side=side, quantity="0.005"))
    report = await ask(v, "生成最近1天复盘报告")
    assert report["intent"] == "report"
    current, previous = report["citations"]
    assert current["start"] - previous["start"] == current["at"] - previous["at"] == DAY
    numbers = facts(report)
    assert numbers["prior_pnl"] == facts(baseline)["realized_pnl"]
    assert numbers["pnl_change"] == numbers["realized_pnl"] - numbers["prior_pnl"]
    assert numbers["fees_change"] == numbers["fees"] - facts(baseline)["fees"]
    assert numbers["active_days"] == numbers["closed"] == 1
    assert facts(report["records"][0])["fills"] == numbers["fills"] == 2


async def test_model_cannot_override_execution_or_external_scope(venue, monkeypatch):
    v = venue
    before = await wallet(v)
    monkeypatch.setattr(v.app.state.exchange_assistant, "classify", AsyncMock(return_value=("strategy", "ollama")))
    for question, finding in (("立即买入 BTC DCA", "read_only"), ("分析 OKX Demo 订单", "paper_only"),
                              ("分析OKX的BTC订单异常", "paper_only"), ("查询demo订单", "paper_only"),
                              ("分析币安订单", "paper_only"), ("生成定投草案每次买入1并立即买入", "read_only"),
                              ("Place an order with SMA", "read_only"), ("查询实盘交易", "paper_only")):
        answer = await ask(v, question, use_model=True)
        assert answer["findings"] == [finding] and answer["draft"] is None
        assert not answer["facts"] and not answer["records"]
    assert await wallet(v) == before
