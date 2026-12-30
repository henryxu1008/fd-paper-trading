"""Loopback read-only dispatchers. No command router, migration or scheduler."""
import asyncio
import errno
import logging
import multiprocessing
import os
import socket
from contextlib import AsyncExitStack, asynccontextmanager
from time import perf_counter, time
from uuid import UUID

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .. import venue_loop
from ..auth.dependencies import RequestIdentity
from ..errors import APIError
from ..paper_exchange import access, command_receipts
from ..paper_exchange.feed import ExchangeFeed
from ..paper_exchange.order_reads import ReplicaReceipts
from ..paper_exchange.replication import Replication
from ..paper_exchange.supervision import CHECK_LEASE
from ..paper_exchange.tape import SYNTHETIC
from ..paper_exchange.telemetry import Telemetry
from ..paper_exchange.workspace import WorkspaceLimits
from ..persistence import base
from .errors import api_error_handler
from .routes import paper_exchange
from .routes.exchange_security import DB, private

log = logging.getLogger(__name__)
HTTP_IDLE_SECONDS = venue_loop.HTTP_IDLE_SECONDS


async def _receipt(request: Request, request_id: UUID):
    state = request.app.state
    if not state.replication.leader:
        raise APIError("unavailable", "Writer lease unavailable", 503)
    proof = RequestIdentity(request)
    identity = proof.identity
    if identity is None:
        raise APIError("unauthorized", "Session expired", 401)
    result = await state.receipts.lookup(*identity, request_id)
    if not state.replication.leader:
        raise APIError("unavailable", "Writer lease unavailable", 503)
    if result is None or result.expires <= access.now() or not proof.valid(request):
        raise APIError("unauthorized", "Session expired", 401)
    return command_receipts.status(identity[0], request_id, result.entry)


async def _current(request: Request, db: DB):
    bus = request.app.state.replication
    if not bus.leader or not await db.scalar(CHECK_LEASE, {"lease": bus.lease}):
        raise APIError("unavailable", "Writer lease unavailable", 503)


@asynccontextmanager
async def _lifespan(app):
    state = app.state
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(state.db.engine.dispose)
        cleanup.callback(state.telemetry.provider.shutdown)
        cleanup.push_async_callback(state.exchange_feed.close)
        cleanup.push_async_callback(state.receipts.close)
        await state.replication.start()
        cleanup.push_async_callback(state.replication.close)
        yield


