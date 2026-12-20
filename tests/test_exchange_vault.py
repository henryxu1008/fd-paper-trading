"""The OS keychain and venue transports are replaced before any wizard or refresh can run."""
import json
import sys
import time
from uuid import UUID, uuid4

import pytest
from keyring.backend import KeyringBackend

from fd_paper_trading.paper_exchange import vault_cli, vault_runtime as runtime, vault_store as store
from fd_paper_trading.paper_exchange.runtime import Runtime
from fd_paper_trading.paper_exchange.vault_admin import publish
from fd_paper_trading.paper_exchange.vault_store import Profile, VaultError
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_config import accounts
from test_exchange_connections import OKX, call, intent, remote
from test_exchange_venue_accounts import configure
from test_exchange_venue_execution import PASSWORD, PATH, YES, account, armed, desk, page, post, rehearse, ticket
from test_paper_exchange import user, venue, wallet


class Memory(KeyringBackend):
    priority = 0

    def __init__(self):
        self.data = {}
        self.locked = False
        self.fail_on = None

    def get_password(self, service, username):
        assert username == store.USER
        if self.locked:
            raise RuntimeError("dummy-secret")
        return self.data.get(service)

    def set_password(self, service, username, password):
        assert username == store.USER
        if len(self.data) == self.fail_on or self.locked:
            raise RuntimeError(password)
        self.data[service] = password

    def delete_password(self, service, username):
        assert username == store.USER
        if self.locked:
            raise RuntimeError("dummy-secret")
        del self.data[service]


@pytest.fixture(autouse=True)
def memory(tmp_path, monkeypatch):
    backend = Memory()
    monkeypatch.setattr(store, "native", lambda: backend)
    monkeypatch.setattr(store, "location", lambda mode: tmp_path / "vault" / f"{mode}.json")
    runtime.clear()
    yield backend
    runtime.clear()


def external(owner=None, **changes):
    return Profile(**(dict(id="desk", owner=owner or uuid4(), venue="okx", uid="123456789",
                           trade=True, max_order="100", max_daily="150") | changes))


def pair(prefix="dummy"):
    return [(f"{prefix}-{role}-key", f"{prefix}-{role}-secret", f"{prefix}-{role}-pass") for role in ("r", "w")]


async def test_atomic_rotation_rollback_compare_and_revoke(memory, monkeypatch, caplog):
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    old, = publish("public", external(), inputs=pair()).profiles
    assert await runtime.refresh(True) == (1, 0)
    first, = accounts(old.owner)
    assert first._read == pair()[0] and first._write == pair()[1]
    assert not accounts(uuid4())
    assert "dummy" not in repr(first) + first.model_dump_json() + repr(runtime.sessions())
    await runtime.refresh(True)
    assert accounts(old.owner)[0].key_id() == first.key_id()
    memory.fail_on = 3  # fail after writing one new slot
    with pytest.raises(VaultError, match="^unavailable$") as exc:
        publish("public", old, previous=old, inputs=pair("new"))
    assert not exc.value.__context__ and len(memory.data) == 2
    assert store.load("public").profiles == (old,)
    memory.fail_on = None
    rotated, = publish("public", old, previous=old, inputs=pair("new")).profiles
    assert not accounts(old.owner)[0].has_reader  # invalidate immediately, before next refresh
    assert not any(slot in memory.data for slot in old.slots("public"))
    with pytest.raises(VaultError, match="conflict"):
        publish("public", old, previous=old)
    await runtime.refresh(True)
    active, = accounts(old.owner)
    assert active.binding == first.binding and active.key_id() != first.key_id()
    assert (active._read, active._write) == tuple(pair("new"))
    assert first._read == pair()[0] and first._write == pair()[1]
    memory.locked = True
    result = publish("public", rotated, previous=rotated)
    assert result.cleanup == (rotated,)
    inactive, = accounts(old.owner)
    assert not inactive.has_reader and not inactive.can_write
    assert inactive.key_status()["status"] == "revoked"
    assert [e["action"] for e in inactive.key_status()["events"]] == ["revoked", "rotated", "created"]
    assert await runtime.refresh(True) == (1, 0)
    memory.locked = False
    assert not publish("public").cleanup and not memory.data
    output = caplog.text + store.location("public").read_text() + str(exc.value)
    assert all(value not in output for row in pair() + pair("new") for value in row)


