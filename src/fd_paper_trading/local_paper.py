"""Local simulator with isolated PostgreSQL and optional public, read-only quotes."""

import asyncio
import errno
import os
import secrets
import socket

import uvicorn

from . import venue_loop
from .api.app import create_app
from .config import get_settings
from .persistence.base import init_db
from .venue_runtime import read_runtime


async def serve_elected(server, scheduler, port):
    """Bind only after election. The outgoing HTTP process may still be draining."""
    scheduler.on_loss = lambda: setattr(server, "should_exit", True)
    await scheduler.wait_for_leadership()
    deadline = asyncio.get_running_loop().time() + 30
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name != "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        while scheduler.leader:
            try:
                listener.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE or asyncio.get_running_loop().time() >= deadline:
                    raise
                await asyncio.sleep(.1)
                continue
            listener.setblocking(False)
            await server.serve(sockets=[listener])
            return


def main() -> None:
    runtime = read_runtime()
    # Neither the upstream .env nor inherited admin/issuer settings belongs here.
    os.environ["FD_ADMIN_EMAILS"] = ""
    os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
    os.environ["JWT_ALGORITHM"] = "HS256"
    os.environ["JWT_ISSUER"] = "fd-paper-trading-local"
    os.environ["ACCOUNT_CURRENCY"] = "USD"
    get_settings.cache_clear()
    app = create_app(database_url=runtime.dsn, web_dist_dir=runtime.web_dist, paper_only=True,
                     paper_exchange=runtime.exchange, public_quotes=runtime.public_quotes)
    if runtime.exchange:
        app.state.exchange_factor_key = runtime.factor_key
        app.state.exchange_identity_key = runtime.identity_key
        app.state.accounting_worker = runtime.accounting_worker
        app.state.replica_ports = runtime.replica_ports

    async def run() -> None:
        try:
            trial = bool(getattr(app.state, "trial", None))
            options = {"access_log": False} if trial else {}
            config = uvicorn.Config(app, host="127.0.0.1", port=runtime.port,
                                    ws_per_message_deflate=not runtime.exchange,
                                    timeout_keep_alive=venue_loop.HTTP_IDLE_SECONDS if runtime.exchange else 5,
                                    **options)
            if trial:
                from .paper_exchange.trial_logging import install

                install()
            server = uvicorn.Server(config)
            if runtime.standby:
                # No HTTP, feeds, trading jobs or DDL before winning the lease.
                await serve_elected(server, app.state.exchange_runtime, runtime.port)
            else:
                if runtime.replica_ports:
                    # Children are tied to one lease and one boot's session keys.
                    app.state.exchange_runtime.on_loss = lambda: setattr(server, "should_exit", True)
                await init_db(app.state.db)
                await server.serve()
        finally:
            if runtime.standby:
                await app.state.exchange_runtime.stop()
            await app.state.db.engine.dispose()

    if runtime.exchange:
        venue_loop.run_server(run())
    else:
        asyncio.run(run())


if __name__ == "__main__":
    main()