def create_replica(database_url: str, *, instance: UUID, lease: UUID) -> FastAPI:
    """Build an explicit allowlist, independent of future changes to writer routes."""
    if not base.is_local_paper_database(database_url) or not isinstance(instance, UUID) or not isinstance(lease, UUID):
        raise ValueError("Local practice database, active instance and lease required")
    app = FastAPI(lifespan=_lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    state = app.state
    engine = create_async_engine(database_url, pool_size=8, max_overflow=0, connect_args={
        "server_settings": {"default_transaction_read_only": "on", "default_transaction_isolation": "repeatable read"}
    })
    sessions = async_sessionmaker(engine, expire_on_commit=False, info={"replica_lease": lease})
    state.db = base.Database(engine, sessions)
    state.exchange_instance = instance
    state.exchange_clock = lambda: int(time())
    state.exchange_tape = SYNTHETIC
    state.exchange_replica = True
    state.public_quotes = False
    state.workspace_limits = WorkspaceLimits()
    state.telemetry = Telemetry()
    state.exchange_feed = ExchangeFeed(state)
    state.exchange_runtime = state.replication = Replication(state, lease)
    app.add_exception_handler(APIError, api_error_handler)
    state.receipts = ReplicaReceipts(state)
    app.add_api_websocket_route("/api/v1/exchange/stream", paper_exchange.stream)
    app.add_api_route("/api/v1/exchange/commands/{request_id}", _receipt,
                      methods=["GET"], response_model=dict, dependencies=[Depends(private)])

    @app.get("/health", dependencies=[Depends(_current)])
    async def health():
        return {"status": "ok", "mode": "read_replica", "quotes": SYNTHETIC.name,
                "received": state.replication.received, "reconnects": state.replication.reconnects}

    return app


def _serve(listener, url, instance, lease, clock):
    app = create_replica(url, instance=instance, lease=lease)
    if clock is not None:
        tick, epoch = clock
        app.state.exchange_clock = lambda: tick + int(perf_counter() - epoch)
    config = uvicorn.Config(app, host="127.0.0.1", access_log=False, log_level="warning",
                            ws_per_message_deflate=False, timeout_graceful_shutdown=3,
                            timeout_keep_alive=HTTP_IDLE_SECONDS)

    from ..paper_exchange.deployment import trial_enabled

    if trial_enabled():
        from ..paper_exchange.trial_logging import install

        app.state.db.engine.sync_engine.hide_parameters = True
        install()

    async def run():
        server = uvicorn.Server(config)
        parent = multiprocessing.parent_process()

        async def retire_orphan():
            # A forced parent exit bypasses the supervisor's finally block.
            # Close the inherited port so a standby can take it over.
            while parent.is_alive():
                await asyncio.sleep(.25)
            server.should_exit = True

        watcher = asyncio.create_task(retire_orphan())
        try:
            await server.serve(sockets=[listener])
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    venue_loop.run_server(run())


async def _ready(workers):
    async with asyncio.timeout(60), httpx.AsyncClient(trust_env=False, timeout=2) as client:
        for port, child in workers.items():
            while child.is_alive():
                try:
                    response = await client.get(f"http://127.0.0.1:{port}/health")
                    if response.is_success and response.json().get("mode") == "read_replica":
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(.15)
            else:
                raise RuntimeError("Replica startup failed")


async def _stop(child):
    if child.is_alive():
        child.terminate()
        await asyncio.to_thread(child.join, 5)
    if child.is_alive():
        child.kill()
    await asyncio.to_thread(child.join, 3)


@asynccontextmanager
async def serve_replicas(state, ports, *, clock=None):
    """Start after election. Spawn isolates event loops, sessions and pool lifetimes."""
    runtime = state.exchange_runtime
    if (state.public_quotes or not runtime.leader or not 1 <= len(ports) <= 6
            or getattr(state, "replication", None) is not None):
        raise ValueError("One elected synthetic writer and 1-6 read replicas required")
    context = multiprocessing.get_context("spawn")
    lease = runtime.lease
    url = state.db.engine.url.render_as_string(hide_password=False)
    workers = {}

    def launch(port):
        # Every generation gets a fresh socket. A Windows socket associated
        # with a terminated child's IOCP cannot be attached to a new loop.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            sock.setblocking(False)
            child = context.Process(target=_serve, args=(sock, url, state.exchange_instance,
                                                          lease, clock), daemon=True)
            child.start()
            workers[sock.getsockname()[1]] = child

    async def watch():
        while runtime.leader and runtime.lease == lease:
            await asyncio.sleep(1)
            for port, child in list(workers.items()):
                if not child.is_alive() and runtime.lease == lease:
                    child.join()
                    log.warning("Restarting an exited practice read replica")
                    try:
                        launch(port)
                    except OSError:
                        log.warning("Read replica restart unavailable, retrying")

    async with AsyncExitStack() as cleanup:
        bus = Replication(state, lease, writer=True)
        await bus.start()
        state.replication = bus
        cleanup.callback(setattr, state, "replication", None)
        cleanup.push_async_callback(bus.close)
        monitor = None
        try:
            async with asyncio.timeout(15):
                for port in ports:
                    while runtime.lease == lease:
                        try:
                            launch(port)
                            break
                        except OSError as exc:
                            # The outgoing lease holder may still be draining.
                            if exc.errno != errno.EADDRINUSE or runtime.on_loss is None:
                                raise
                            await asyncio.sleep(.2)
                    else:
                        raise RuntimeError("Writer retired during startup")
            await _ready(workers)
            monitor = asyncio.create_task(watch())
            with state.workspace_limits.with_readers():
                yield workers
        finally:
            if monitor:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
            await asyncio.gather(*(_stop(child) for child in workers.values()))
