"""HTTP polling must not share an uncommitted transaction with background work."""

import pytest


@pytest.fixture
def app_database_url(tmp_path):
    # The in-memory SQLite StaticPool uses one connection. A read-only API
    # request can then roll back the runner's savepoints, cursor or equity rows.
    # Use one temporary file per test and let SQLAlchemy pool its connections.
    return "sqlite+aiosqlite:///" + (tmp_path / "e2e.db").as_posix()
