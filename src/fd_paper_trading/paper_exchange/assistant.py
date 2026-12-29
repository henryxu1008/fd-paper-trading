"""Ground the intent in read-only venue projections, never free-form model output."""

import math
import re
from datetime import UTC, datetime
from decimal import Decimal

from ..errors import APIError
from . import assistant_records as records, assistant_research as research, strategy_parameters, stress, valuation
from .assistant_draft import draft, template_of, templates_in
from .assistant_intent import symbols
from .assistant_records import cite as _cite, fact as _fact
from .catalogue import DAY, PAIRS
from .models import Wallet


async def _market(answer, feed, text):
    symbol, now = answer["symbol"], answer["at"]
    # One coalesced local tape frame supplies both mark and candles. No
    # history fetch or public backfill is performed for an incomplete window.
    snapshot = await feed.market(now, symbol if answer["intent"] == "market" else None, "1m", 240)
    row = next((item for item in snapshot["markets"] if item.get("symbol") == symbol), {})
    citations, facts, findings = answer["citations"], answer["facts"], answer["findings"]
    observed = row.get("observed_at")
    if type(observed) is not int or not 0 < observed <= snapshot["time"] <= now:
        findings.append("unavailable")
        return
    price = research.price(row.get("price"))
    citations.append(_cite("market", observed, provider=row.get("source", answer["source"])))
    if price is None:
        findings.append("unavailable")
        return
    facts.append(_fact("price", price, PAIRS[symbol].quote))
    if not row.get("open") or row.get("quality") != "ok":
        findings.append("stale")
        return
    if answer["intent"] == "strategy":
        template = template_of(text)
        citations.append(_cite("strategies", now))
        if not template:
            findings.append("clarify")
            return
        try:
            answer["draft"], cost = draft(text, symbol, template, price)
        except ValueError:
            findings.append("invalid")
            return
        findings.append("draft")
        facts.append(_fact("order_cost", cost, "USDT"))
        return
    answer["research"]["trend"] = research.trend(snapshot, row)
    ask, bid, high, low = (research.price(row.get(k)) for k in ("ask", "bid", "high", "low"))
    change = row.get("change_pct")
    if type(change) in (float, int) and math.isfinite(change):
        facts.append(_fact("change_pct", change, "%"))
        findings.append("up" if change > 0 else "down" if change < 0 else "flat")
    if ask and bid and ask >= bid:
        facts.append(_fact("spread_pct", round((ask - bid) * 100 / price, 4), "%"))
    if high and low and high >= price >= low:
        facts.append(_fact("range_pct", round((high - low) * 100 / low, 3), "%"))
        if high > low and (high - price) * 10 <= high - low:
            findings.append("near_high")
        elif high > low and (price - low) * 10 <= high - low:
            findings.append("near_low")


def _breach(report):
    return any(item["breaches"] for item in report["rows"]) or (report["projected_cross"] or {}).get("breach")


async def _portfolio(answer, exchange):
    wallet = await exchange.session.get(Wallet, exchange.user_id)
    at = exchange.clock()
    at -= at % exchange.tape.tick
    if answer["intent"] == "portfolio":
        answer["at"] = at
    answer["citations"].append(_cite("portfolio", at))
    if wallet is None:
        answer["findings"].append("empty")
        return
    # Holdings are a current projection. If the replay clock was rewound,
    # avoid pricing already-committed future inventory at earlier marks.
    if await records.future_inventory(exchange, wallet):
        answer["findings"].append("clock_gap")
        return
    try:
        book = await valuation.snapshot(exchange, wallet, at)
    except APIError as exc:
        if exc.code != "feed_stale":
            raise
        answer["findings"].append("unavailable")
        return
    report = stress.project(book, at, Decimal(-5), {}, exchange.tape)
    findings = answer["findings"]
    findings.append("exposed" if report["rows"] or book.plans else "empty")
    if any(not item["fresh"] for item in report["rows"]):
        findings.append("stale")
    if _breach(report):
        findings.append("breach")
    answer["facts"] = [_fact("equity", report["equity"], "USDT"), _fact("available", wallet.available, "USDT"),
                       _fact("exposed", report["invested"], "USDT"), _fact("shock", report["change"], "USDT")]
    upward = stress.project(book, at, Decimal(5), {}, exchange.tape)
    if report["rows"]:
        answer["research"]["exposure"] = research.exposure(report, upward)
    if answer["intent"] == "diagnosis":
        answer["facts"].extend([_fact("up_shock", upward["change"], "USDT"), _fact("positions", len(report["rows"]))])
        if _breach(upward):
            findings.append("up_breach")


_CALENDAR = {
    "yesterday": r"昨天|昨日|yesterday",
    "today": r"今天|今日|today",
    "week": r"本周|本週|今週|this week",
    "previous_week": r"上周|上週|先週|last week",
    "month": r"本月|今月|this month",
    "previous_month": r"上月|上个月|上個月|先月|last month",
    "seven": r"一周|一週|一週間|周报|週報|weekly|\bweek\b",
    "thirty": r"月报|月報|monthly",
}


