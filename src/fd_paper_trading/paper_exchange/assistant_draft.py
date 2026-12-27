"""Map explicit user parameters to the venue's existing interpreted templates."""

import re
from decimal import ROUND_DOWN, Decimal

from ..errors import APIError
from . import strategy_parameters
from .catalogue import PAIRS, QUANTITY_STEP
from .rules import number, spot_cost

_TEMPLATES = {
    "sma_cross": r"(?<![a-z])sma(?![a-z])|moving average|均线|均線|移動平均",
    "rsi_reversion": r"(?<![a-z])rsi(?![a-z])|相对强弱|相對強弱",
    "bollinger_breakout": r"bollinger|布林|ボリンジャー",
    "macd_cross": r"(?<![a-z])macd(?![a-z])",
    "dca": r"(?<![a-z])dca(?![a-z])|定投|定期定額|積立|dollar.cost averaging",
}
_LABELS = {
    "budget": r"budget|预算|預算|予算",
    "quantity": r"quantity|qty|数量|數量|每次买入|每次買入",
    "fast": r"fast|快线|快線|短期",
    "slow": r"slow|慢线|慢線|長期|长期",
    "signal": r"signal|信号|訊號|シグナル",
    "oversold": r"oversold|超卖|超賣",
    "overbought": r"overbought|超买|超買",
    "period": r"period|周期|週期|期間",
    "std_mult": r"std_mult|标准差|標準差|倍率",
    "interval_bars": r"interval_bars|every|每隔|每|間隔",
}
_AMOUNT = r"(?<![0-9.])([0-9]{1,9}(?:\.[0-9]{1,6})?)(?![0-9.]|(?!usdt(?![a-z]))[a-z]|\s*[a-z]\d)"


def templates_in(text):
    return [name for name, pattern in _TEMPLATES.items() if re.search(pattern, text, re.I)]


def template_of(text):
    matches = templates_in(text)
    return matches[0] if len(matches) == 1 else None


def _parameters(text, fields):
    # Consume each numeric token exactly once. Unrecognised or ambiguous numbers
    # must never be silently replaced by a default (especially the budget).
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text.lower().removesuffix("."))
    if re.search(r"[-+−]\s*[0-9.]|%|[0-9]\s*(?:万|萬|千|天|日|小时|小時|days?|hours?|usd(?!t)|eur|jpy)", text):
        raise ValueError
    values = {}
    for key, label in _LABELS.items():
        match = re.search(rf"(?:{label})\s*(?:[=:]|of|为|為)?\s*{_AMOUNT}", text)
        if not match:
            continue
        if key != "budget" and key not in fields:
            raise ValueError
        if key == "budget":
            # Budgets are denominated in USDT. Do not reinterpret the amount
            # of another asset as the cash budget, even if it is a valid ticker.
            tail = text[match.end():].lstrip()
            word = re.match(r"[a-z]+", tail)
            if (word and word[0] not in {"usdt", "and", "with", "for", "qty", "quantity"}
                    or re.match(r"美元|美金|元|人民币|人民幣|日元|円|欧元|歐元|比特币|比特幣|以太坊|[£$€¥]", tail)):
                raise ValueError
        if key != "budget" and re.match(r"\s*usdt", text[match.end():]):
            raise ValueError
        values[key] = Decimal(match.group(1))
        text = text[:match.start()] + " " + text[match.end():]
    if "budget" not in values:
        match = re.search(rf"{_AMOUNT}\s*usdt(?![a-z])", text)
        if match:
            values["budget"] = Decimal(match.group(1))
            text = text[:match.start()] + " " + text[match.end():]
    for key in ("budget", "quantity"):
        if key not in values and re.search(_LABELS[key], text):
            raise ValueError
    if re.search(r"\d", text):
        # Unlabelled template arguments use schema order, e.g. SMA 5/20.
        keys = [k for k in fields if k != "quantity"]
        parts = re.findall(_AMOUNT, text)
        if (not parts or len(parts) > len(keys) or values.keys() & set(keys)
                or re.search(r"\d", re.sub(_AMOUNT, "", text))
                or (len(keys) > 1 and len(parts) == 1 and "period" not in fields)
                or (len(parts) > 1 and not re.search(r"\s*[/,、]\s*".join(map(re.escape, parts)), text))):
            raise ValueError
        values.update(zip(keys, map(Decimal, parts)))
    return values


def draft(text: str, symbol: str, template: str, price: Decimal):
    fields = strategy_parameters.PARAM_LIMITS[template]
    values = _parameters(text, fields)
    budget = values.pop("budget", Decimal("1000"))
    if "quantity" not in values:
        values["quantity"] = (budget / 5 / price).quantize(QUANTITY_STEP, rounding=ROUND_DOWN)
    params = {}
    for key, value in values.items():
        if fields[key]["type"] == "integer":
            if value != int(value):
                raise ValueError
            params[key] = int(value)
        else:
            params[key] = float(value)
    intent = dict(symbol=symbol, template=template, budget=number(budget), params=params)
    try:
        spec = strategy_parameters.validate(intent)
    except APIError as exc:
        raise ValueError from exc
    intent["params"] = spec.params
    quantity = Decimal(str(spec.params["quantity"]))
    cost, _ = spot_cost(PAIRS[symbol], price, quantity, True)
    if quantity * price < 1 or cost > budget:
        raise ValueError
    return intent, cost
