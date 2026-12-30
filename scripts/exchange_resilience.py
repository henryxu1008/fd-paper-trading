"""Offline-only release and load probes used by verify-paper-recovery.py."""
import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile

import httpx

BASELINE = "940205e2d1093bad5a8b625e175f2dd61c5d3e65"
ADJACENT = "3019a3fd0a23b819c646886c3dbaab86889126a4"  # V8.9 for an offline branch build
PRE_FEEDBACK = "4805ffd3c541643f176dd31ebd888c2245c097b1"  # V8.7 for an offline branch build
PRE_TRIAL = "467b0f36d0d78f0d6adb666f2a5de8b33019fe7f"  # V8.5
PRE_QUALIFICATION = "2262ff032f98b034b7bc2aa9c719b44bc90da73c"  # V8.4
ADJACENT_SCHEMA = "venue_89_feedback"
PRE_MOBILE = "1a8dada8fae1fdb17fc9194b2e3c94677ab304c2"  # V8.3.3
PRE_INTEGRITY = "effd0cd8b68768c16fa7818976f84f1947afab63"  # V8.3.1
PRE_APPEALS = "8154060c5801c2b789823b7d7b14672cf01d4c1b"  # V8.1
PRE_WORKSPACE = "c16d0d96f99003d8f05dd7a2b207c2d9ad2fa777"  # V7.9
PRE_MATCHING = "275778f5a98a3bafe4ac418cac856145d269f62f"  # V7.7
PRE_REPLICAS = "787a09070dc821f100667cdf6885003cfc8b4397"  # V7.5.2
PRE_FEED = "40d478bb045bef8f16de7e50d53c176cc4d3596f"  # V7.5
REVIEW_BASE = "3e1e4010b0807993f3f259adf5032ace63df50ea"  # V7.3
PRE_FEED_SCHEMA = "venue_70_spaces"
HISTORICAL = "10a474d3c18ac17b4adfda2793372878d72a6098"  # V6.3
HISTORICAL_SCHEMA = "venue_58_history"
VENUE = "local_synthetic"
TICK = 1797840082
ROOT = Path(__file__).resolve().parents[1]
# Keep unrelated local edits and the CI sibling fd-quant checkout out of this
# check. Include new modules as well as edits to tracked code and the budget.
RELEASE_INPUTS = (
    ":(glob)src/fd_paper_trading/**/*.py", ":(glob)src/fd_paper_trading/**/*.json",
    "scripts/verify-paper-recovery.py", "scripts/check-exchange-load.py", "scripts/exchange-budgets.toml",
    ":(glob)scripts/exchange_*.py", ":(glob)scripts/capacity_*.py", "scripts/risk_kernel.py",
    "pyproject.toml", "uv.lock", ".python-version",
)


def _previous_revision():
    """Bind CI to the target branch before the change, not to this script's historical fixture."""
    if os.getenv("GITHUB_ACTIONS") == "true":
        event = os.getenv("GITHUB_EVENT_NAME")
        if event == "pull_request" or (event == "push" and os.getenv("GITHUB_REF") == "refs/heads/main"):
            try:
                payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
                pin = payload["pull_request"]["base"]["sha"] if event == "pull_request" else payload["before"]
            except (KeyError, TypeError, OSError, ValueError) as exc:
                raise CheckoutError("missing_previous_release") from exc
            if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{40}", pin) or pin == "0" * 40:
                raise CheckoutError("invalid_previous_release")
            return pin
    return ADJACENT


def _previous_schema(revision):
    # Read the previous package's own constant without executing its Python.
    # The worker independently asserts its actual migration head and source.
    source = f"{revision}:src/fd_paper_trading/paper_exchange/venue_revisions.py"
    try:
        raw = subprocess.check_output(["git", "show", source], cwd=ROOT, stderr=subprocess.PIPE)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise CheckoutError("missing_previous_schema") from exc
    heads = re.findall(rb'^HEAD = "([a-z0-9_]+)"\r?$', raw, flags=re.MULTILINE)
    if len(heads) != 1:
        raise CheckoutError("unknown_previous_schema")
    return heads[0].decode("ascii")


