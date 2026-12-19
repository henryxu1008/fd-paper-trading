"""Local simulator with isolated PostgreSQL and optional public, read-only quotes."""

import argparse
import asyncio
import os
import secrets
from pathlib import Path

import uvicorn
from sqlalchemy.engine import make_url

from .api.app import create_app
from .config import get_settings
from .persistence.base import init_db


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=38581)
    parser.add_argument("--exchange", action="store_true", help="Enable the local multi-market paper venue")
    parser.add_argument("--public-quotes", action="store_true", help="Read public prices in a separate practice venue")
    args = parser.parse_args()

    dsn = os.environ.get("PAPER_DATABASE_URL", "")
    if not dsn:
        parser.error("Set PAPER_DATABASE_URL to a dedicated local PostgreSQL database")
    url = make_url(dsn)
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or url.query
        or url.database != "paper_trading_local"
        or not url.port
    ):
        parser.error("Use an explicit loopback PostgreSQL DSN for paper_trading_local")

    root = Path(__file__).resolve().parents[2]
    dist = root / "web" / ("dist-exchange" if args.exchange else "dist")
    if not (dist / "index.html").is_file():
        mode = "paper-exchange" if args.exchange else "local-paper"
        parser.error(f"Build web first: npm run build -- --mode {mode}")
    # Neither the upstream .env nor inherited admin/issuer settings belongs here.
    os.environ["FD_ADMIN_EMAILS"] = ""
    os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
    os.environ["JWT_ALGORITHM"] = "HS256"
    os.environ["JWT_ISSUER"] = "fd-paper-trading-local"
    os.environ["ACCOUNT_CURRENCY"] = "USD"
    get_settings.cache_clear()
    app = create_app(database_url=dsn, web_dist_dir=dist, paper_only=True, paper_exchange=args.exchange,
                     public_quotes=args.public_quotes)

    async def run() -> None:
        try:
            await init_db(app.state.db)
            config = uvicorn.Config(app, host="127.0.0.1", port=args.port)
            await uvicorn.Server(config).serve()
        finally:
            await app.state.db.engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
