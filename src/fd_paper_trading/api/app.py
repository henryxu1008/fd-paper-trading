"""FastAPI application factory."""

import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import get_settings
from ..execution import PaperExecutionService
from ..execution.stop_sweeper import StopSweeper
from ..marketdata import MarketDataProvider, build_market_data_provider
from ..persistence.base import Database, ExchangeBase, LocalExerciseBase, create_database
from ..realtime import ConnectionManager
from ..strategy.runner import PaperRunSupervisor
from ..wellknown import register as register_well_known
from .errors import (
    APIError,
    api_error_handler,
    http_exception_handler,
    validation_exception_handler,
)
from .routes import accounts, auth, groups, instruments, orders, strategies
from .routes import ws as ws_route


def _default_web_dist() -> Path:
    """Default location of the built SPA.

    Overridable via the ``FD_WEB_DIST`` environment variable (useful for
    deployments that build the UI elsewhere); defaults to ``<repo>/web/dist``.
    """
    import os

    override = os.environ.get("FD_WEB_DIST")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "web" / "dist"


@asynccontextmanager
async def _null_async():
    yield


@asynccontextmanager
async def lifespan(app: FastAPI):
    state = app.state
    async with AsyncExitStack() as cleanup:
        await state.realtime.start()
        cleanup.push_async_callback(state.realtime.stop)
        cleanup.push_async_callback(state.strategy_runner.shutdown)
        if not state.paper_only:
            # Resume durable paper runs without changing their status on shutdown.
            await state.strategy_runner.recover()
        await state.stop_sweeper.start()
        cleanup.push_async_callback(state.stop_sweeper.stop)
        if state.exchange_sweeper:
            # Release already acquired resources even if the database refuses
            # a duplicate scheduler or the public collector cannot start.
            cleanup.callback(state.telemetry.provider.shutdown)
            cleanup.push_async_callback(state.exchange_workshop.drain)
            cleanup.push_async_callback(state.exchange_lab.close)
            cleanup.push_async_callback(state.exchange_feed.close)
            await state.exchange_runtime.start()
            cleanup.push_async_callback(state.exchange_runtime.stop)
        if not state.paper_only and getattr(state.settings, "live_kill_switch", False):
            from ..live.reconcile import cancel_resting_live_orders

            async with state.db.session_factory() as session:
                await cancel_resting_live_orders(session)
                await session.commit()
        yield