def historical():
    return {
        "pre_feedback": (PRE_FEEDBACK, "venue_87_customer"),
        "pre_trial": (PRE_TRIAL, "venue_84_mobile"),
        "pre_qualification": (PRE_QUALIFICATION, "venue_84_mobile"),
        "pre_mobile": (PRE_MOBILE, "venue_833_integrity"),
        "pre_integrity": (PRE_INTEGRITY, "venue_83_appeals"),
        "pre_appeals": (PRE_APPEALS, "venue_751_feed"),
        "pre_workspace": (PRE_WORKSPACE, "venue_751_feed"),
        "pre_matching": (PRE_MATCHING, "venue_751_feed"),
        "pre_replicas": (PRE_REPLICAS, "venue_751_feed"),
        "pre_feed": (PRE_FEED, PRE_FEED_SCHEMA),
        "review_base": (REVIEW_BASE, PRE_FEED_SCHEMA),
        "historical": (HISTORICAL, HISTORICAL_SCHEMA),
    }


def roundtrips():
    """Compare independent applications even when both use the same schema."""
    pin = _previous_revision()
    return {"adjacent": (pin, _previous_schema(pin)), **historical()}


def release_pins():
    # Used before the shallow CI checkout has fetched the pinned objects.
    pins = (BASELINE, _previous_revision(), *(revision for revision, _ in historical().values()))
    if len(set(pins)) != len(pins):
        raise CheckoutError("duplicate_previous_release")
    return pins


def elapsed(start):
    return round((perf_counter() - start) * 1000)


class CheckoutError(RuntimeError):
    """A formal offline report must describe the exact candidate checkout."""


def checkout_revision():
    from fd_paper_trading.paper_exchange import migrate

    if not Path(migrate.__file__).resolve().is_relative_to(ROOT / "src"):
        raise CheckoutError("candidate_imported_from_another_checkout")
    try:
        def head():
            return subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, text=True).strip()

        revision = head()
        if revision in release_pins():
            raise CheckoutError("candidate_matches_previous_release")
        diff = subprocess.run(["git", "diff", "--quiet", "--ignore-cr-at-eol", revision, "--", *RELEASE_INPUTS],
                              cwd=ROOT)
        if diff.returncode or subprocess.check_output(
            ["git", "ls-files", "--others", "-z", "--", *RELEASE_INPUTS], cwd=ROOT,
        ):
            raise CheckoutError("uncommitted_release_inputs")
        if head() != revision:
            raise CheckoutError("checkout_changed")
        return revision
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CheckoutError("unverifiable_checkout") from exc


@asynccontextmanager
async def paper_app(url, *, lifespan=False, factor=None, external_worker=False):
    from fd_paper_trading.api.app import create_app
    from fd_paper_trading.persistence.base import init_db

    app = create_app(database_url=url, paper_only=True, paper_exchange=True)
    state = app.state
    state.exchange_clock = lambda: TICK
    state.exchange_factor_key = factor
    state.accounting_worker = external_worker
    try:
        await init_db(state.db)
        if lifespan:
            async with app.router.lifespan_context(app):
                yield app
        else:
            yield app
    finally:
        if not lifespan:
            await state.exchange_runtime.stop()
            await state.order_reads.close()
            await state.exchange_lab.close()
            state.telemetry.provider.shutdown()
        await state.db.engine.dispose()


@asynccontextmanager
async def application(url, *, lifespan=False, factor=None):
    async with paper_app(url, lifespan=lifespan, factor=factor) as app:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield app.state, client


async def login(client, user):
    response = await client.post("/api/v1/auth/login", json=user)
    response.raise_for_status()
    return {"Authorization": "Bearer " + response.json()["access_token"]}


