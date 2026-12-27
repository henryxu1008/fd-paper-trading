"""Instrument definitions for the *practice* venue, including its teaching calendar."""

from dataclasses import dataclass
from decimal import Decimal

from ..marketdata.provider import SUPPORTED_TIMEFRAMES

DAY = 86_400
TICK = 2
TIMEFRAMES = {**SUPPORTED_TIMEFRAMES, "4h": 14_400}
LEVERAGES = (1, 2, 3, 5, 10, 20, 25, 50, 75, 100)
EXPIRIES = (60, 300, 900, 3600)
SPOT_FEE = Decimal("0.001")
FUTURES_FEE = Decimal("0.0004")
MAINTENANCE = Decimal("0.005")
GRANT = Decimal("10000")
QUANTITY_STEP = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class Pair:
    base: str
    quote: str
    category: str
    name: str
    name_zh: str
    anchor: str
    precision: int
    volatility: float
    unit: str = ""

    @property
    def symbol(self) -> str:
        return self.base + self.quote

    @property
    def price_step(self) -> Decimal:
        return Decimal(1).scaleb(-self.precision)

    @property
    def quote_per_usdt(self) -> Decimal:
        # A fixed teaching rate, never an external FX conversion.
        return Decimal(150 if self.quote == "JPY" else 1)

    @property
    def spread_ticks(self) -> int:
        return max(1, round(float(self.anchor) * 10**self.precision * 0.000025))

    def price(self, ticks: int) -> Decimal:
        return Decimal(int(ticks)).scaleb(-self.precision)

    def is_open(self, ts: int) -> bool:
        return self.category == "crypto" or (ts // DAY + 3) % 7 < 5

    def open_tick(self, due: int, until: int) -> int | None:
        """First eligible synthetic publication, skipping frozen calendar days."""
        due += -due % TICK
        while due <= until and not self.is_open(due):
            due = (due // DAY + 1) * DAY
        return due if due <= until else None

    def last_tick(self, ts: int) -> int:
        """Clip the weekend to Friday's last quote. All timestamps are UTC."""
        ts -= ts % TICK
        if self.is_open(ts):
            return ts
        day = ts // DAY
        return (day - ((day + 3) % 7 - 5)) * DAY - TICK


def _commodity(base: str, name: str, zh: str, anchor: str, precision: int, unit: str = "oz") -> Pair:
    return Pair(base, "USD", "commodities", name, zh, anchor, precision, 0.018, unit)


def _crypto(base: str, name: str, zh: str, anchor: str, precision: int) -> Pair:
    return Pair(base, "USDT", "crypto", name, zh, anchor, precision, 0.035)


def _stock(base: str, name: str, zh: str, anchor: str) -> Pair:
    return Pair(base, "USD", "stock", name, zh, anchor, 2, 0.022, "share")


_INSTRUMENTS = (
    _commodity("XAU", "Gold", "黄金", "3620", 3),
    _commodity("XAG", "Silver", "白银", "43", 3),
    _commodity("WTI", "WTI crude oil", "原油 WTI", "81", 2, "barrel"),
    _commodity("XG", "Commodity index", "商品指数", "6.10", 4, ""),
    _commodity("XPT", "Platinum", "铂金", "1320", 2),
    _commodity("BCO", "Brent crude oil", "布伦特原油", "88", 2, "barrel"),
    _commodity("HG", "Copper", "铜", "5.47", 3, "lb"),
    _commodity("NG", "Natural gas", "天然气", "3.57", 3, "MMBtu"),
    _crypto("BTC", "Bitcoin", "比特币", "50000", 2),
    _crypto("ETH", "Ethereum", "以太坊", "1800", 2),
    _crypto("SOL", "Solana", "索拉纳", "63", 2),
    _crypto("BNB", "BNB", "币安币", "453", 2),
    _crypto("XRP", "Ripple", "瑞波币", "0.79", 4),
    _crypto("DOGE", "Dogecoin", "狗狗币", "0.051", 5),
    _crypto("ADA", "Cardano", "艾达币", "0.137", 4),
    _crypto("LINK", "Chainlink", "链环", "7.97", 3),
    _crypto("LTC", "Litecoin", "莱特币", "43", 2),
    _crypto("AVAX", "Avalanche", "雪崩协议", "6.13", 3),
    _stock("AAPL", "Apple", "苹果", "332"),
    _stock("TSLA", "Tesla", "特斯拉", "394"),
    _stock("NVDA", "NVIDIA", "英伟达", "141"),
    _stock("MSFT", "Microsoft", "微软", "452"),
    _stock("AMZN", "Amazon", "亚马逊", "264"),
    Pair("EUR", "USD", "forex", "Euro", "欧元", "1.067", 4, 0.008),
    Pair("GBP", "USD", "forex", "Pound sterling", "英镑", "1.277", 4, 0.008),
    Pair("USD", "JPY", "forex", "US dollar / Yen", "美元兑日元", "161.78", 2, 0.008),
    Pair("AUD", "USD", "forex", "Australian dollar", "澳元", "0.646", 4, 0.008),
)
PAIRS = {pair.symbol: pair for pair in _INSTRUMENTS}
TICKERS = ("XAUUSD", "XAGUSD", "WTIUSD", "BTCUSDT", "ETHUSDT", "SOLUSDT")
