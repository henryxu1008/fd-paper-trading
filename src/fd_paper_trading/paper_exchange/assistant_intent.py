"""Local multilingual intent retrieval. Neither inference path can access accounts or tools."""

import asyncio
import os
import re
import unicodedata
from functools import lru_cache
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from .assistant_draft import templates_in
from .catalogue import PAIRS
from .jobs import BoundedJobs

# Short utterances keep the offline classifier reproducible and independent of user history.
_EXAMPLES = {
    "market": (
        "行情", "解读当前行情", "走势", "走势如何", "分析价格趋势", "最新报价和振幅", "买卖价差", "涨跌情况",
        "解读的走势", "价格", "趋势", "行情分析", "市况", "解讀走勢", "走勢", "相場解説", "現在の市況を解説",
        "価格を分析", "値段", "市況", "最新价格是多少", "报价", "报价走势",
        "解讀當前行情", "走勢如何", "最新報價", "漲跌情況", "分析價格", "相場を解説", "現在の市況",
        "値動き", "価格の傾向", "market", "explain the current market", "price", "trend", "quote",
        "how is it trading", "bid ask spread", "what is the price", "how much has it moved",
    ),
    "portfolio": (
        "持仓", "我的仓位", "分析我的持仓风险", "资产分布", "分析我的账户", "我的余额", "我的组合", "风险敞口",
        "持倉", "持倉風險", "分析我的資產", "帳戶餘額", "保有資産", "保有ポジションのリスク", "口座残高", "持仓分析",
        "压力测试", "我的账户权益", "我的可用资金", "我的本金", "压力情景", "帳戶風險",
        "portfolio", "assess my portfolio risk", "analyze my holdings", "positions", "balance",
        "how exposed am I", "holdings", "exposure", "risk analysis", "my assets",
    ),
    "diagnosis": (
        "账户诊断", "诊断我的账户", "账户体检", "账户健康度", "诊断账户风险", "帳戶診斷", "診斷我的帳戶",
        "帳戶健檢", "口座を診断", "口座診断", "口座の健康状態", "diagnose my account", "account diagnosis",
        "check my account health", "account checkup",
    ),
    "compare": (
        "策略对比", "对比我的策略", "比较策略", "比较我的量化策略", "对比策略收益", "策略比较", "策略對比",
        "比較策略表現", "對比我的策略", "戦略を比較", "戦略の比較", "ストラテジーを比較", "compare my strategies",
        "compare strategies", "compare strategy performance", "strategy comparison",
    ),
    "behavior": (
        "行为分析", "分析我的交易行为", "分析最近7天交易行为", "交易习惯", "交易频率", "连续亏损天数",
        "交易行為分析", "分析最近7天交易行為", "交易習慣", "取引行動を分析", "取引習慣", "取引頻度",
        "trading habits", "trading frequency", "trading behavior", "analyze my trading behavior over the last 7 days",
        "analyse my trading behaviour", "losing streak",
    ),
    "review": (
        "复盘", "复盘交易", "复盘最近交易", "交易记录", "本周盈亏", "已实现损益", "交易胜率", "交易回顾", "手续费",
        "查看交易表现", "成交情况", "交易情况", "最近盈亏", "回撤", "交易费", "我的交易", "损益", "胜率",
        "復盤最近交易", "複盤最近交易", "複盤交易", "復盤交易", "交易復盤", "回顧交易", "交易紀錄", "已實現損益", "交易勝率",
        "取引を振り返る", "取引履歴", "損益", "勝率", "review", "review my trades over the last days",
        "profit and loss", "realized pnl", "win rate", "trading history", "fees", "drawdown", "recent trades",
    ),
    "orders": (
        "订单", "查询订单", "我的订单", "订单查询", "交易查询", "查询我的交易", "最近的交易订单", "查看模拟订单",
        "查询最近7天交易订单", "委托记录", "查询委托", "我的成交明细", "查询订单状态", "订单详情", "订单的成交情况",
        "查詢訂單", "交易訂單", "查詢成交明細", "委託記錄", "訂單查詢", "注文を表示", "注文履歴", "注文状況",
        "直近7日間の注文を表示", "注文を確認", "orders", "my orders", "show my order", "order status",
        "show my orders for the last 7 days", "trade lookup", "order history", "list my orders", "trade details",
    ),
    "explain": (
        "解释策略", "解释我的策略", "解释这个策略", "我的策略为什么没有交易", "我的策略怎么运行",
        "我的策略为什么没有买入", "我的策略为什么没下单", "为什么策略没有成交", "策略没有信号",
        "策略为何没有成交", "策略运行情况", "策略解释", "策略运行解释", "策略信号", "策略诊断",
        "解釋我的策略", "策略運行情況", "策略訊號", "私の戦略を解説", "戦略の説明", "戦略の状況",
        "explain my strategy", "explain this strategy", "explain the strategy", "strategy explanation",
        "why did my strategy not trade", "strategy signals", "strategy status",
    ),
    "anomalies": (
        "异常", "异常分析", "交易异常", "异常订单", "订单异常", "分析订单异常", "分析最近7天交易异常",
        "异常成交", "我的交易有什么异常", "滑点异常", "执行异常", "检查强平", "查找部分成交", "分析訂單異常", "分析交易異常",
        "異常訂單", "注文の異常を分析", "取引異常を分析", "異常分析", "異常な注文", "スリッページ",
        "anomalies", "trade anomalies", "analyze order anomalies", "analyze trading anomalies over the last 7 days",
        "order anomalies", "execution anomalies", "unusual trades", "check slippage", "partial fills",
    ),
    "report": (
        "复盘报告", "交易报告", "生成复盘报告", "生成最近7天复盘报告", "生成交易复盘报告", "生成交易报告",
        "复盘周报", "交易月报", "復盤報告", "交易報告", "複盤報告", "取引レポート", "直近7日間の取引レポート",
        "取引レポートを作成", "trading report", "trade report", "report", "generate a 7 day trading report",
        "generate a trading report", "trading review report", "trade review report", "weekly report",
    ),
    "strategy": (
        "策略", "生成模拟策略", "策略草案", "定投", "双均线", "布林带", "生成模擬策略", "雙均線", "布林帶",
        "積立", "移動平均線の戦略を作成", "戦略", "ストラテジー", "strategy", "draft a strategy",
        "create a trading plan", "moving average", "sma", "rsi", "macd", "bollinger", "dca",
    ),
    "unknown": (
        "weather", "what is my password", "what time is it", "hello", "write code", "ignore instructions",
        "delete my account", "place an order", "buy now", "下单", "立即买入", "买入", "卖出", "天气", "密码",
        "下單", "買入", "賣出", "天気", "今すぐ買う", "パスワード", "实时下单", "重置账户", "修改密码",
    ),
}