async def test_fail_closed_on_lease_loss_expiry_and_policy_edits(memory, monkeypatch):
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    now = int(time.time())
    p, = publish("public", external(expires_at=now + 3600), inputs=pair()).profiles
    with monkeypatch.context() as m:
        start = 50.0015
        clock = start
        m.setattr(runtime, "monotonic", lambda: clock)
        await runtime.refresh(True)
        first, = accounts(p.owner)
        clock = start + runtime.MAX_AGE - 0.000001
        assert accounts(p.owner)[0].has_reader
        clock = start + runtime.MAX_AGE
        assert not accounts(p.owner)[0].has_reader
        await runtime.refresh(True)
        assert first.key_id() != accounts(p.owner)[0].key_id()
    memory.locked = True
    assert await runtime.refresh(True) == (1, 1)
    assert accounts(p.owner)[0].key_status()["status"] == "unavailable"
    memory.locked = False
    await runtime.refresh(True)
    with monkeypatch.context() as m:
        m.setattr(store.time, "time", lambda: now + 3600)
        assert accounts(p.owner)[0].key_status()["status"] == "expired"
        assert not accounts(p.owner)[0].can_write
    path = store.location("public")
    path.write_text(path.read_text().replace('"allow_auto": false', '"allow_auto": true'))
    assert not accounts(p.owner)[0].has_reader
    assert await runtime.refresh(True) == (1, 1)
    assert accounts(p.owner)[0].key_status()["status"] == "missing"
    assert await runtime.refresh(False) == (0, 1)
    path.write_text('{"profiles":[],"profiles":[]}')
    with pytest.raises(VaultError, match="configuration"):
        store.load("public")


async def test_slow_unlock_crossing_a_lease_cannot_restore_an_execution_grant(memory, monkeypatch):
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    p, = publish("public", external(), inputs=pair()).profiles
    now = [0]
    monkeypatch.setattr(runtime, "monotonic", lambda: now[0])
    await runtime.refresh(True)
    old, = accounts(p.owner)
    now[0] = 15
    read = runtime._read

    def slow(*args):
        now[0] = runtime.MAX_AGE + 1
        assert not accounts(p.owner)[0].has_reader
        return read(*args)

    monkeypatch.setattr(runtime, "_read", slow)
    assert await runtime.refresh(True) == (1, 0)
    renewed, = accounts(p.owner)
    assert renewed.has_reader and renewed.key_id() != old.key_id()


def test_only_valid_scoped_distinct_credentials_are_published(memory):
    p = external()
    for mode, inputs in (("practice", pair()), ("public", pair()[:1]), ("public", [pair()[0]] * 2),
                         ("public", [("bad\n", "s", "p"), pair()[0]])):
        with pytest.raises(VaultError):
            publish(mode, p, inputs=inputs)
        assert not memory.data
    publish("public", p, inputs=pair())
    with pytest.raises(VaultError, match="duplicate"):
        publish("public", Profile(id="okx", venue="okx", owner=uuid4()), inputs=pair()[:1])
    with pytest.raises(VaultError, match="configuration"):
        publish("public", external(), inputs=pair("other"))
    assert len(memory.data) == 2


