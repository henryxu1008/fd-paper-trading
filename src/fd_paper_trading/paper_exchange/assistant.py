"""Ground the intent in read-only venue projections, never free-form model output."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from ..api.errors import APIError
from . import strategies, stress, valuation
from .assistant_draft import draft, template_of
from .assistant_intent import symbols
from .catalogue import DAY, PAIRS
from .review import review
from .rules import number


def _fact(key, value, unit=""):
    return dict(key=key, value=number(value) if isinstance(value, Decimal) else str(value), unit=unit)


def _cite(source, at, *, start=None, provider=None):
    return dict(source=source, at=at, provider=provider, start=start)


async def _market(answer, feed, text):
    symbol, now = answer["symbol"], answer["at"]
    snapshot = await feed.market(now, None, "1m", 240)
    row = next(item for item in snapshot["markets"] if item["symbol"] == symbol)
    price = Decimal(row["price"])
    citations, facts, findings = answer["citations"], answer["facts"], answer["findings"]
    citations.append(_cite("market", row["observed_at"] or snapshot["time"], provider=row.get("source", answer["source"])))
    if not row["observed_at"] or not price:
        findings.append("unavailable")
        return
    facts.append(_fact("price", price, PAIRS[symbol].quote))
    if not row["open"] or row["quality"] != "ok":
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
    spread = Decimal(row["ask"]) - Decimal(row["bid"])
    high, low = Decimal(row["high"]), Decimal(row["low"])
    change = row["change_pct"]
    facts.extend((_fact("change_pct", change, "%"), _fact("spread_pct", round(spread * 100 / price, 4), "%")))
    findings.append("up" if change > 0 else "down" if change < 0 else "flat")
    if high >= price >= low > 0:
        facts.append(_fact("range_pct", round((high - low) * 100 / low, 3), "%"))
        if high > low and (high - price) * 10 <= high - low:
            findings.append("near_high")
        elif high > low and (price - low) * 10 <= high - low:
            findings.append("near_low")


async def _portfolio(answer, exchange):
    wallet = await valuation.read_wallet(exchange)
    at = exchange.clock()
    at -= at % exchange.tape.tick
    answer["at"] = at
    answer["citations"].append(_cite("portfolio", at))
    if wallet is None:
        answer["findings"].append("empty")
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
    if any(item["breaches"] for item in report["rows"]) or (report["projected_cross"] or {}).get("breach"):
        findings.append("breach")
    answer["facts"] = [_fact("equity", report["equity"], "USDT"), _fact("available", wallet.available, "USDT"),
                       _fact("exposed", report["invested"], "USDT"), _fact("shock", report["change"], "USDT")]


def _window(text, at):
    today = at - at % DAY
    text = text.lower()
    if re.search(r"\d", text):
        periods = re.findall(r"(\d+)\s*(?:天|日|days?)", text)
        if (len(periods) != 1 or not 1 <= int(periods[0]) <= 366
                or re.search(r"[-−+.]\s*\d", text) or len(re.findall(r"\d+", text)) != 1):
            return None
        days = int(periods[0])
    elif re.search(r"昨天|昨日|yesterday", text):
        return today - DAY, today
    elif re.search(r"今天|今日|today", text):
        days = 1
    elif re.search(r"本周|本週|今週|this week", text):
        days = datetime.fromtimestamp(at, UTC).weekday() + 1
    elif re.search(r"本月|今月|this month", text):
        days = datetime.fromtimestamp(at, UTC).day
    else:
        days = 7 if re.search(r"一周|一週|一週間|week", text) else 30
    return max(0, today - (days - 1) * DAY), at + 1


async def _review(answer, exchange, text):
    # Match the review screen's UTC calendar and its inclusive reset sequence.
    window = _window(text, answer["at"])
    if not window:
        answer["findings"].append("clarify")
        return
    start, end = window
    report = await review(exchange, start=start, end=end,
                          symbol=answer["symbol"], product=None, source=None)
    summary = report["summary"]
    findings = answer["findings"]
    answer["citations"].append(_cite("review", end - 1, start=min(end - 1, report["start"])))
    for key in ("fills", "closed", "realized_pnl", "fees", "win_rate", "max_drawdown"):
        unit = "USDT" if key in ("realized_pnl", "fees") else "%" if key in ("win_rate", "max_drawdown") else ""
        if summary[key] is not None:
            answer["facts"].append(_fact(key, summary[key], unit))
    if not summary["closed"]:
        findings.append("open" if summary["fills"] else "idle")
    else:
        net = Decimal(summary["realized_pnl"])
        findings.append("gain" if net > 0 else "loss" if net < 0 else "even")
        if summary["closed"] < 5:
            findings.append("small_sample")


async def answer(exchange, feed, text, default, intent, engine):
    data = dict(intent=intent, engine=engine, source=exchange.tape.name, at=exchange.clock(), symbol=None,
                facts=[], findings=[], citations=[], draft=None)
    if intent == "unknown":
        data["findings"].append("clarify")
    elif intent == "portfolio":
        await _portfolio(data, exchange)
    else:
        names = symbols(text)
        if len(names) > 1 or not names.issubset(PAIRS):
            data["findings"].append("unsupported")
            return data
        if intent == "review":
            data["symbol"] = next(iter(names), None)
            await _review(data, exchange, text)
        else:
            symbol = next(iter(names), default)
            if symbol not in PAIRS or (intent == "strategy" and symbol not in strategies.SYMBOLS):
                data["findings"].append("unsupported")
                return data
            data["symbol"] = symbol
            await _market(data, feed, text)
    return data
