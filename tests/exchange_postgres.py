"""Isolated, committed PostgreSQL state for each paper venue test.

Every worker builds a migrated, user-free template from template0. Never
copy from, connect to, or drop the configured paper_trading_local database.
The application, scheduler, queue and restart tests all use the same clone
within one case; wrapping a test in a transaction would hide real commits.
"""
import os
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
import pytest_asyncio
from psycopg import sql
from sqlalchemy.engine import make_url

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange import helpdesk, migrate
from fd_paper_trading.persistence import base


@contextmanager
def _clone(admin, base_url, name, template):
    target = sql.Identifier(name)
    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(target, sql.Identifier(template)))
    try:
        yield base_url.set(database=name)
    finally:
        # CREATE must succeed before this cleanup can run. Names are generated
        # internally and never taken from the host configuration.
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(target))


@contextmanager
def _allow_clone(url):
    # Both the app factory and the migration runner enforce the fixed
    # production name. Only the current clone is added in tests. Migrations
    # see SQLAlchemy's password-masked URL. Production checks are unchanged.
    guard = base.is_local_paper_database
    dsn = url.render_as_string(hide_password=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(base, "is_local_paper_database", lambda value: value in (dsn, str(url)) or guard(value))
        patch.setattr(migrate, "is_local_paper_database", lambda value: value == str(url) or guard(value))
        yield dsn


@pytest_asyncio.fixture(scope="session")
async def exchange_template():
    configured = os.environ.get("FD_EXCHANGE_TEST_URL")
    if not configured:
        if os.environ.get("FD_EXCHANGE_TEST_REQUIRED") == "1":
            pytest.fail("CI requires a disposable PostgreSQL service for the paper exchange")
        pytest.skip("Run scripts/test-paper-exchange.ps1 for the dedicated PostgreSQL tests")
    if not base.is_local_paper_database(configured):
        pytest.fail("Expected a dedicated loopback PostgreSQL test service")
    url = make_url(configured)
    seed, worker_db = "fd_seed_" + uuid4().hex, "fd_test_" + uuid4().hex
    with psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                         dbname="postgres", autocommit=True, connect_timeout=5) as admin:
        with _clone(admin, url, seed, "template0") as template:
            with _allow_clone(template) as dsn, pytest.MonkeyPatch.context() as defaults:
                defaults.delenv("FD_TRIAL_ENABLED", raising=False)
                app = create_app(database_url=dsn, paper_exchange=True, paper_only=True)
                try:
                    await base.init_db(app.state.db)
                finally:
                    await app.state.exchange_lab.close()
                    app.state.telemetry.provider.shutdown()
                    await app.state.db.engine.dispose()
            # Expose only a factory for this worker's disposable database.
            # Setup failures must leave the next case free to reuse the name.
            @contextmanager
            def fresh(*, empty=False):
                source = "template0" if empty else seed
                with _clone(admin, url, worker_db, source) as target, _allow_clone(target) as test_url:
                    yield test_url

            yield fresh


@pytest.fixture
def empty_exchange_database_url(exchange_template, monkeypatch):
    """An unbound database for first boot, including trial-only provisioning."""
    with exchange_template(empty=True) as dsn:
        monkeypatch.setattr(helpdesk, "_migrated", False)
        yield dsn


@pytest.fixture
def exchange_database_url(exchange_template, monkeypatch):
    # Django configures a single DSN per process. Keep that random worker
    # name stable, but give every case a newly created database and schema.
    with exchange_template() as dsn:
        monkeypatch.setattr(helpdesk, "_migrated", False)
        yield dsn