async def burst_and_failover(url):
    """Use ASGI counters for both bursts and prove a fresh order commits after election."""
    from sqlalchemy import text

    from fd_paper_trading.paper_exchange.site_capacity import Window

    orders = "/api/v1/exchange/orders"
    async with application(url) as (primary, client), application(url) as (standby, replacement):
        first, second = primary.exchange_runtime, standby.exchange_runtime
        retired = asyncio.Event()
        first.on_loss = retired.set
        await first.wait_for_leadership()
        users, headers, commands = [], [], []
        for _ in range(4):
            user = dict(email=f"test-{uuid4().hex}@example.invalid", password=secrets.token_hex(16))
            (await client.post("/api/v1/auth/register", json=user)).raise_for_status()
            users.append(user)
            headers.append(await login(client, user))
            commands.extend((len(users) - 1, dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                            quoted_at=TICK, request_id=str(uuid4()), limit_price="100", post_only=True))
                            for _ in range(3))

        async def request(transport, i, body):
            start = perf_counter()
            result = await transport.post(orders, headers=headers[i], json=body)
            receipt = result.raise_for_status().json()
            assert receipt["event"] == "HOLD" and type(receipt["replayed"]) is bool
            return elapsed(start), receipt["replayed"]

        async def burst(state, transport, expected_replays):
            window = state.order_window = Window(60, "offline")
            try:
                samples = await asyncio.gather(*(request(transport, i, body) for i, body in commands * 4))
                reading = window.status()
            finally:
                state.order_window = None
            assert reading["requests"] == len(samples) == reading["concurrency"] == 48
            assert reading["errors"] == reading["inflight"] == 0
            assert reading["replays"] == sum(replayed for _, replayed in samples) == expected_replays
            times = sorted(ms for ms, _ in samples)
            return dict(concurrency=reading["concurrency"], requests=reading["requests"], errors=reading["errors"],
                        replays=reading["replays"], p50_ms=times[ceil(len(times) * .50) - 1],
                        p95_ms=times[ceil(len(times) * .95) - 1], p99_ms=times[ceil(len(times) * .99) - 1])

        async def effects(exclude=()):
            async with standby.db.engine.connect() as db:
                rows = await db.execute(text("SELECT request_id FROM exchange_entries WHERE request_id IS NOT NULL"))
                return sorted(str(r[0]) for r in rows if str(r[0]) not in exclude)

        original = set(await effects())
        expected = sorted(body["request_id"] for _, body in commands)
        peak = await burst(primary, client, 36)
        before = await effects(original)
        assert before == expected
        # Suspend a *different* order already admitted by the old primary.
        # The lease connection must be able to fail while this wallet is locked.
        follower = asyncio.create_task(second.wait_for_leadership(.05))
        blocked = None
        try:
            async with primary.db.engine.connect() as db:
                assert await db.scalar(text("""
                    SELECT user_id FROM exchange_wallets WHERE user_id=(
                        SELECT user_id FROM exchange_entries WHERE request_id=:id
                    ) FOR UPDATE
                """), {"id": commands[0][1]["request_id"]})
                body = dict(commands[0][1], request_id=str(uuid4()))
                blocked = asyncio.create_task(client.post(orders, headers=headers[0], json=body))
                async with asyncio.timeout(10):
                    while not await db.scalar(text("""
                        SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND locktype='transactionid'
                            AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))
                    """)):
                        assert not blocked.done()
                        await asyncio.sleep(.01)
                assert not follower.done() and not second.leader
                start = perf_counter()
                first._connection.terminate()
                await asyncio.wait_for(retired.wait(), 5)
                await asyncio.wait_for(follower, 10)
                assert second.leader and not first.leader
                (await replacement.get("/api/v1/exchange/markets")).raise_for_status()
                duration = elapsed(start)
            inflight = await asyncio.wait_for(blocked, 10)
            assert inflight.status_code == 503 and await effects(original) == before
            old = await client.post(orders, headers=headers[0], json=commands[0][1])
            assert old.status_code == 503
            headers[0] = await login(replacement, users[0])
            fresh = dict(commands[0][1], request_id=str(uuid4()))
            fresh_ms, replayed = await request(replacement, 0, fresh)
            first_write_ms = elapsed(start)
            assert not replayed
            after = await effects(original)
            assert after == sorted([*before, fresh["request_id"]])
            assert (await request(replacement, 0, fresh))[1]
            headers[1:] = [await login(replacement, user) for user in users[1:]]
            replay = await burst(standby, replacement, 48)
            actual = await effects(original)
            assert actual == after
            for auth in headers:
                summary = await replacement.post("/api/v1/exchange/accounting/reconcile", headers=auth)
                assert summary.json()["ok"]
        finally:
            pending = [follower] if blocked is None else [follower, blocked]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        return {
            "peak": dict(peak, ledger_effects=len(before)),
            "failover": dict(nodes=2, duration_ms=duration, duplicates=len(actual) - len(set(actual)),
                             previous_http=old.status_code, inflight_http=inflight.status_code,
                             fresh_order_ms=fresh_ms, first_write_ms=first_write_ms,
                             fresh_effects=len(after) - len(before), replay=replay, disposition="taken_over"),
        }


