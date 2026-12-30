"""Exercise launcher configuration without a real database or listening socket."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.fernet import Fernet

from fd_paper_trading import local_paper
from fd_paper_trading.paper_exchange import observer
from fd_paper_trading.venue_runtime import read_runtime

DSN = "postgresql+asyncpg://demo:private-value@127.0.0.1:38982/paper_trading_local"
POSIX = pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")


@pytest.mark.parametrize("alerts", [[], ["worker"], ["database"]])
async def test_observer_first_scrape_includes_all_labeled_alerts(monkeypatch, alerts):
    """Sample at the instant the HTTP listener opens, before any later poll."""
    opened, first, server = asyncio.Event(), {}, Mock()

    def listen(port, *, addr, registry):
        assert addr == "127.0.0.1" and port == 9124
        for code in observer.REASONS:
            first[code] = registry.get_sample_value("paper_service_alert", {"reason": code})
        first["processed"] = registry.get_sample_value("paper_checks", {"outcome": "processed"})
        opened.set()
        return server, None

    monkeypatch.setattr(observer, "poll", AsyncMock(return_value={"alerts": alerts, "processed": 7}))
    monkeypatch.setattr(observer, "start_http_server", listen)
    task = asyncio.create_task(observer.watch(None, "local_synthetic", port=9124))
    try:
        await asyncio.wait_for(opened.wait(), timeout=5)
        assert first == {**{code: int(code in alerts) for code in observer.REASONS}, "processed": 7}
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    server.shutdown.assert_called_once()
    server.server_close.assert_called_once()


@pytest.fixture
def config(tmp_path):
    for folder in ("web/dist", "web/dist-exchange", "bundle"):
        dist = tmp_path / folder
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("demo")
    return {"PAPER_DATABASE_URL": DSN}


def test_default_paths_explicit_overrides_and_secret_redaction(tmp_path, config):
    classic = read_runtime([], environ=config, root=tmp_path)
    assert classic.port == 38581 and classic.web_dist == tmp_path / "web/dist"
    key = Fernet.generate_key().decode()
    config.update(PAPER_TOTP_KEY=key, PAPER_PORT="39991", PAPER_WEB_DIST=str(tmp_path / "bundle"))
    venue = read_runtime(["--exchange"], environ=config)
    assert venue.web_dist == tmp_path / "bundle" and venue.port == 39991 and venue.factor_key == key
    assert key not in repr(venue) and "private-value" not in repr(venue)
    args = ["--exchange", "--public-quotes", "--web-dist", str(tmp_path / "web/dist-exchange"), "--port", "39081"]
    public = read_runtime(args, environ=config)
    assert public.port == 39081 and public.public_quotes and public.web_dist == tmp_path / "web/dist-exchange"


@pytest.mark.parametrize("args", [["--port", "0"], ["--port", "65536"], ["--public-quotes"], ["--host", "0.0.0.0"]])
def test_reject_invalid_runtime_arguments(config, tmp_path, args):
    with pytest.raises(SystemExit):
        read_runtime(args, environ=config, root=tmp_path)


@pytest.mark.parametrize("dsn", [
    DSN.replace("127.0.0.1", "example.invalid"),
    DSN.replace("paper_trading_local", "other"),
    DSN + "?host=example.invalid",
    DSN.replace(":38982", ":bad"),
    "private-value",
])
def test_reject_other_databases_without_disclosing_url(config, tmp_path, dsn, capsys):
    config["PAPER_DATABASE_URL"] = dsn
    with pytest.raises(SystemExit):
        read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert "private-value" not in capsys.readouterr().err


def test_missing_or_ambiguous_factor_file_is_not_created(config, tmp_path, capsys):
    venue = read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert not venue.factor_key and venue.web_dist == tmp_path / "web/dist-exchange"
    path = tmp_path / "no-key"
    config.update(PAPER_TOTP_KEY_FILE=str(path))
    with pytest.raises(SystemExit):
        read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert not path.exists()
    assert read_runtime([], environ=config, root=tmp_path).factor_key is None
    key = Fernet.generate_key().decode()
    config.update(PAPER_TOTP_KEY=key)
    with pytest.raises(SystemExit):
        read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert key not in capsys.readouterr().err


@POSIX
@pytest.mark.parametrize("mode", [0o400, 0o600])
def test_persisted_key_survives_restart(config, tmp_path, mode):
    key = Fernet.generate_key()
    path = tmp_path / "key"
    path.write_bytes(key + b"\n")
    path.chmod(mode)
    config["PAPER_TOTP_KEY_FILE"] = str(path)
    first = read_runtime(["--exchange"], environ=config, root=tmp_path)
    second = read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert first.factor_key == second.factor_key == key.decode()
    assert "PAPER_TOTP_KEY" not in config
    assert key.decode() not in repr(first)


@POSIX
@pytest.mark.parametrize("case", ["world", "group", "web", "symlink", "hardlink", "directory", "fifo", "invalid"])
def test_unsafe_factor_files_rejected(config, tmp_path, case, capsys):
    path = tmp_path / "key"
    key = Fernet.generate_key()
    path.write_bytes(key)
    path.chmod(0o600)
    if case in ("world", "group"):
        path.chmod(0o604 if case == "world" else 0o640)
    elif case == "web":
        path = path.rename(tmp_path / "web/dist-exchange/key")
    elif case == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        path = link
    elif case == "hardlink":
        (tmp_path / "web/dist-exchange/link").hardlink_to(path)
    elif case == "directory":
        path = tmp_path
    elif case == "fifo":
        path = tmp_path / "pipe"
        os.mkfifo(path, 0o600)
    else:
        path.write_bytes(b"!" * 44)
    config["PAPER_TOTP_KEY_FILE"] = str(path)
    with pytest.raises(SystemExit):
        read_runtime(["--exchange"], environ=config, root=tmp_path)
    assert key.decode() not in capsys.readouterr().err


@pytest.mark.parametrize("trial", [False, True])
def test_main_keeps_loopback_and_rotates_only_session_secret(config, tmp_path, monkeypatch, trial):
    from fd_paper_trading.paper_exchange import trial_logging

    install = Mock()
    monkeypatch.setattr(trial_logging, "install", install)
    runtime = read_runtime(["--exchange"], environ={**config, "PAPER_TOTP_KEY": Fernet.generate_key().decode()},
                           root=tmp_path)
    state = SimpleNamespace(db=SimpleNamespace(engine=SimpleNamespace(dispose=AsyncMock())))
    if trial:
        state.trial = object()
    app = SimpleNamespace(state=state)
    server = Mock(return_value=SimpleNamespace(serve=AsyncMock()))
    uv_config = Mock()
    factory = Mock(return_value=app)
    monkeypatch.setattr(local_paper, "read_runtime", lambda: runtime)
    monkeypatch.setattr(local_paper, "create_app", factory)
    monkeypatch.setattr(local_paper, "init_db", AsyncMock())
    monkeypatch.setattr(local_paper, "get_settings", Mock())
    monkeypatch.setattr(local_paper.uvicorn, "Server", server)
    monkeypatch.setattr(local_paper.uvicorn, "Config", uv_config)
    for name in ("JWT_SECRET", "FD_ADMIN_EMAILS", "ACCOUNT_CURRENCY", "JWT_ALGORITHM", "JWT_ISSUER"):
        monkeypatch.setenv(name, "inherited")
    local_paper.main()
    first = os.environ["JWT_SECRET"]
    local_paper.main()
    assert first != "inherited" and os.environ["JWT_SECRET"] != first
    assert os.environ["FD_ADMIN_EMAILS"] == ""
    assert state.exchange_factor_key == runtime.factor_key
    factory.assert_called_with(database_url=DSN, web_dist_dir=runtime.web_dist, paper_only=True,
                               paper_exchange=True, public_quotes=False)
    uv_config.assert_called_with(app, host="127.0.0.1", port=38581, ws_per_message_deflate=False,
                                 timeout_keep_alive=45, **({"access_log": False} if trial else {}))
    assert install.call_count == (2 if trial else 0)
    assert state.db.engine.dispose.await_count == 2


@pytest.mark.parametrize("args", [
    [], ["--exchange", "--public-quotes"], ["--exchange", "--port", "39001"],
    ["--exchange", "--replica-port", "39001"], ["--exchange", "--replica-port", "0"],
    ["--exchange", "--replica-port", "65536"],
])
def test_replicas_require_distinct_local_synthetic_ports(tmp_path, config, args):
    with pytest.raises(SystemExit):
        read_runtime([*args, "--replica-port", "39001"], environ=config, root=tmp_path)
    valid = ["--exchange", "--standby", "--replica-port", "39001", "--replica-port", "39002"]
    assert read_runtime(valid, environ=config, root=tmp_path).replica_ports == (39001, 39002)