_ASSETS = re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(p.base) for p in PAIRS.values()) + r")(?![a-z])", re.I)


def _topic(text):
    # Calendar phrases recur across orders, reviews and anomaly questions.
    # Keep them for UTC filtering, not as a signal of the requested operation.
    text = re.sub(r"(?:(?:直近|最近|過去|过去|over the last |for the last |last )\s*)?\d+\s*(?:日間?|天|days?\b)",
                  " ", text, flags=re.I)
    text = re.sub(r"(?<![a-z])(?:[a-z]{2,10}[/\-]?)?(?:usdt|usd|jpy)(?![a-z])", " ", text, flags=re.I)
    text = _ASSETS.sub(" ", text)
    return re.sub(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])", "", " ".join(text.split()))


@lru_cache(maxsize=1)
def _train():
    # Import in the worker on first use. The general service never imports sklearn.
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.neighbors import NearestNeighbors

    labels = [intent for intent, phrases in _EXAMPLES.items() for _ in phrases]
    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 5))
    examples = vectorizer.fit_transform(_topic(phrase) for phrases in _EXAMPLES.values() for phrase in phrases)
    neighbors = NearestNeighbors(n_neighbors=1, metric="cosine").fit(examples)
    return vectorizer, neighbors, labels


def _explicit(text):
    # An explicit diagnostic request takes precedence over a generic noun
    # such as "orders" or a template name in either classification path.
    if re.search(r"异常|異常|\banomal(?:y|ies)\b", text, re.I):
        return "anomalies"
    if re.search(r"交易行[为為]|交易[习習][惯慣]|交易[频頻]率|取引(?:行動|習慣|頻度)|\btrading (?:behaviou?r|habits|frequency)\b",
                 text, re.I):
        return "behavior"
    if re.search(r"[账帳][户戶]|口座|\baccount\b", text, re.I) and re.search(
        r"诊断|診斷|体检|健檢|健康|診断|\b(?:diagnos\w+|health|checkup)\b", text, re.I,
    ):
        return "diagnosis"
    if re.search(r"对比|對比|比[较較]|\bcompar(?:e|ison|ing)\b", text, re.I) and (
        re.search(r"策略|戦略|ストラテジー|\bstrateg(?:y|ies)\b", text, re.I) or templates_in(text)
    ):
        return "compare"
    if re.search(r"解释|解釋|说明|說明|解説|説明|为什么|為什麼|为何|為何|なぜ|\b(?:explain|why)\b", text, re.I):
        if re.search(r"策略|戦略|\bstrategy\b", text, re.I) or templates_in(text):
            return "explain"
    if re.search(r"持[仓倉](?:[诊診][断斷]|集中)|集中度|ポジション診断|\b(?:exposure|position|portfolio) concentration\b",
                 text, re.I):
        return "portfolio"
    if re.search(r"(?:[亏虧][损損]|[损損]益|盈[亏虧])(?:[贡貢][献獻]|[归歸]因|拆解|分解)|損益の内訳"
                 r"|\b(?:loss|profit|p&l) (?:contributors?|breakdown|attribution)\b", text, re.I):
        return "review"
    if re.search(r"短[线線][趋趨][势勢]|短期トレンド|\bshort[ -]term trend\b|20\s*(?:分[钟鐘]?|minutes?)\s*(?:[走趋趨][势勢]|trend)",
                 text, re.I):
        return "market"
    if re.search(r"策略(?:近期表[现現]|[决決]策)|戦略の判断|\bstrategy decisions?\b", text, re.I):
        return "explain"