def drill_env():
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "TEMP", "TMP", "WINDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "VIRTUAL_ENV",
    }}
    # Older applications know nothing about invitations. Never pass trial or SMTP settings.
    env.update(FD_TRIAL_ENABLED="0", FD_VENUE_EXECUTION="0", LIVE_PRODUCTION_ENABLED="0", LIVE_KILL_SWITCH="1",
               FD_EXCHANGE_VAULT="", FD_VENUE_ACCOUNTS_FILE="")
    return env


async def process_failover(directory, url, factor):
    """Require a real second launcher to take over the same loopback endpoint."""
    async with application(url):
        pass  # create an empty, current, synthetic database before election
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    dist = directory / "assets"
    dist.mkdir()
    (dist / "index.html").write_text("<title>Offline</title>", encoding="utf-8")
    env = drill_env()
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), PAPER_DATABASE_URL=url,
               PAPER_TOTP_KEY=factor.decode())
    children = []

    async def start():
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "fd_paper_trading.local_paper", "--exchange", "--standby",
            "--port", str(port), "--web-dist", str(dist), env=env, cwd=directory,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        children.append(child)
        return child

    async def serving(client, child):
        async with asyncio.timeout(45):
            while child.returncode is None:
                try:
                    result = await client.get("/health")
                    if result.status_code == 200 and result.json().get("quotes") == VENUE:
                        return
                except httpx.TransportError:
                    pass
                await asyncio.sleep(.1)
            raise RuntimeError("Isolated launcher exited before it became healthy")

    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2) as client:
            first = await start()
            await serving(client, first)
            waiting = await start()
            async with asyncio.timeout(45):
                while line := await waiting.stderr.readline():
                    if b"Standby waiting for scheduler leadership" in line:
                        break
                else:
                    raise RuntimeError("Second launcher did not wait for leadership")
            assert first.returncode is None and waiting.returncode is None
            lost = perf_counter()
            first.kill()  # only the child started above, never a configured service
            await first.wait()
            await serving(client, waiting)
            (await client.get("/api/v1/exchange/markets")).raise_for_status()
            return elapsed(lost)
    finally:
        for child in children:
            if child.returncode is None:
                child.kill()
            await child.wait()


async def _revision(url, downgrade):
    from fd_paper_trading.paper_exchange import migrate
    from fd_paper_trading.persistence.base import create_database

    db = create_database(url)
    try:
        async with db.engine.begin() as conn:
            if downgrade:
                assert await migrate.rehearse(conn, VENUE, migrate.BASE) == migrate.HEAD
                await migrate.rollback(conn, VENUE, migrate.BASE)
            else:
                await migrate.migrate(conn, VENUE)
    finally:
        await db.engine.dispose()


