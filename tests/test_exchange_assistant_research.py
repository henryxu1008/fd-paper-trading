"""Grounded answers from synthetic observations and disposable local owner records."""

from copy import deepcopy
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import assistant_intent, assistant_research, market
from fd_paper_trading.paper_exchange.catalogue import PAIRS
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry
from fd_paper_trading.strategy.indicators import rsi, sma
from test_exchange_assistant import ask, facts
from test_exchange_order_performance import statements
from test_exchange_review import report
from test_exchange_strategy_performance import performance, tick
from test_exchange_strategy_versions import candidate, history, shadow, start, switch
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


@pytest.mark.parametrize(("intent", "prompts"), [
    ("market", ["解读当前行情和短线趋势", "BTC 近20分鐘走勢", "Explain the current market and short-term trend",
                "現在の市況と短期トレンドを解説"]),
    ("portfolio", ["分析我的持仓风险和集中度", "持倉集中度", "Assess my portfolio concentration and risk",
                   "保有ポジションのリスクと集中度を分析"]),
    ("review", ["复盘最近 7 天交易，查看分品种损益归因", "損益拆解",
                "Show my P&L breakdown by market over the last 7 days", "直近7日間の損益の内訳を確認"]),
    ("explain", ["策略近期表现", "策略決策", "strategy decisions", "戦略の判断"]),
])
def test_research_phrases_resolve_offline(intent, prompts):
    for text in prompts:
        assert assistant_intent._offline(text) == intent


async def test_market_returns_only_the_last_21_closed_bars_in_one_local_frame(venue, monkeypatch):
    v = venue
    symbol = "ETHUSDT"
    snapshot = deepcopy(market.snapshot(NOW, PAIRS[symbol], "1m", 240))
    feed = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(v.app.state.exchange_feed, "market", feed)
    answer = await ask(v, "分析 ETH 短线趋势")
    feed.assert_awaited_once_with(NOW, symbol, "1m", 240)
    trend = answer["research"]["trend"]
    end = NOW - NOW % 60
    assert trend["start"] == end - 1200 and trend["end"] == end
    bars = snapshot["detail"]["candles"]
    assert bars[-1]["time"] == end and trend["closes"] == [row["close"] for row in bars[-22:-1]]
    prices = list(map(float, trend["closes"]))
    assert trend["sma5"] == round(sma(prices, 5), 8)
    assert trend["sma20"] == round(sma(prices, 20), 8)
    assert trend["rsi14"] == round(rsi(prices), 2)
    assert float(trend["change_pct"]) == pytest.approx(100 * (prices[-1] / prices[0] - 1), abs=1e-6)
    bars[-1]["close"] = "9999999"
    bars.append({"time": end + 60, "close": "77777777"})
    assert (await ask(v, "short-term trend ETH"))["research"]["trend"] == trend
    bars.pop(-4)
    gap = await ask(v, "解读 ETH 当前行情")
    assert gap["research"]["trend"] is None and facts(gap)["price"] > 0
    assert gap["draft"] is None and gap["citations"][0]["at"] == NOW
    wrong_period = await ask(v, "ETH 近5分钟短线趋势")
    assert wrong_period["findings"] == ["trend_period"] and not wrong_period["research"]
    row = next(q for q in snapshot["markets"] if q["symbol"] == symbol)
    row["price"] = "NaN"
    malformed = await ask(v, "ETH 近20分钟走势")
    assert malformed["findings"] == ["unavailable"] and not malformed["research"]
    row["observed_at"] = NOW + 1
    assert not (await ask(v, "ETH 近20分钟走势"))["citations"]
    snapshot["markets"] = []
    empty = await ask(v, "ETH 近20分钟走势")
    assert empty["findings"] == ["unavailable"] and not empty["research"]


def test_duplicate_mixed_or_damaged_evidence_is_not_a_price_signal():
    frame = deepcopy(market.snapshot(NOW, PAIRS["BTCUSDT"], "1m", 22))
    row = next(q for q in frame["markets"] if q["symbol"] == "BTCUSDT")
    bars = frame["detail"]["candles"]
    for b in bars:
        b["close"] = "42"
    baseline = assistant_research.trend(frame, row)
    assert baseline["direction"] == "flat" and baseline["rsi14"] is None
    for index, b in enumerate(bars):
        b["close"] = str(1 + index)
    assert assistant_research.trend(frame, row)["direction"] == "rising"
    for index, b in enumerate(bars):
        b["close"] = str(100 - index)
    assert assistant_research.trend(frame, row)["direction"] == "falling"
    assert assistant_research.trend(frame, dict(row, symbol="ETHUSDT")) is None
    assert assistant_research.trend(frame, dict(row, observed_at=NOW - 60)) is None
    bars.insert(2, bars[2])
    assert assistant_research.trend(frame, row) is None
    bars.pop(2)
    for bad in ("NaN", "Infinity", "-2", "0", "1e-50", "invalid", None):
        bars[1]["close"] = bad
        assert assistant_research.trend(frame, row) is None