def create_app(
    database_url: str | None = None,
    market_data_provider: MarketDataProvider | None = None,
    web_dist_dir: Path | None = None,
    *,
    paper_only: bool = False,
    paper_exchange: bool = False,
    public_quotes: bool = False,
) -> FastAPI:
    """Build the FastAPI app.

    ``database_url`` defaults to ``settings.database_url`` (Postgres in prod,
    sqlite for tests). ``market_data_provider`` defaults to the simulated
    provider; tests pass their own or rely on the default. ``web_dist_dir``
    is the built SPA directory to serve at ``/`` (production); when it exists,
    unmatched non-API GET paths fall back to ``index.html`` for client-side
    routing. Defaults to ``<repo>/web/dist``.
    """
    if public_quotes and not paper_exchange:
        raise ValueError("Public quotes require the isolated paper exchange")
    if paper_exchange and not paper_only:
        raise ValueError("The practice exchange requires local paper-only mode")
    settings = get_settings()
    url = database_url or settings.database_url

    # MCP's streamable-HTTP session manager needs its own lifespan; compose
    # it with the app's own so one process serves REST, /ws, SPA and /mcp.
    mcp_lifespan = None
    mcp_asgi = None
    # 自报工具面（add-self-reported-tool-surface 组 3）：fd-paper-trading 是逐用户
    # fdt_ 凭据服务，registry 探针永远 401——工具面快照靠启动自报。state 挂在
    # FastMCP 对象上；/health 首请求触发上报（loop 已在跑），未配置=零行为。
    surface_mcp = None
    if not paper_only:
        try:
            from ..mcp.server import mcp as _mcp

            mcp_asgi = _mcp.http_app(path="/")
            mcp_lifespan = mcp_asgi.lifespan
            surface_mcp = _mcp
            surface_mcp._surface_report = "not_configured"
        except Exception:  # pragma: no cover - MCP is optional for API-only use
            pass

    @asynccontextmanager
    async def combined_lifespan(a: FastAPI):
        async with mcp_lifespan(a) if mcp_lifespan is not None else _null_async():
            async with lifespan(a):
                yield

    app = FastAPI(
        title="fd-paper-trading paper trading API",
        version="0.1.0",
        description="Multi-tenant paper-trading service with simulated fills.",
        lifespan=combined_lifespan,
    )
    app.state.db: Database = create_database(
        url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow
    )
    app.state.settings = settings
    app.state.paper_only = paper_only
    app.state.exchange_sweeper = None
    if market_data_provider is not None and not paper_only:
        provider = market_data_provider
    else:
        provider = build_market_data_provider(settings, force_simulated=paper_only)
    app.state.market_data_provider = provider
    app.state.execution_service = PaperExecutionService(
        provider=provider,
        rate_limit_per_second=settings.order_rate_per_second,
        rate_limit_burst=settings.order_rate_burst,
    )
    from ..reference.live import build_reference_provider

    reference_provider = None if paper_only else build_reference_provider(
        settings.fd_open_data_mcp_url,
        settings.fd_open_data_mcp_token,
        settings.fd_business_mcp_url,
        settings.fd_business_mcp_token,
    )
    if reference_provider is not None:
        app.state.reference_provider = reference_provider
    app.state.realtime = ConnectionManager(provider=provider)
    app.state.strategy_runner = PaperRunSupervisor(app)
    app.state.stop_sweeper = StopSweeper(
        app, interval_seconds=settings.stop_sweep_seconds
    )

    # Standardized error responses.
    app.add_exception_handler(APIError, api_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)

    # Versioned API surface, registered before the SPA fallback so they win.
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(accounts.router, prefix="/api/v1")
    app.include_router(orders.router, prefix="/api/v1")
    if not paper_only:
        app.include_router(accounts.live_router, prefix="/api/v1")
        app.include_router(strategies.router, prefix="/api/v1")
    else:
        # Never attach this exercise to a non-local or non-PostgreSQL store.
        from ..persistence.base import is_local_paper_database

        if is_local_paper_database(url):
            from ..paper_markets.domain import utcnow
            from .routes import paper_markets, paper_perpetual

            app.state.db.local_schemas = (LocalExerciseBase.metadata,)
            app.state.paper_market_clock = utcnow
            app.include_router(paper_perpetual.router, prefix="/api/v1")
            app.include_router(paper_markets.router, prefix="/api/v1")
            if paper_exchange:
                from ..execution.service import RateLimiter
                from ..paper_exchange.accounting import Accounting
                from ..paper_exchange.feed import ExchangeFeed
                from ..paper_exchange.laboratory import Laboratory
                from ..paper_exchange.runtime import Runtime
                from ..paper_exchange.sweeper import ExchangeSweeper
                from ..paper_exchange.tape import SYNTHETIC
                from ..paper_exchange.telemetry import Telemetry, TraceRequests
                from .routes import (
                    exchange_accounting, exchange_admin, exchange_bots, exchange_community, exchange_research,
                    exchange_review, exchange_security, exchange_social, exchange_strategies, exchange_support,
                )
                from .routes import paper_exchange as exchange_routes

                app.state.db.local_schemas += (ExchangeBase.metadata,)
                app.state.exchange_clock = lambda: int(app.state.paper_market_clock().timestamp())
                app.state.public_quotes = public_quotes
                app.state.exchange_tape = SYNTHETIC
                if public_quotes:
                    from ..paper_exchange.recording import RecordedTape
                    app.state.exchange_tape = RecordedTape()
                    app.state.db.exchange_source = app.state.exchange_tape.name
                app.state.exchange_limiter = RateLimiter(rate=5, burst=15)
                app.state.social_limiter = RateLimiter(rate=1, burst=12)
                app.state.bot_preview_limiter = RateLimiter(rate=5, burst=15)
                app.state.telemetry = Telemetry()
                app.state.exchange_workshop = exchange_strategies.Workshop(app.state.telemetry)
                app.state.exchange_lab = Laboratory(app.state.db.session_factory, app.state.exchange_tape,
                                                    app.state.telemetry)
                app.state.exchange_instance = uuid4()
                app.state.exchange_factor_key = os.environ.get("PAPER_TOTP_KEY")
                app.state.access_limiter = RateLimiter(rate=0.2, burst=10)
                app.state.exchange_sweeper = ExchangeSweeper(app)
                app.state.exchange_accounting = Accounting(app)
                app.state.exchange_feed = ExchangeFeed(app.state)
                app.state.exchange_runtime = Runtime(app)
                app.add_middleware(TraceRequests, telemetry=app.state.telemetry)
                app.include_router(exchange_routes.router, prefix="/api/v1")
                app.include_router(exchange_social.router, prefix="/api/v1")
                app.include_router(exchange_accounting.router, prefix="/api/v1")
                app.include_router(exchange_review.router, prefix="/api/v1")
                app.include_router(exchange_security.router, prefix="/api/v1")
                app.include_router(exchange_admin.router, prefix="/api/v1")
                app.include_router(exchange_support.router, prefix="/api/v1")
                app.include_router(exchange_strategies.router, prefix="/api/v1")
                app.include_router(exchange_research.router, prefix="/api/v1")
                app.include_router(exchange_bots.router, prefix="/api/v1")
                app.include_router(exchange_community.router, prefix="/api/v1")
        elif paper_exchange:
            raise ValueError("The practice exchange requires a dedicated loopback PostgreSQL database")
    if not paper_exchange:
        app.include_router(groups.router, prefix="/api/v1")
    app.include_router(instruments.router, prefix="/api/v1")
    app.include_router(ws_route.router)  # mounts /ws at root

    @app.get("/health", tags=["meta"])
    async def health() -> dict:
        if surface_mcp is not None:
            try:
                from fd_open_data_protocol import surface_report

                surface_report.ensure_started(surface_mcp)  # 首请求触发：loop 已在跑
                state = getattr(surface_mcp, "_surface_report", "not_configured")
                if state != "not_configured":
                    return {"status": "ok", "last_surface_report": state}
            except Exception:  # noqa: BLE001 — 自报态绝不影响健康面本体
                pass
        if paper_exchange:
            if app.state.exchange_runtime.scheduler and not app.state.exchange_runtime.leader:
                raise APIError("unavailable", "Scheduler unavailable", 503)
            return {"status": "ok", "mode": "local_paper", "exchange": True, "quotes": app.state.exchange_tape.name}
        if paper_only:
            return {"status": "ok", "mode": "local_paper"}
        return {"status": "ok"}

    # ---- Line self-description (converge-line-identity-and-keys 1.4) ----
    # MUST be registered before the SPA catch-all below: FastAPI matches in
    # registration order, and a later route loses to /{full_path:path} — the
    # production pod currently answers this path with index.html (fake green).
    if not paper_only:
        register_well_known(app)

    # ---- MCP surface (streamable HTTP, same process/port) ----
    # Mounted before the SPA fallback so /mcp is not shadowed. Local stdio
    # usage (fd_paper_trading.mcp.server via an MCP client) is unaffected.
    if mcp_asgi is not None:
        app.mount("/mcp", mcp_asgi)

    # ---- SPA static serving (production) ----
    # Only mounted when the built UI exists, so dev/tests without a build are
    # unaffected. API and /ws routes are registered above and matched first.
    dist = web_dist_dir if web_dist_dir is not None else _default_web_dist()
    if dist.is_dir():
        index = dist / "index.html"
        dist_resolved = dist.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str):
            # Never let the SPA fallback shadow the API or WebSocket surface.
            if full_path.startswith(("api/", "ws")) or full_path == "health":
                raise HTTPException(status_code=404)
            if paper_only and full_path.split("/", 1)[0] in {"mcp", ".well-known"}:
                raise HTTPException(status_code=404)
            candidate = (dist / full_path).resolve()
            try:
                candidate.relative_to(dist_resolved)
            except ValueError:
                # Path escaped the dist dir; serve index.html rather than leak.
                return FileResponse(index)
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index)

    return app