def _window(text, at):
    today = at - at % DAY
    date = datetime.fromtimestamp(at, UTC)
    text = text.lower()
    matches = [name for name, pattern in _CALENDAR.items() if re.search(pattern, text)]
    if "seven" in matches and ("week" in matches or "previous_week" in matches):
        matches.remove("seven")
    if len(matches) > 1:
        return None
    period = next(iter(matches), None)
    if re.search(r"\d", text):
        periods = re.findall(r"(\d+)\s*(?:天|日|days?)", text)
        if (period or len(periods) != 1 or not 1 <= int(periods[0]) <= 366
                or re.search(r"[-−+.]\s*\d", text) or len(re.findall(r"\d+", text)) != 1):
            return None
        days = int(periods[0])
    elif period == "yesterday":
        return today - DAY, today
    elif period == "today":
        days = 1
    elif period == "week":
        days = date.weekday() + 1
    elif period == "previous_week":
        end = today - date.weekday() * DAY
        return end - 7 * DAY, end
    elif period == "month":
        days = date.day
    elif period == "previous_month":
        end = today - (date.day - 1) * DAY
        return end - datetime.fromtimestamp(end - 1, UTC).day * DAY, end
    else:
        days = 7 if period == "seven" else 30
    return max(0, today - (days - 1) * DAY), at + 1


_COMMAND = re.compile(
    r"暂停|暫停|恢复策略|恢復策略|批量恢复|批量恢復|启用策略|啟用策略|停止策略|戦略を(?:停止|再開)"
    r"|\b(?:pause|resume|stop|enable) (?:my |the |this |both )*(?:strategies|strategy|plan)\b|"
    r"下单|下單|买入|買入|卖出|賣出|撤单|撤單|转账|轉帳|启动策略|啟動策略|重置账户|撤销|撤銷|删除交易"
    r"|(?:今すぐ買う|注文を出す|注文を取り消す|送金する|戦略を開始)"
    r"|\b(?:buy|sell|submit|withdraw|transfer|place (?:an? )?order|cancel (?:my |this |the )?order|start (?:my |the )?strategy)\b",
    re.I,
)
# CJK and Latin letters share a Unicode word boundary class, e.g. 查询OKX订单.
_EXTERNAL = re.compile(
    r"实盘|實盤|真实账户|真實帳戶|取引所|実口座|币安|幣安|欧易|歐易"
    r"|(?<![a-z0-9])(?:live|demo|testnet|okx|binance)(?![a-z0-9])", re.I,
)
_DRAFT_QUANTITY = re.compile(r"每次(?:买入|買入)(?=\s*(?:[=:为為]\s*)?\d)")
_PERIOD = re.compile(r"\d|" + "|".join(_CALENDAR.values()), re.I)


async def answer(exchange, feed, text, default, intent, engine, *, order_id=None, plan_id=None, compare_ids=None):
    data = dict(owner_id=exchange.user_id, intent=intent, engine=engine, source=exchange.tape.name,
                at=exchange.at, symbol=None, facts=[], findings=[], citations=[], records=[], draft=None, research={})
    findings = data["findings"]
    # Classification cannot turn a request to act into a strategy draft,
    # or a reference into a fallback query of unrelated account records.
    historical = intent == "explain" and re.search(r"为什么|為什麼|为何|為何|なぜ|why\b", text, re.I)
    command_text = text
    if intent == "strategy" and re.search(r"生成|草案|拟定|擬定", text):
        command_text = _DRAFT_QUANTITY.sub("数量", text)
    if _COMMAND.search(command_text) and not historical:
        findings.append("read_only")
    elif _EXTERNAL.search(text):
        findings.append("paper_only")
    elif (intent == "unknown" or (order_id and intent not in ("orders", "anomalies"))
          or (plan_id and intent != "explain") or (compare_ids and intent != "compare")
          or ((plan_id or order_id) and _PERIOD.search(text))):
        findings.append("clarify")
    elif intent == "market" and _PERIOD.search(re.sub(
        r"(?<![\d.+−-])20[ -]*(?:分[钟鐘]?|minutes?\b|min\b|m\b)", "", text, count=1, flags=re.I,
    )):
        findings.append("trend_period")
    elif intent == "portfolio":
        await _portfolio(data, exchange)
    else:
        names = symbols(text)
        if len(names) > 1 or not names.issubset(PAIRS):
            findings.append("unsupported")
            return data
        data["symbol"] = next(iter(names), None)
        if intent in ("explain", "compare"):
            candidates = templates_in(text)
            if _PERIOD.search(text) or len(candidates) > 1:
                findings.append("clarify")
            else:
                await records.plans(exchange, data, plan_id, next(iter(candidates), None), compare_ids)
        elif intent in ("review", "report", "orders", "anomalies", "behavior", "diagnosis"):
            window = (0, exchange.at + 1) if order_id else _window(text, exchange.at)
            if window is None or (intent == "diagnosis" and (names or window[1] != exchange.at + 1)):
                findings.append("clarify")
            elif intent in ("review", "report", "behavior", "diagnosis"):
                if intent == "diagnosis":
                    await _portfolio(data, exchange)
                filters = dict(symbol=data["symbol"], product=None, source=None)
                await records.review_report(exchange, data, window, filters)
            else:
                await records.orders(exchange, data, window, order_id)
        else:
            symbol = data["symbol"] or default
            if symbol not in PAIRS or (intent == "strategy" and symbol not in strategy_parameters.SYMBOLS):
                findings.append("unsupported")
                return data
            data["symbol"] = symbol
            await _market(data, feed, text)
    return data
