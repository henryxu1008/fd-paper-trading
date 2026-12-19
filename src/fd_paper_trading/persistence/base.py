"""Async database engine, session factory, and schema bootstrap."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


@dataclass
class Database:
    """Container for an async engine and its session factory."""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]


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
    """Create all tables. Used for SQLite/tests and first-run bootstrapping."""
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
