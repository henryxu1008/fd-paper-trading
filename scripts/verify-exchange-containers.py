"""Exercise the isolated Compose stack on an unused loopback port and new volumes."""

import argparse
import json
import os
import re
import secrets
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))
EXCHANGE = "/api/v1/exchange"


def local_env():
    # An ephemeral port bound on a remote daemon is not our local test service.
    env = dict(os.environ, EXCHANGE_HTTP_PORT="0", EXCHANGE_QUOTE_SOURCE="synthetic", COMPOSE_DISABLE_ENV_FILE="1",
               FD_EXCHANGE_TARGET="compose-check", FD_EXCHANGE_RELEASE="a" * 40,
               FD_EXCHANGE_WORKSPACE_ID="", FD_EXCHANGE_PLAN_DIGEST="", FD_EXCHANGE_PEAK_SECONDS="")
    host = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
    if not host:
        host = subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
        ).strip()
    if not host.startswith(("npipe:////./pipe/", "unix:///")):
        raise SystemExit("Use a local Docker socket or Windows named pipe.")
    env.pop("DOCKER_CONTEXT", None)
    env["DOCKER_HOST"] = host
    return env


def request(base, path, body=None, token=None, *, expected=200):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        response = HTTP.open(Request(base + path, data=data, headers=headers), timeout=15)
    except HTTPError as error:
        if error.code != expected:
            raise
        response = error
    with response:
        assert response.status == expected, (path, response.status)
        return response.read() if path == "/" else json.load(response)


def check_stack(compose):
    compose("up", "--no-build", "--detach", "--wait", "--wait-timeout", "120")
    address = compose("port", "gateway", "8080", capture=True)
    assert re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", address), address
    base = "http://" + address
    health = request(base, "/health")
    assert health["status"] == "ok" and health["mode"] == "local_paper"
    assert health["exchange"] and health["quotes"] == "local_synthetic"
    assert b"manifest.webmanifest" in request(base, "/")
    request(base, EXCHANGE + "/accounting", expected=401)

    # Read metadata only. Never print the key or include it in an argument.
    key_time = compose("exec", "-T", "api", "python", "-c", """
import json
import os
from pathlib import Path
from websockets.sync.client import connect

assert os.getuid() != 0
key = Path("/venue-keys/totp.key").stat()
assert key.st_uid == os.getuid() and key.st_mode & 0o777 == 0o600
with connect("ws://127.0.0.1:8080/api/v1/exchange/stream", proxy=None) as ws:
    ws.send(json.dumps({"type": "subscribe"}))
    message = json.loads(ws.recv(timeout=10))
    assert message.get("market") and "account" not in message
print(key.st_mtime_ns)
""", capture=True)
    role = compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "paper_trading_local", "-Atc",
                   "SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole) AND "
                   "current_setting('listen_addresses') = '127.0.0.1' FROM pg_roles WHERE rolname='venue'",
                   capture=True)
    assert role == "t" and key_time.isdigit()
    return base, key_time


def service_metrics(compose, *, processed=False, alert=False):
    # No published metrics port or account credentials. The monitor must
    # continue reporting through a complete loss of the worker process.
    compose("exec", "-T", "observer", "python", "-c", f"""
from pathlib import Path
from time import monotonic, sleep
from urllib.request import urlopen

assert not Path("/venue-keys/totp.key").exists() and not Path("/venue-login/password").exists()
deadline = monotonic() + 60
while monotonic() < deadline:
    try:
        with urlopen('http://127.0.0.1:9124/metrics', timeout=3) as response:
            data = response.read().decode()
    except OSError:
        sleep(1)
        continue
    assert "password" not in data and "user_id" not in data and "postgresql" not in data
    metrics = dict(row.split() for row in data.splitlines() if row and not row.startswith("#"))
    worker = float(metrics['paper_service_alert{{reason="worker"}}'])
    if worker == {int(alert)} and not float(metrics['paper_service_alert{{reason="database"}}']):
        assert float(metrics["paper_service_read_seconds"]) > 0
        if not {alert}:
            assert float(metrics["paper_active_workers"]) >= 1
            assert float(metrics["paper_unverified_workers"]) == 0
        if not {processed} or float(metrics['paper_checks{{outcome="processed"}}']) >= 1:
            break
    sleep(1)
else:
    raise SystemExit("Independent observer did not report expected state")
""")


def check_roles(compose):
    roles = compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "paper_trading_local", "-Atc", """
        SELECT count(*)=2 AND bool_and(NOT (rolsuper OR rolcreatedb OR rolcreaterole)
            AND NOT has_table_privilege(rolname, 'exchange_authenticators', 'SELECT')
            AND NOT has_table_privilege(rolname, 'exchange_venue_orders', 'UPDATE')
            AND NOT has_table_privilege(rolname, 'exchange_wallets', 'UPDATE')
            AND NOT has_table_privilege(rolname, 'exchange_work.recovery', 'DELETE')
            AND (rolname <> 'venue_observer' OR NOT has_table_privilege(rolname, 'exchange_entries', 'SELECT')))
        FROM pg_roles WHERE rolname IN ('venue_worker', 'venue_observer')""", capture=True)
    assert roles == "t"


