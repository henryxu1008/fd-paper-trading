"""Fixed exchange profiles. The environment, site and credentials are never selected by the browser."""
import os
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field

DEFAULT_SPOT = ("BTCUSDT", "ETHUSDT")
MAX_SPOT = 6
SWAPS = DEFAULT_SPOT
SYMBOL_PATTERN = r"^[A-Z0-9]{2,8}USDT$"
Symbol = Annotated[str, Field(pattern=SYMBOL_PATTERN)]
Venue = Literal["binance", "okx"]


def valid_spot_symbol(value: str) -> bool:
    return isinstance(value, str) and value != "USDTUSDT" and bool(re.fullmatch(SYMBOL_PATTERN, value))


def spot_symbols(values: tuple[str, ...]) -> tuple[str, ...]:
    if (not 1 <= len(values) <= MAX_SPOT or len(set(values)) != len(values)
            or not all(valid_spot_symbol(s) for s in values)):
        raise ValueError("Invalid spot watchlist")
    return values


def okx_id(symbol: str) -> str:
    return symbol[:-4] + "-USDT"


class Site(StrEnum):
    GLOBAL = "global"
    US = "us"
    EEA = "eea"


# Production and demo REST share the OKX host, but never the credential slot,
# header policy or socket. Each tuple is (REST, production WS, demo WS).
_OKX = {
    Site.GLOBAL: ("openapi.okx.com", "ws.okx.com", "wspap.okx.com"),
    Site.US: ("us.okx.com", "wsus.okx.com", "wsuspap.okx.com"),
    Site.EEA: ("eea.okx.com", "wseea.okx.com", "wseeapap.okx.com"),
}


@dataclass(frozen=True, slots=True)
class Adapter:
    venue: Venue
    site: Site
    demo: bool
    symbols: tuple[str, ...] = DEFAULT_SPOT

    def __post_init__(self):
        if (self.venue not in ("binance", "okx") or not isinstance(self.site, Site) or type(self.demo) is not bool
                or (self.venue == "binance" and self.site != Site.GLOBAL)):
            raise ValueError("Unsupported exchange site")
        spot_symbols(self.symbols)

    @classmethod
    def sandbox(cls, venue: Venue):
        prefix = f"FD_SANDBOX_{venue.upper()}_"
        site = Site(os.getenv(prefix + "SITE", "global"))
        symbols = tuple(os.getenv(prefix + "SYMBOLS", ",".join(DEFAULT_SPOT)).split(","))
        return cls(venue, site, True, symbols)

    @property
    def rest(self) -> str:
        if self.venue == "binance":
            return "https://testnet.binance.vision" if self.demo else "https://api.binance.com"
        return "https://" + _OKX[self.site][0]

    @property
    def socket(self) -> str:
        if self.venue == "binance":
            host = "ws-api.testnet.binance.vision" if self.demo else "ws-api.binance.com"
            return f"wss://{host}/ws-api/v3"
        return "wss://" + _OKX[self.site][2 if self.demo else 1] + "/ws/v5/private"

    @property
    def slot(self) -> str:
        if not self.demo:
            return self.venue
        return "binancespot_testnet" if self.venue == "binance" else "okx_demo"

    @property
    def swaps(self) -> bool:
        return not self.demo and self.venue == "okx" and self.site == Site.GLOBAL

    def supports(self, product: str, symbol: str) -> bool:
        if product == "spot":
            return symbol in self.symbols
        return product == "swap" and self.swaps and symbol in SWAPS

    def describe(self) -> dict:
        return dict(site=self.site.value, environment="demo" if self.demo else "live",
                    rest_host=self.rest.split("//")[1], spot_symbols=list(self.symbols),
                    products=["spot", "swap"] if self.swaps else ["spot"])
