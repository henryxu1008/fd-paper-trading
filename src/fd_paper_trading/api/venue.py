"""Attach the optional practice venue only after the local database guard passes."""

import os
from contextlib import AsyncExitStack
from uuid import uuid4

from fastapi import FastAPI
from starlette.datastructures import State

from ..rate_limit import RateLimiter
from ..paper_exchange import acceptance, site_capacity, tron_nile
from ..paper_exchange.accounting import Accounting
from ..paper_exchange.feed import ExchangeFeed
from ..paper_exchange.laboratory import Laboratory
from ..paper_exchange.order_reads import OrderReads
from ..paper_exchange.portfolio import PortfolioHistory
from ..paper_exchange.runtime import Runtime
from ..paper_exchange.writer_epoch import WriterSession
from ..paper_exchange.sweeper import ExchangeSweeper
from ..paper_exchange.tape import SYNTHETIC
from ..paper_exchange.telemetry import Telemetry, TraceRequests
from ..paper_exchange.workspace import WorkspaceLimits
from ..paper_exchange.workshop import Workshop
from ..persistence.base import ExchangeBase
from .routes import (
    exchange_accounting, exchange_admin, exchange_assistant, exchange_bots, exchange_community,
    exchange_connections, exchange_developer, exchange_discipline, exchange_identity, exchange_journal,
    exchange_nile, exchange_order_center, exchange_real_funding, exchange_research, exchange_review, exchange_security,
    exchange_social,
    exchange_strategies, exchange_support, exchange_timed_options, exchange_venues, exchange_webhooks,
    exchange_workspace, paper_exchange,
)


def attach_venue(app: FastAPI, *, public_quotes: bool, trial: bool = False, trial_quotes: bool = False) -> None:
    state = app.state
    if trial:
        from ..paper_exchange.trial_mail import TrialSettings
        from .routes import exchange_privacy, exchange_trial

        state.trial = TrialSettings.read()
        state.db.engine.sync_engine.hide_parameters = True
        state.db.session_factory.configure(info={"trial": True})
        app.include_router(exchange_privacy.router, prefix="/api/v1")
        state.trial_mail_limiter = RateLimiter(rate=1 / 60, burst=1)
        app.include_router(exchange_trial.router, prefix="/api/v1")
        app.include_router(exchange_timed_options.router, prefix="/api/v1")
    state.db.local_schemas += (ExchangeBase.metadata,)
    state.exchange_clock = lambda: int(state.paper_market_clock().timestamp())
    state.public_quotes = public_quotes
    state.exchange_tape = SYNTHETIC
    if trial_quotes:
        from ..paper_exchange.trial_quotes import TrialPublicData
        from ..paper_exchange.trial_tape import TrialTape

        if not trial or public_quotes:
            raise ValueError("Live trial quotes require an isolated trial")
        # Preserve the trial ledger's identity. Only the elected writer can pin
        # the separate quote policy, after checking for outstanding exposure.
        state.exchange_tape = TrialTape(data=TrialPublicData())
    elif public_quotes:
        from ..paper_exchange.recording import RecordedTape

        state.exchange_tape = RecordedTape()
        state.db.exchange_source = state.exchange_tape.name

    state.exchange_instance = uuid4()
    state.exchange_factor_key = os.environ.get("PAPER_TOTP_KEY")
    state.exchange_identity_key = os.environ.get("PAPER_IDENTITY_KEY")
    state.funding_nile = tron_nile.NileSettings.read(os.environ) if trial else None
    # A future approved custody integration injects this explicitly. No environment toggle opens it.
    state.real_custody = None
    state.real_funding_open = False
    state.exchange_limiter = RateLimiter(rate=5, burst=15)
    state.social_limiter = RateLimiter(rate=1, burst=12)
    state.bot_preview_limiter = RateLimiter(rate=5, burst=15)
    state.access_limiter = RateLimiter(rate=0.2, burst=10)
    state.halt_limiter = RateLimiter(rate=0.2, burst=5)
    state.developer_limiter = RateLimiter(rate=5, burst=15)
    state.developer_owner_limiter = RateLimiter(rate=10, burst=30)
    state.telemetry = Telemetry()
    # Bind capacity, recovery proofs and release checks to the same deployment.
    # The trial tape has a distinct display identity, but the ledger is unchanged.
    state.order_window = site_capacity.Window.configured(state.db.exchange_source, acceptance.identity())
    state.workspace_limits = WorkspaceLimits(pool_size=state.settings.db_pool_size)
    pool = state.workspace_limits.compute
    state.exchange_workshop = Workshop(state.telemetry, pool=pool)
    state.exchange_lab = Laboratory(state.db.session_factory, state.exchange_tape, state.telemetry, pool=pool)
    state.exchange_assistant = exchange_assistant.Assistant(state.telemetry, pool=pool)
    state.exchange_sweeper = ExchangeSweeper(app)
    state.accounting_worker = False
    state.exchange_accounting = Accounting(app)
    state.exchange_feed = ExchangeFeed(state)
    state.order_reads = OrderReads(state)
    state.portfolio_history = PortfolioHistory()
    state.exchange_runtime = Runtime(app)
    state.db.session_factory.configure(sync_session_class=WriterSession, runtime=state.exchange_runtime)
    app.add_middleware(TraceRequests, telemetry=state.telemetry)
    external = () if trial else (exchange_developer, exchange_webhooks, exchange_connections, exchange_venues)
    for module in (
        paper_exchange, exchange_workspace, exchange_social, exchange_accounting, exchange_review, exchange_security,
        exchange_admin, exchange_identity, exchange_nile, exchange_real_funding, exchange_support, exchange_strategies,
        exchange_research, exchange_bots,
        exchange_community, exchange_assistant, *external,
        exchange_journal, exchange_discipline, exchange_order_center,
    ):
        app.include_router(module.router, prefix="/api/v1")


async def start_venue(state: State, cleanup: AsyncExitStack) -> None:
    # Drain accepted work before shutting down its telemetry, including after
    # failed startup when a second scheduler cannot obtain the database lock.
    cleanup.callback(state.telemetry.provider.shutdown)
    cleanup.push_async_callback(state.exchange_assistant.drain)
    cleanup.push_async_callback(state.exchange_workshop.drain)
    cleanup.push_async_callback(state.exchange_lab.close)
    cleanup.push_async_callback(state.exchange_feed.close)
    cleanup.push_async_callback(state.order_reads.close)
    await state.exchange_runtime.start()
    cleanup.push_async_callback(state.exchange_runtime.stop)
    if ports := getattr(state, "replica_ports", ()):
        from .replica import serve_replicas

        await cleanup.enter_async_context(serve_replicas(state, ports))
