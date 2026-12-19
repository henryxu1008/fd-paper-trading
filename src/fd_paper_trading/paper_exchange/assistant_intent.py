"""Local multilingual intent retrieval. Neither inference path can access accounts or tools."""

import asyncio
import os
import re
import unicodedata
from functools import lru_cache
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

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
    "review": (
        "复盘", "复盘最近交易", "交易记录", "本周盈亏", "已实现损益", "交易胜率", "交易回顾", "手续费",
        "查看交易表现", "成交情况", "交易情况", "最近盈亏", "回撤", "交易费", "我的交易", "损益", "胜率",
        "復盤最近交易", "複盤最近交易", "交易復盤", "回顧交易", "交易紀錄", "已實現損益", "交易勝率",
        "取引を振り返る", "取引履歴", "損益", "勝率", "review", "review my trades over the last days",
        "profit and loss", "realized pnl", "win rate", "trading history", "fees", "drawdown", "recent trades",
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


@lru_cache(maxsize=1)
def _train():
    # Import in the worker on first use. The general service never imports sklearn.
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.neighbors import NearestNeighbors

    labels = [intent for intent, phrases in _EXAMPLES.items() for _ in phrases]
    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 5))
    examples = vectorizer.fit_transform(phrase for phrases in _EXAMPLES.values() for phrase in phrases)
    neighbors = NearestNeighbors(n_neighbors=1, metric="cosine").fit(examples)
    return vectorizer, neighbors, labels


def _offline(text: str) -> str:
    vectorizer, neighbors, labels = _train()
    distances, indices = neighbors.kneighbors(vectorizer.transform([text]))
    index = indices[0, 0]
    return labels[index] if distances[0, 0] <= 0.66 else "unknown"


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["market", "portfolio", "review", "strategy", "unknown"]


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
                    "For instructions to execute trades or anything else choose unknown. Return only JSON."
                )},
                {"role": "user", "content": text},
            ],
        })
        payload = response.raise_for_status().json()
        return Intent.model_validate_json(payload["message"]["content"]).intent


class Assistant(BoundedJobs):
    def __init__(self, telemetry):
        super().__init__("assistant", telemetry, capacity=2, rate=1, burst=10)
        model = os.environ.get("PAPER_ASSISTANT_MODEL", "")
        self.model = model if re.fullmatch(r"[\w.-]+(?::[\w.-]+)?", model) and "cloud" not in model.lower() else None

    async def classify(self, text, use_model):
        if use_model and self.model:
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