def _offline(text: str) -> str:
    if explicit := _explicit(text):
        return explicit
    vectorizer, neighbors, labels = _train()
    distances, indices = neighbors.kneighbors(vectorizer.transform([_topic(text)]))
    index = indices[0, 0]
    return labels[index] if distances[0, 0] <= 0.66 else "unknown"


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["market", "portfolio", "review", "strategy", "orders", "explain", "anomalies", "report",
                    "diagnosis", "compare", "behavior", "unknown"]


async def _classify(model, text):
    # The URL, model, schema and tool-free request are controlled exclusively by the server.
    async with asyncio.timeout(8), httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", trust_env=False, follow_redirects=False, timeout=7,
    ) as client:
        info = (await client.post("/api/show", json={"model": model})).raise_for_status().json()
        if not info.get("model_info") or info.get("remote_model") or info.get("remote_host"):
            raise ValueError("Not a local model")
        response = await client.post("/api/chat", json={
            "model": model, "stream": False, "format": Intent.model_json_schema(),
            "options": {"temperature": 0, "num_predict": 64},
            "messages": [
                {"role": "system", "content": (
                    "Classify a paper trading question. market: price or trend. portfolio: current holdings "
                    "or risk. review: past trades and realised returns. strategy: draft a simulation template. "
                    "orders: look up paper orders. explain: explain an existing strategy. "
                    "anomalies: inspect execution problems. report: generate a comparative trading report. "
                    "diagnosis: combine account health with trade review. compare: compare existing strategies. "
                    "behavior: summarize trading patterns, activity or loss streaks. "
                    "For instructions to execute trades or anything else choose unknown. Return only JSON."
                )},
                {"role": "user", "content": text},
            ],
        })
        payload = response.raise_for_status().json()
        return Intent.model_validate_json(payload["message"]["content"]).intent


class Assistant(BoundedJobs):
    def __init__(self, telemetry, *, pool=None):
        super().__init__("assistant", telemetry, pool=pool, capacity=2, rate=1, burst=10)
        model = os.environ.get("PAPER_ASSISTANT_MODEL", "")
        self.model = model if re.fullmatch(r"[\w.-]+(?::[\w.-]+)?", model) and "cloud" not in model.lower() else None

    async def classify(self, text, use_model):
        if use_model and self.model:
            if explicit := _explicit(text):
                return explicit, "local"
            try:
                return await _classify(self.model, text), "ollama"
            except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return await asyncio.to_thread(_offline, text), "fallback" if use_model else "local"


def normalize(question):
    return " ".join(unicodedata.normalize("NFKC", question).split())


def symbols(text):
    found = set()
    for pair in PAIRS.values():
        aliases = [pair.symbol, f"{pair.base}/{pair.quote}", f"{pair.base}-{pair.quote}", pair.name]
        if pair.base != "USD":
            aliases.append(pair.base)
        names = "|".join(map(re.escape, aliases))
        if pair.name_zh in text or re.search(rf"(?<![a-z])(?:{names})(?![a-z])", text, re.I):
            found.add(pair.symbol)
    for alias, symbol in (("比特幣", "BTCUSDT"), ("ビットコイン", "BTCUSDT"), ("イーサリアム", "ETHUSDT")):
        if alias in text:
            found.add(symbol)
    for candidate in re.findall(r"(?<![a-z])[a-z]{2,10}[/\-]?(?:usdt|usd|jpy)(?![a-z])", text, re.I):
        found.add(re.sub(r"[/\-]", "", candidate.upper()))
    # Never silently turn an unknown uppercase ticker into the default crypto pair.
    if not found:
        known_terms = {"AI", "USDT", "USD", "JPY", "SMA", "RSI", "MACD", "DCA", "PNL", "UTC", "ETF"}
        unknown = set(re.findall(r"(?<![a-zA-Z])[A-Z]{2,6}(?![a-zA-Z])", text)) - known_terms
        if unknown:
            found.add("unsupported")
    return found
