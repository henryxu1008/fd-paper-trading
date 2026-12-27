"""Exercise the test boundary using the same PostgreSQL factory as the venue."""
from contextlib import nullcontext

import psycopg
import pytest
from sqlalchemy.engine import make_url

from fd_paper_trading.paper_exchange import access, migrate
from fd_paper_trading.persistence import base
from test_paper_exchange import NOW, ScenarioClock


def test_failed_case_leaves_no_commits_or_migration_marker_in_next_case(exchange_template):
    for first in (True, False):
        with pytest.raises(InterruptedError, match="after commit") if first else nullcontext():
            with exchange_template() as dsn:
                url = make_url(dsn)
                assert url.database.startswith("fd_test_")
                assert base.is_local_paper_database(dsn)
                assert migrate.is_local_paper_database(str(url))
                for other in [url.set(database="fd_test_other"), url.set(host="192.0.2.1")]:
                    assert not base.is_local_paper_database(other.render_as_string(hide_password=False))
                    assert not migrate.is_local_paper_database(str(other))
                with psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                                     dbname=url.database, autocommit=True) as db:
                    assert db.execute("SELECT version_num FROM exchange_schema_version").fetchone() == (migrate.HEAD,)
                    assert db.execute("SELECT count(*) FROM users").fetchone() == (0,)
                    assert db.execute("SELECT count(*) FROM exchange_work.fd_pgqueuer").fetchone() == (0,)
                    assert db.execute("SELECT to_regclass('interrupted_batch')").fetchone() == (None,)
                    if first:
                        db.execute("CREATE TABLE interrupted_batch (id integer)")
                        db.execute("UPDATE exchange_schema_version SET version_num = 'interrupted'")
                        raise InterruptedError("after commit")
        assert not base.is_local_paper_database(dsn)
        assert not migrate.is_local_paper_database(str(url))


def test_market_and_access_time_can_advance_independently(monkeypatch):
    market = ScenarioClock()
    actual = access.now
    with monkeypatch.context() as patch:
        authorization = market.freeze_access(patch, at=NOW + 60)
        assert market.advance(86400) == NOW + 86400
        assert access.now() == NOW + 60
        authorization.advance(5)
        assert access.now() == NOW + 65 and market() == NOW + 86400
        with pytest.raises(ValueError):
            market.advance(-1)
    assert access.now is actual
