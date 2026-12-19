"""Local simulator with isolated PostgreSQL and optional public, read-only quotes."""

import asyncio
import os
import secrets

import uvicorn

from .api.app import create_app
from .config import get_settings
from .persistence.base import init_db
from .venue_runtime import read_runtime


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

    async def run() -> None:
        try:
            await init_db(app.state.db)
            config = uvicorn.Config(app, host="127.0.0.1", port=runtime.port)
            await uvicorn.Server(config).serve()
        finally:
            await app.state.db.engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