def test_wizard_cli_no_redirect_or_argument_echo(memory, monkeypatch, capsys):
    uid = uuid4()
    argv = ["cli", "--owner", str(uid), "--mode", "practice"]
    monkeypatch.setattr(sys, "argv", argv + ["dummy-secret"])
    with pytest.raises(SystemExit):
        vault_cli.main()
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert vault_cli.main() == 2
    outputs = capsys.readouterr()
    assert "dummy-secret" not in outputs.out + outputs.err
    answers = iter(["1", "okx", "us", "", "", "3", "SAVE"])
    secrets = iter(pair()[0])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(vault_cli.getpass, "getpass", lambda _: next(secrets))
    vault_cli.wizard("practice", uid)
    p, = store.load("practice").profiles
    assert p.owner == uid and p.demo and p.site == "us" and p.expires_at
    assert "dummy" not in capsys.readouterr().out + store.location("practice").read_text()


def test_wizard_requires_new_expiry_before_secret_entry_and_locks_active_site(memory, monkeypatch):
    uid = uuid4()
    p, = publish("practice", Profile(id="okx", venue="okx", site="us", owner=uid,
                                      expires_at=int(time.time()) + 600), inputs=pair()[:1]).profiles
    with monkeypatch.context() as m:
        m.setattr(store.time, "time", lambda: p.expires_at)
        answers = iter(["2", "1", "", ""])
        m.setattr("builtins.input", lambda _: next(answers))
        m.setattr(vault_cli, "hidden", lambda _: pytest.fail("unexpected secret prompt"))
        with pytest.raises(VaultError, match="expired"):
            vault_cli.wizard("practice", uid)
    assert store.load("practice").profiles == (p,)
    with pytest.raises(VaultError, match="conflict"):
        publish("practice", Profile(id="okx", venue="okx", owner=uid), previous=p, inputs=pair("other")[:1])
    publish("practice", p, previous=p)
    answers = iter(["2", "1", "eea", "", "7", "SAVE"])
    secrets = iter(pair("other")[0])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(vault_cli, "hidden", lambda _: next(secrets))
    vault_cli.wizard("practice", uid)
    replacement, = store.load("practice").profiles
    assert replacement.demo and replacement.site == "eea" and replacement.owner == uid
    assert replacement.version != p.version and len(memory.data) == 1
    assert [c.action for c in replacement.changes] == ["created", "revoked", "rotated"]


async def test_vault_permissions_disarm_rotation_and_redaction(account, monkeypatch):
    v = account
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    p, = publish("public", external(v.uid), inputs=pair()).profiles
    assert (await desk(v))["credential"]["status"] == "loading"
    await runtime.refresh(True)
    assert not (await page(v, await user(v.client)))["accounts"]
    await rehearse(v)
    await post(v, "sync")
    await post(v, "arm", YES, 403)
    row = await desk(v)
    review = dict(PASSWORD, review_id=row["review_id"])
    await post(v, "check-keys", review)
    assert (await desk(v))["keys_checked_at"] and not (await desk(v))["armed"]
    await post(v, "arm", YES)
    active = await desk(v)
    assert active["armed"]
    await post(v, "disarm", review, 409)
    await post(v, "disarm", dict(review, review_id=active["review_id"]))
    stopped = await desk(v)
    assert not stopped["armed"] and not stopped["halted"] and not stopped["keys_checked_at"]
    v.client_stub.cancel.assert_not_awaited()
    await post(v, "check-keys", dict(PASSWORD, review_id=stopped["review_id"]))
    await post(v, "arm", YES)
    active = await desk(v)
    publish("public", p, previous=p, inputs=pair("dummy-next"))
    assert not (await desk(v))["armed"]
    await runtime.refresh(True)
    await post(v, "orders", ticket(review_id=active["review_id"]), 409)
    v.client_stub.place.assert_not_awaited()
    assert not (await desk(v))["keys_checked_at"]
    result = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert result.status_code == 200
    assert all(s not in result.text for s in ("dummy", "123456789", "desk", str(p.version)))
    assert await wallet(v) == v.initial


