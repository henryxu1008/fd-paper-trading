"""Async database engine, session factory, and schema bootstrap."""

from dataclasses import dataclass

from sqlalchemy import MetaData
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


def is_local_paper_database(dsn: str) -> bool:
    url = make_url(dsn)
    return (
        url.drivername == "postgresql+asyncpg"
        and url.host in {"127.0.0.1", "localhost", "::1"}
        and url.database == "paper_trading_local"
        and bool(url.port)
        and not url.query
    )


class Base(DeclarativeBase):
    """Only the common tables managed by Alembic belong to this metadata."""


class LocalExerciseBase(DeclarativeBase):
    """Classic loopback-only scenario tables."""


class ExchangeBase(DeclarativeBase):
    """Automatic loopback-only exchange, independent of the classic exercise."""


@dataclass
class Database:
    """Container for an async engine and its session factory."""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    local_schemas: tuple[MetaData, ...] = ()
    exchange_source: str = "local_synthetic"


def create_database(
    database_url: str,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> Database:
    """Create a ``Database`` bound to ``database_url``.

    Let the aiosqlite dialect select StaticPool for in-memory databases and
    independent connections for files. Forcing a single connection on a file
    lets one session roll back another session's transaction. Explicit pool
    sizing applies only to Postgres.
    """
    is_sqlite = database_url.startswith("sqlite")
    connect_args: dict = {}
    kwargs: dict = {}
    if is_sqlite:
        connect_args["check_same_thread"] = False
    else:
        if pool_size is not None:
            kwargs["pool_size"] = pool_size
        if max_overflow is not None:
            kwargs["max_overflow"] = max_overflow

    engine = create_async_engine(
        database_url,
        echo=False,
        connect_args=connect_args,
        **kwargs,
    )
    return Database(
        engine=engine,
        session_factory=async_sessionmaker(engine, expire_on_commit=False),
    )


async def init_db(database: Database) -> None:
    """Bootstrap shared tables first, then the local schemas explicitly enabled for this DB."""
    async with database.engine.begin() as conn:
        if ExchangeBase.metadata in database.local_schemas:
            from ..paper_exchange.migrate import check_bootstrap, current, migrate, serialize

            # All check-first DDL, including shared tables, races on first boot.
            await serialize(conn)
            # Bootstrap only unversioned stores. A normal restart must never
            # re-run legacy ALTERs or backfills against an active scheduler.
            if await current(conn) is not None:
                await migrate(conn, database.exchange_source)
                return
            await check_bootstrap(conn, database.exchange_source)
        elif conn.dialect.name == "postgresql" and is_local_paper_database(str(conn.engine.url)):
            from ..paper_exchange.migrate import guard_classic

            await guard_classic(conn)
        await conn.run_sync(Base.metadata.create_all)
        if LocalExerciseBase.metadata in database.local_schemas and ExchangeBase.metadata not in database.local_schemas:
            # Classic local paper has no Alembic marker. create_all skips existing tables.
            from .order_lineage import install_unversioned

            await conn.run_sync(install_unversioned)
        for schema in database.local_schemas:
            await conn.run_sync(schema.create_all)
        if ExchangeBase.metadata in database.local_schemas:
            from ..paper_exchange.schema import upgrade

            await upgrade(conn, database.exchange_source)
            await migrate(conn, database.exchange_source)
