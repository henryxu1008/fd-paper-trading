"""Invite the first trial user. This command never creates or promotes an account."""
import argparse
import asyncio
import os

from ..errors import APIError
from ..persistence import base
from .deployment import trial_enabled
from .trial import invite
from .trial_mail import TrialSettings


async def issue(dsn: str, email: str) -> None:
    if not trial_enabled() or not dsn or not base.is_local_paper_database(dsn):
        raise ValueError("Select the dedicated loopback trial database")
    settings = TrialSettings.read()
    database = base.create_database(dsn)
    try:
        async with database.session_factory() as db:
            await invite(db, settings, email, admin=None)
    finally:
        await database.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(issue(os.getenv("PAPER_DATABASE_URL", ""), args.email))
    except (ValueError, APIError) as exc:
        parser.error(str(exc))
    print("Invitation sent. Register first, then grant the administrator role separately.")


if __name__ == "__main__":
    main()