def check_readers(compose, token, request_id, receipt):
    # Pass the temporary login on stdin only. Exercise the browser's same-origin
    # routes while direct health checks stay inside the shared network namespace.
    compose("exec", "-T", "api", "python", "-c", """
import json
import sys
from time import monotonic, sleep
from urllib.request import ProxyHandler, Request, build_opener
from websockets.sync.client import connect

token, request_id, receipt = json.load(sys.stdin)
http = build_opener(ProxyHandler({}))
for port in (8082, 8083):
    with http.open(f"http://127.0.0.1:{port}/health", timeout=5) as reply:
        health = json.load(reply)
        assert health["mode"] == "read_replica" and health["quotes"] == "local_synthetic"

seen = set()
deadline = monotonic() + 20
while monotonic() < deadline:
    query = Request("http://127.0.0.1:8080/api/v1/exchange/commands/" + request_id,
                    headers={"Authorization": "Bearer " + token})
    with http.open(query, timeout=5) as reply:
        assert "no-store" in reply.headers["Cache-Control"]
        status = json.load(reply)
        assert status["result"] == dict(receipt, replayed=True)
        seen.add(reply.headers["X-FD-Read-Route"])
    if {"reader-a", "reader-b"} <= seen:
        break
    sleep(.25)
else:
    raise AssertionError("Both read processes must serve the committed receipt")

with connect("ws://127.0.0.1:8080/api/v1/exchange/stream?symbol=BTCUSDT", proxy=None) as ws:
    ws.send(json.dumps({"type": "subscribe", "token": token}))
    frame = json.loads(ws.recv(timeout=10))
    assert frame["account"]["user"]["id"] == status["owner_id"]
    assert frame["account"]["sequence"] == receipt["sequence"]
print("Authenticated gateway stream and both committed-receipt readers verified.")
""", stdin=json.dumps([token, request_id, receipt]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replicas", action="store_true", help="Also verify synthetic same-origin read routing")
    args = parser.parse_args()
    env = local_env()
    command = ["docker", "compose", "-f", "compose.exchange.yaml"]
    if args.replicas:
        command.extend(["-f", "compose.exchange.replicas.yaml"])
    command.extend(["-p", "fd-check-" + uuid4().hex])

    def compose(*parts, capture=False, stdin=None):
        process = subprocess.run([*command, *parts], check=True, env=env, cwd=ROOT, input=stdin,
                                 stdout=subprocess.PIPE if capture else None, text=True)
        return process.stdout.strip() if capture else None

    compose("config", "--quiet")
    try:
        compose("build")
        if args.replicas:
            # Simulate outages without pausing a live application or exposing
            # a gateway management socket. No DB or real API exists yet.
            compose("up", "--no-build", "--detach", "--wait", "gateway")
            probe = Path(__file__).with_name("probe-exchange-gateway.py")
            compose("run", "--no-deps", "--rm", "-T", "--entrypoint", "python", "api", "-",
                    stdin=probe.read_text(encoding="utf-8"))
            compose("down", "--volumes")
        base, key_time = check_stack(compose)
        account = dict(email=f"{uuid4().hex}@example.invalid", password=secrets.token_hex(18))
        request(base, "/api/v1/auth/register", account, expected=201)
        token = request(base, "/api/v1/auth/login", account)["access_token"]
        order = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                     limit_price="100", post_only=True, request_id=str(uuid4()),
                     quoted_at=request(base, EXCHANGE + "/markets?symbol=BTCUSDT")["time"])
        first = request(base, EXCHANGE + "/orders", order, token)
        assert first["event"] == "HOLD" and not first["replayed"]
        if args.replicas:
            check_readers(compose, token, order["request_id"], first)
        check_roles(compose)
        service_metrics(compose, processed=True)
        compose("stop", "-t", "5", "worker")
        service_metrics(compose, alert=True)
        compose("start", "worker")
        service_metrics(compose)
        before = request(base, EXCHANGE + "/accounting/reconcile", {}, token)
        assert before["ok"] and before["sequence"] == 2

        # Recreate every container. Only the generated volumes survive.
        workspace = compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "paper_trading_local",
                            "-Atc", "SELECT workspace_id FROM exchange_venue WHERE id=1", capture=True)
        compose("down")
        env.update(FD_EXCHANGE_WORKSPACE_ID=workspace, FD_EXCHANGE_PEAK_SECONDS="30", FD_EXCHANGE_PLAN_DIGEST="b" * 64)
        base, same_key = check_stack(compose)
        service_metrics(compose)
        assert key_time == same_key
        # Exercise the actual least-privilege observer, not a privileged SQL probe.
        report = "/tmp/short-observation.json"
        compose("exec", "-T", "observer", "python", "launch.py", "soak", "--duration-seconds", "2",
                "--interval-seconds", "1", "--report", report)
        proof = json.loads(compose("exec", "-T", "observer", "cat", report, capture=True))
        assert proof["workspace_id"] == workspace and proof["release"] == env["FD_EXCHANGE_RELEASE"]
        assert proof["plan_digest"] == env["FD_EXCHANGE_PLAN_DIGEST"]
        assert len(proof["windows"]) == 1 and proof["windows"][0]["scheduled"] == proof["summary"]["samples"] == 3
        assert proof["target"] == env["FD_EXCHANGE_TARGET"] and proof["summary"]["samples"] >= 2
        assert proof["summary"]["errors"] == 0 and proof["scope"] == "observation" and "passed" not in proof
        request(base, EXCHANGE + "/accounting", token=token, expected=401)
        if args.replicas:
            request(base, EXCHANGE + "/commands/" + order["request_id"], token=token, expected=401)
        token = request(base, "/api/v1/auth/login", account)["access_token"]
        if args.replicas:
            check_readers(compose, token, order["request_id"], first)
        retry = request(base, EXCHANGE + "/orders", order, token)
        assert retry["replayed"] and retry["id"] == first["id"]
        after = request(base, EXCHANGE + "/accounting/reconcile", {}, token)
        assert after["ok"] and after["sequence"] == 2 and after["snapshot"] == before["snapshot"]
        print("Container check passed. HTTP, WebSocket, limited roles, worker recovery, alerts, keys, sessions and orders verified.")
    finally:
        # The project is generated here. No external volumes, user containers
        # or shared source images are selected by these flags.
        compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
