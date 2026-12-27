"""Grant or remove a role for an existing account in the selected local venue."""

import argparse
import asyncio
import os

from sqlalchemy import select

from ..persistence.base import create_database, is_local_paper_database
from .account_lifecycle import set_admin
from .models import VenueConfig


async def change(dsn: str, email: str, grant: bool, public_quotes: bool) -> None:
    if not dsn or not is_local_paper_database(dsn):
        raise ValueError("Select a dedicated loopback paper_trading_local database")
    db = create_database(dsn)
    try:
        async with db.session_factory() as session:
            if await session.scalar(select(VenueConfig.source)) != ("public" if public_quotes else "local_synthetic"):
                raise ValueError("Quote source mismatch. No role changed.")
            await set_admin(session, email, grant)
    finally:
        await db.engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--public-quotes", action="store_true")
    role = parser.add_mutually_exclusive_group(required=True)
    role.add_argument("--grant", action="store_true")
    role.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(change(os.environ.get("PAPER_DATABASE_URL", ""), args.email, args.grant, args.public_quotes))
    except ValueError as err:
        parser.error(str(err))
    print("Role updated. Sessions, API tokens and recovery codes revoked. Sign in again.")


if __name__ == "__main__":
    main()