def unpack_previous(directory, revision=BASELINE):
    # Prepare immutable code before touching the disposable environment.
    if revision not in release_pins():
        raise ValueError("Release probe requires an explicitly pinned source revision")
    _export_source(directory, revision)


def unpack_candidate(directory, revision):
    if revision != checkout_revision():
        raise CheckoutError("checkout_changed")
    _export_source(directory, revision)


def _export_source(directory, revision):
    directory.mkdir(exist_ok=True)
    if any(directory.iterdir()):
        raise CheckoutError("release_directory_not_empty")
    archive = directory / "release.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), revision, "src"],
                   cwd=ROOT, check=True)
    with ZipFile(archive) as source:
        # git archive records the actual commit in the ZIP comment. A tree
        # object alone has no commit identity and is not a valid rehearsal.
        if source.comment != revision.encode("ascii"):
            raise CheckoutError("unexpected_archive_commit")
        source.extractall(directory)


def archived_revision(directory):
    """Read the actual worker's git archive and verify the imported source files."""
    with ZipFile(directory / "release.zip") as archive:
        if not re.fullmatch(rb"[0-9a-f]{40}", archive.comment):
            raise CheckoutError("invalid_archive_commit")
        suffixes = (".py", ".json")
        expected = {name for name in archive.namelist() if name.endswith(suffixes)}
        files = {path.relative_to(directory).as_posix() for path in (directory / "src").rglob("*")
                 if path.suffix in suffixes}
        if not expected or files != expected or any((directory / name).read_bytes() != archive.read(name)
                                                    for name in expected):
            raise CheckoutError("changed_release_source")
        return archive.comment.decode("ascii")


def run_probe(script, directory, payload, label):
    # A fresh interpreter prevents source and connection reuse across versions.
    # Only stdin carries the disposable database URL and test credentials.
    result = subprocess.run([sys.executable, "-I", "-B", str(Path(script).resolve())],
                            input=json.dumps(payload).encode(), timeout=90, capture_output=True,
                            cwd=directory, env=drill_env())
    if result.returncode:
        raise RuntimeError(f"{label} startup or ledger check failed")
    return result.stdout


def rollback(directory, url, factor, previous):
    """Roll back a disposable store, smoke the pinned release, then roll forward."""
    from fd_paper_trading.paper_exchange.database_backup import audit_restored

    expected = asyncio.run(audit_restored(url, VENUE, factor))
    start = perf_counter()
    asyncio.run(_revision(url, True))
    if previous:
        run_probe(__file__, directory, [url, factor.decode(), expected], "Pinned V5.1 release")
    duration = elapsed(start)
    asyncio.run(_revision(url, False))
    assert asyncio.run(audit_restored(url, VENUE, factor)) == expected
    return dict(duration_ms=duration, total_ms=elapsed(start), previous=BASELINE if previous else None,
                disposition="rolled_back" if previous else "schema_only")


async def _previous():
    if archived_revision(Path.cwd()) != BASELINE:
        raise CheckoutError("unexpected_baseline_commit")
    root = Path.cwd() / "src"
    sys.path.insert(0, str(root))
    from fd_paper_trading.paper_exchange import database_backup

    assert Path(database_backup.__file__).resolve().is_relative_to(root.resolve())
    url, key, expected = json.load(sys.stdin)
    async with application(url, lifespan=True, factor=key.encode()) as (state, client):
        runtime = state.exchange_runtime
        assert runtime.leader and runtime.scheduler.running
        async with asyncio.timeout(30):
            while not all(job.runs for job in runtime.cycles.values()):
                await asyncio.sleep(.05)
        assert all(job.last_ok is not None for job in runtime.cycles.values())
        assert (await client.get("/health")).json()["quotes"] == VENUE
        (await client.get("/api/v1/exchange/markets")).raise_for_status()
    assert not runtime.leader
    assert await database_backup.audit_restored(url, VENUE, key.encode()) == expected


if __name__ == "__main__":
    asyncio.run(_previous())