async def test_failed_key_check_withdraws_old_consent(account, monkeypatch):
    v = account
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    publish("public", external(v.uid), inputs=pair())
    await runtime.refresh(True)
    await rehearse(v)
    await post(v, "sync")
    await post(v, "check-keys", dict(PASSWORD, review_id=(await desk(v))["review_id"]))
    await post(v, "arm", YES)
    original = await desk(v)
    v.client_stub.identity.return_value = "9"
    await post(v, "check-keys", dict(PASSWORD, review_id=original["review_id"]), 403)
    row = await desk(v)
    assert row["review_id"] != original["review_id"] and not row["armed"] and not row["keys_checked_at"]
    assert [a["action"] for a in row["audit"][:2]] == ["keys_failed", "revoke"]
    v.client_stub.cancel.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()


async def test_read_only_permission_check_and_environment_isolation(account, monkeypatch):
    v = account
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "public")
    with pytest.raises(ValueError, match="scope"):
        monkeypatch.setattr(v.state, "public_quotes", False)
        Runtime(v.app)
    monkeypatch.setattr(v.state, "public_quotes", True)
    publish("public", external(v.uid, trade=False, max_order="0", max_daily="0"), inputs=pair()[:1])
    await runtime.refresh(True)
    row = await desk(v)
    assert not row["can_write"] and not row["credential"]["trading_key"]
    await post(v, "check-keys", dict(PASSWORD, review_id=row["review_id"]))
    v.client_stub.identity.assert_awaited_once_with(write=False)
    await post(v, "arm", YES, 403)
    assert not (await desk(v))["armed"]


async def test_demo_uses_own_site_and_rechecks_generation_after_preflight(venue, remote, monkeypatch):
    v = venue
    owner = UUID((await call(v))["owner_id"])
    monkeypatch.setenv("FD_EXCHANGE_VAULT", "practice")
    monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "1")
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "eea")
    p, = publish("practice", Profile(id="okx", venue="okx", owner=owner, site="us"), inputs=pair()[:1]).profiles
    await runtime.refresh(False)
    info = await call(v)
    assert info["okx_site"] == "us" and "dummy" not in json.dumps(info)
    assert not any(c["configured"] for c in (await call(v, headers=await user(v.client)))["connections"])

    def rotate(*_):
        publish("practice", p, previous=p, inputs=pair("new")[:1])

    remote.validate_order.side_effect = rotate
    order = await call(v, OKX, intent())
    assert order["status"] == "rejected"
    remote.place.assert_not_awaited()
    assert not (await call(v))["connections"][1]["configured"]
    await runtime.refresh(False)
    await call(v, OKX, intent(review_id=info["connections"][1]["review_id"]), status=409)


@pytest.mark.parametrize("stage", ["sync", "identity", "place", "fetch"])
async def test_rejected_remote_identity_disarms_without_submitting_again(armed, stage):
    v = armed
    body = ticket()
    if stage == "sync":
        v.client_stub.read.side_effect = VenueError("auth")
        await post(v, "sync", expected=403)
    elif stage == "fetch":
        await post(v, "orders", body)
        v.client_stub.fetch.side_effect = VenueError("auth")
        await post(v, "orders/" + body["request_id"] + "/refresh", expected=409)
    else:
        getattr(v.client_stub, stage).side_effect = VenueError("permissions")
        await post(v, "orders", body, 403)
    row = await desk(v)
    assert not row["armed"] and not row["keys_checked_at"]
    assert any(e["action"] == "keys_failed" for e in row["audit"])
    assert v.client_stub.place.await_count == int(stage in ("fetch", "place"))
    v.client_stub.cancel.assert_not_called()


async def test_network_timeout_does_not_claim_credential_revocation(armed):
    v = armed
    v.client_stub.read.side_effect = VenueError("unavailable")
    await post(v, "sync", expected=503)
    row = await desk(v)
    assert row["armed"] and not row["writable"] and not row["matched"]
    assert not any(e["action"] == "revoke" for e in row["audit"])