async def test_concentration_reconciles_both_scenarios_and_does_not_trade(venue):
    v = venue
    other = await user(v.client)
    await submit(v, order())
    await submit(v, order(symbol="ETHUSDT"))
    before = await wallet(v)
    answer = await ask(v, "持仓集中度")
    scope = answer["research"]["exposure"]
    assert scope["at"] == NOW and scope["sequence"] == before["sequence"]
    assert [r["symbol"] for r in scope["rows"]] == ["BTCUSDT", "ETHUSDT"]
    assert sum(Decimal(row["share"]) for row in scope["rows"]) == 100
    for key, shock in (("down", "-5"), ("up", "5")):
        stress = (await v.client.post(BASE + "/stress", headers=v.auth, json={"shock_pct": shock})).json()
        assert stress["gross"] == scope["gross"]
        assert {r["symbol"]: r[key] for r in scope["rows"]} == {r["symbol"]: r["change"] for r in stress["rows"]}
        stress["rows"][0]["fresh"] = False
        assert assistant_research.exposure(stress, stress) is None
    assert not (await ask(v, "持仓诊断", auth=other))["research"]
    assert not (await ask(v, "持仓诊断并下单"))["research"]
    assert not (await ask(v, "查看 OKX 持仓诊断"))["research"]
    assert await wallet(v) == before


async def test_single_ledger_projection_reconciles_review_by_symbol_reset_and_owner(venue):
    v = venue
    other = await user(v.client)
    for side in ("BUY", "SELL"):
        await submit(v, order(symbol="SOLUSDT", side=side, quantity="1"))
        await submit(v, order(symbol="SOLUSDT", side=side, quantity="1"), auth=other)
    await command(v, "/assets", operation="reset", expected_sequence=(await wallet(v))["sequence"], confirm="RESET")
    for side in ("BUY", "SELL"):
        await submit(v, order(side=side))
        await submit(v, order(symbol="ETHUSDT", side=side))
    await submit(v, order(symbol="SOLUSDT", quantity="1"))
    before = await wallet(v)
    with statements(v) as queries:
        result = await ask(v, "最近7天盈亏归因")
    grouped = [q.lower() for q in queries if "exchange_entries" in q and "group by" in q.lower()]
    assert len(grouped) == 1 and "grouping sets" in grouped[0]
    scope = result["research"]["attribution"]
    assert scope["at"] == scope["start"] == NOW
    rows = scope["rows"]
    assert [row["symbol"] for row in rows] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert rows[2]["realized_pnl"] is None and rows[2]["closed"] == 0
    for row in rows:
        source = await report(v, "/review", symbol=row["symbol"])
        assert "instruments" not in source
        summary = source["summary"]
        for key in ("fills", "fees", "closed"):
            assert row[key] == summary[key]
        if row["closed"]:
            assert row["realized_pnl"] == summary["realized_pnl"]
    assert sum(Decimal(row["realized_pnl"]) for row in rows if row["closed"]) == facts(result)["realized_pnl"]
    assert (await ask(v, "生成最近7天复盘报告"))["research"]["attribution"] == scope
    assert (await ask(v, "诊断我的账户最近7天"))["research"]["attribution"] == scope
    assert (await ask(v, "P&L breakdown ETH"))["research"]["attribution"]["rows"] == [rows[1]]
    assert (await ask(v, "SOL 损益拆解"))["research"]["attribution"] is None
    assert (await ask(v, "P&L breakdown", auth=other))["research"]["attribution"]["rows"][0]["symbol"] == "SOLUSDT"
    assert await wallet(v) == before
    async with v.app.state.db.session_factory.begin() as db:
        sale = await db.scalar(select(Entry).where(Entry.kind == "SELL").order_by(Entry.sequence.desc()))
        sale.fee = None
    partial = await ask(v, "损益拆解")
    assert "fee_gap" in partial["findings"]
    assert partial["research"]["attribution"]["rows"][1]["fees"] is None
    assert partial["research"]["attribution"]["rows"][0]["fees"] == rows[0]["fees"]


async def test_explanation_only_links_current_funded_decisions_and_verified_receipts(venue):
    v = venue
    path = await start(v)
    pid = path.split("/")[-1]
    await candidate(v, path)
    await shadow(v, path)
    await tick(v)
    await switch(v, path)
    await tick(v)
    await switch(v, path, 1, "rollback")
    release = (await history(v, path))["release"]
    await tick(v)
    await command(v, "/copies/" + pid, operation="stop")
    expected = await performance(v, path + "/performance")
    async with v.app.state.db.session_factory.begin() as db:
        plan = await db.get(CopyPlan, UUID(pid))
        recent = plan.diagnostics[0]
        plan.diagnostics = [
            dict(recent, lane="shadow", reason="hidden-shadow"),
            dict(recent, release=pid, reason="hidden-old"),
            dict(recent, at=v.clock.now + 1, reason="hidden-future"),
            dict(recent, release=str(uuid4()), reason="hidden-unrelated"), *plan.diagnostics,
        ]
    before = await wallet(v)
    answer = await ask(v, "解释我的策略", plan_id=pid)
    [record] = answer["records"]
    assert record["release"] == release != pid
    assert record["fill_order"] == expected["rows"][0]["order_id"]
    assert facts(record)["fills"] == 2 and facts(record)["closed"] == 1
    totals = next(row for row in expected["releases"] if row["release"] == release)
    for key in ("realized_pnl", "fees"):
        assert facts(record)[key] == Decimal(totals[key])
    reasons = [event["reason"] for event in record["decisions"]]
    assert reasons[0] == record["reason"] and "ROLLBACK" in reasons and "START" not in reasons
    assert "hidden" not in str(answer) and not answer["draft"]
    assert all(event["lane"] == "paper" and event["version"] == 1 for event in record["decisions"])
    filled = next(e for e in record["decisions"] if e["reason"] == "SIGNAL")
    assert filled["bar_end"] <= filled["sample"] <= filled["at"]
    assert filled["status"] == "filled" and filled["side"] == "BUY"
    assert (await ask(v, "strategy decisions", plan_id=pid))["records"] == [record]
    assert await wallet(v) == before
