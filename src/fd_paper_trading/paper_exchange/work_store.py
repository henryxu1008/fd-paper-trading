"""Pinned PgQueuer namespace for the isolated exchange. Never take table names or DSNs from queue settings."""
from datetime import timedelta

from pgqueuer.adapters.persistence.queries import Queries
from pgqueuer.domain.settings import DBSettings, Durability
from pgqueuer.ports.repository import EntrypointExecutionParameter

# Separate the migration exclusion lock from the elected API's session lock.
LEADER = 0x46445041504552
MIGRATE = LEADER + 1
WORKERS = LEADER + 2
AUDIT = "wallet_reconcile"
STALE = timedelta(seconds=60)


class VenueQueueSettings(DBSettings):
    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        return (init_settings,)


SETTINGS = VenueQueueSettings(db_schema="exchange_work", prefix="fd_", durability=Durability.durable)
TASKS = {AUDIT: EntrypointExecutionParameter(concurrency_limit=0)}


async def queries(connection):
    # Share the running SQLAlchemy transaction. Never open a second queue
    # transaction for the receipt of a task that has not committed yet.
    raw = await connection.get_raw_connection()
    return Queries.from_asyncpg_connection(raw.driver_connection, settings=SETTINGS)
