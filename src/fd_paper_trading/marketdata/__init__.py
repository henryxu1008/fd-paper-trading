"""Market-data ingestion.

A provider supplies quotes and instruments for symbols. Implementations:
- ``SimulatedMarketDataProvider``: deterministic synthetic quotes (tests/dev).
- ``PolygonMarketDataProvider``: real end-of-day prices from Polygon.io (free tier).
- ``FdOpenDataMarketDataProvider``: real daily bars from the fd-open-data-mcp
  ontology (akshare/yfinance/etc. with a read-through cache).

Heavy provider implementations (which pull in httpx / the fd-open-data client)
are imported lazily via ``__getattr__`` (PEP 562). This keeps ``from
..marketdata.provider import Bar`` cheap - important for the custom-code
sandbox, which spawns one subprocess per bar and must not pay the httpx import
cost on every spawn.
"""

from decimal import Decimal

from .provider import (
    DEFAULT_BAR_LIMIT,
    MAX_BAR_LIMIT,
    SUPPORTED_TIMEFRAMES,
    Bar,
    InstrumentSearchResult,
    MarketDataProvider,
    Quote,
)

# Note: ``Settings`` is intentionally NOT imported eagerly here. ``config`` pulls
# in ``pydantic_settings`` (~100 ms), which the custom-code sandbox subprocess
# must not pay on every per-bar spawn. Settings is imported lazily inside
# ``build_market_data_provider`` below.

# Names that require importing a heavy provider module. Resolved on first
# access via __getattr__ and then cached on this module for subsequent lookups.
_LAZY = {
    "SimulatedMarketDataProvider": ".simulated",
    "SIM_VENUE": ".simulated",
    "PolygonMarketDataProvider": ".polygon",
    "FdOpenDataMarketDataProvider": ".fd_open_data",
    "AstockMarketDataProvider": ".astock",
}


def __getattr__(name: str):
    submodule = _LAZY.get(name)
    if submodule is not None:
        import importlib

        mod = importlib.import_module(submodule, __name__)
        value = getattr(mod, name)
        globals()[name] = value  # cache for subsequent direct lookups
        return value
    if name == "build_market_data_provider":
        from ..config import Settings
        from .simulated import SimulatedMarketDataProvider

        def build_market_data_provider(
            settings: Settings, *, force_simulated: bool = False,
        ) -> MarketDataProvider:
            """Select a market-data provider through the source registry.

            Selection logic and the whole deprecation window live in
            ``selection.py``: the registry says which *access protocol* a source
            uses, and this function maps that protocol onto a provider class.
            No source name appears here (change task 3.3) — swapping a source is
            a declarations edit, not a code edit.
            """
            # The isolated paper entry point must not consult external source
            # settings (or import those providers) even if a caller set them.
            if force_simulated:
                return SimulatedMarketDataProvider()

            from .polygon import PolygonMarketDataProvider
            from .fd_open_data import FdOpenDataMarketDataProvider
            from .astock import AstockMarketDataProvider
            from .provider import AssetClass
            from .selection import (
                PROVIDER_FD_OPEN_DATA,
                PROVIDER_FEDERATED,
                PROVIDER_POLYGON,
                PROVIDER_SIMULATED,
                SourceSelectionError,
                resolve_selection,
            )

            def _build_one(sel, asset_class=None):
                if asset_class is AssetClass.US_EQUITY:
                    from .us_equity import UsEquityMarketDataProvider

                    return UsEquityMarketDataProvider(
                        dsn=sel.dsn, source=sel.pinned_source
                    )
                if sel.provider == PROVIDER_FEDERATED:
                    return AstockMarketDataProvider(
                        dsn=sel.dsn,
                        source=sel.pinned_source,
                        calendar_refs=sel.calendar_refs,
                        # 注册表 id 传进去，provider 才能报出"这个源的水位到哪天"
                        # （task 6.5）。旧路径（无 MARKET_DATA_SOURCE_ID）为 None，
                        # provider 就不提供水位，判据探针退回固定窗口。
                        registry_source_id=sel.source_id,
                    )
                if sel.provider == PROVIDER_FD_OPEN_DATA:
                    if asset_class is AssetClass.CRYPTO_SPOT:
                        return FdOpenDataMarketDataProvider(
                            concept_code="CRYPTO_PRICE",
                            entity_type="crypto",
                            frequency="daily",
                        )
                    return FdOpenDataMarketDataProvider()
                if sel.provider == PROVIDER_POLYGON:
                    return PolygonMarketDataProvider(api_key=settings.market_data_api_key)
                if sel.provider == PROVIDER_SIMULATED:
                    return SimulatedMarketDataProvider()
                raise SourceSelectionError(
                    f"selection produced unknown provider {sel.provider!r}"
                )

            mcp_url = (getattr(settings, "fd_open_data_mcp_url", "") or "").strip()
            if mcp_url:
                from .composite import CompositeMarketDataProvider
                from .mcp_client import McpHttpClient
                from .mcp_provider import McpMarketDataProvider
                from .provider import (
                    AssetClass,
                    SettlementRule,
                    TradingCalendar,
                )

                client = McpHttpClient(
                    mcp_url, token=getattr(settings, "fd_open_data_mcp_token", "") or ""
                )
                providers = {
                    AssetClass.US_EQUITY: McpMarketDataProvider(
                        client,
                        concept_code="price.close",
                        entity_type="stock",
                        asset_class=AssetClass.US_EQUITY,
                        venue="XNAS",
                        quote_currency="USD",
                        calendar=TradingCalendar.EXCHANGE_SESSIONS,
                        settlement=SettlementRule.T1,
                    ),
                    AssetClass.CRYPTO_SPOT: McpMarketDataProvider(
                        client,
                        concept_code="CRYPTO_PRICE",
                        entity_type="crypto",
                        asset_class=AssetClass.CRYPTO_SPOT,
                        venue="CRYPTO",
                        quote_currency="USD",
                        calendar=TradingCalendar.CONTINUOUS,
                        settlement=SettlementRule.T0,
                        price_tick=Decimal("0.01"),
                        size_increment=Decimal("0.0001"),
                    ),
                }
                source_id = (getattr(settings, "market_data_source_id", "") or "").strip()
                if source_id:
                    from .selection import resolve_selection

                    cn_sel = resolve_selection(settings)
                    providers[AssetClass.CN_EQUITY] = _build_one(
                        cn_sel, AssetClass.CN_EQUITY
                    )
                return CompositeMarketDataProvider(providers)

            raw = (getattr(settings, "market_data_source_ids", "") or "").strip()
            if raw:
                import json

                from .composite import CompositeMarketDataProvider
                from .provider import AssetClass
                from .selection import resolve_selection_for

                mapping = json.loads(raw)
                providers = {}
                for name, source_id in mapping.items():
                    cls = AssetClass(name)
                    sel = resolve_selection_for(settings, source_id)
                    providers[cls] = _build_one(sel, cls)
                return CompositeMarketDataProvider(providers)

            sel = resolve_selection(settings)
            return _build_one(sel)

        globals()[name] = build_market_data_provider
        return build_market_data_provider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + list(_LAZY) + ["build_market_data_provider"])


__all__ = [
    "MarketDataProvider",
    "Quote",
    "Bar",
    "InstrumentSearchResult",
    "SUPPORTED_TIMEFRAMES",
    "DEFAULT_BAR_LIMIT",
    "MAX_BAR_LIMIT",
    "SimulatedMarketDataProvider",
    "PolygonMarketDataProvider",
    "FdOpenDataMarketDataProvider",
    "AstockMarketDataProvider",
    "SIM_VENUE",
    "build_market_data_provider",
]
