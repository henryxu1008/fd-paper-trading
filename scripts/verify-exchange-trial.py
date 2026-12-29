"""Rehearse the complete customer trial using only an isolated local Compose project."""

import argparse
import json
import re
import secrets
import ssl
from ipaddress import IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from exchange_compose import ROOT, local_env, project

TRIAL = "compose.exchange.trial.yaml"
AUTH = "/api/v1/auth"
EXCHANGE = "/api/v1/exchange"
INVITE = EXCHANGE + "/admin/trial/invitations"
PORTFOLIO = EXCHANGE + "/portfolio"
USERS = EXCHANGE + "/admin/users"


def check_config(env, compose):
    # Render both plans without opening a connection or loading any real SMTP
    # settings. The cloud plan must never be passed to "up" in a rehearsal.
    cloud = project(dict(
        env, FD_TRIAL_DOMAIN="trial.example.com", FD_TRIAL_BIND_IP="127.0.0.1",
        FD_TRIAL_SMTP_MODE="starttls", FD_TRIAL_SMTP_HOST="smtp.example.com", FD_TRIAL_SMTP_PORT="587",
        FD_TRIAL_SMTP_USER="offline", FD_TRIAL_SMTP_PASSWORD_FILE=str(ROOT / "LICENSE"),
        FD_TRIAL_FROM="noreply@example.com",
    ), TRIAL, "compose.exchange.trial.cloud.yaml")
    for render in (compose, cloud):
        plan = json.loads(render("config", "--format", "json", capture=True))
        services = plan["services"]
        assert [key for key, service in services.items() if service.get("ports")] == ["edge"]
        for name in ("api", "worker", "observer"):
            settings = services[name]["environment"]
            assert settings["FD_TRIAL_ENABLED"] == "1" and settings["EXCHANGE_QUOTE_SOURCE"] == "synthetic"
        ports = services["edge"]["ports"]
        assert all(p["host_ip"] == "127.0.0.1" for p in ports)
        api = services["api"]
        if render is cloud:
            assert {p["target"] for p in ports} == {80, 443}
            assert "mailpit" not in services and api["environment"]["FD_TRIAL_SMTP_MODE"] == "starttls"
            assert api["secrets"][0]["source"] == "trial_smtp_password"
        else:
            assert [p["target"] for p in ports] == [8443]
            assert plan["networks"]["backend"]["internal"] is True
            assert services["mailpit"]["network_mode"] == "service:gateway"
            assert api["environment"]["FD_TRIAL_SMTP_HOST"] == "127.0.0.1"
            assert api["environment"]["FD_TRIAL_SMTP_MODE"] == "local" and not api.get("secrets")


def start(compose):
    compose("up", "--no-build", "--detach", "--wait", "--wait-timeout", "120")
    address = compose("port", "edge", "8443", capture=True)
    assert re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", address), address
    base = "https://localhost:" + address.split(":")[1]
    deadline = monotonic() + 30
    while True:
        # A running Caddy container may still be generating its first local CA.
        root = compose("exec", "-T", "edge", "sh", "-c",
                       "test ! -s /data/caddy/pki/authorities/local/root.crt || "
                       "cat /data/caddy/pki/authorities/local/root.crt", capture=True)
        if root:
            context = ssl.create_default_context(cadata=root)
            http = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
            try:
                with http.open(base + "/health", timeout=5) as reply:
                    health = json.load(reply)
                break
            except OSError:
                if monotonic() > deadline:
                    raise
        if monotonic() > deadline:
            raise RuntimeError("Local TLS did not become ready")
        sleep(1)
    assert health["status"] == "ok" and health["mode"] == "local_paper"
    assert health["exchange"] and health["quotes"] == "local_synthetic"

    def request(path, body=None, token=None, *, expected=200):
        headers = {"Content-Type": "application/json", "Origin": base}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = json.dumps(body).encode() if body is not None else None
        try:
            response = http.open(Request(base + path, data=data, headers=headers), timeout=15)
        except HTTPError as error:
            if error.code != expected:
                raise
            response = error
        with response:
            assert response.status == expected, (path, response.status)
            assert response.headers["X-Frame-Options"] == "DENY"
            if response.status == 204:
                assert not response.read()
                return None
            if response.headers.get_content_type() == "application/json":
                return json.load(response)
            return response.read()

    assert b"manifest.webmanifest" in request("/")
    assert request(AUTH + "/trial")["enabled"] is True
    for path in ("/openapi.json", "/api/v1/accounts", "/api/v1/tokens", EXCHANGE + "/venues",
                 EXCHANGE + "/connections", EXCHANGE + "/developer", EXCHANGE + "/invitations"):
        request(path, expected=404)
    return request, root


def mail_code(compose, email, count):
    # Mailpit binds only to gateway loopback. Pass its code directly through a
    # captured pipe, never through a process argument, command log or artifact.
    return compose("exec", "-T", "api", "python", "-c", r"""
import json, re, sys
from time import monotonic, sleep
from urllib.request import urlopen
def get(path):
    with urlopen("http://127.0.0.1:8025/api/v1/" + path, timeout=5) as response:
        return json.load(response)
email, count = json.load(sys.stdin)
deadline = monotonic() + 15
while monotonic() < deadline:
    items = [m for m in get("messages")["messages"] if [to["Address"] for to in m["To"]] == [email]]
    if len(items) >= count:
        break
    sleep(.25)
assert len(items) == count
message = get("message/" + items[0]["ID"])
code, = re.findall(r"(?m)^([a-f0-9]{32})\r?$", message["Text"])
print(code)
""", capture=True, stdin=json.dumps([email, count]))


def check_stream(compose, root, login):
    # Reuse the image's websockets client. Resolve only the Docker peer while
    # checking the same localhost certificate and WSS origin as the browser.
    compose("exec", "-T", "api", "python", "-c", """
import json, socket, ssl, sys
from websockets.sync.client import connect
root, session = json.load(sys.stdin)
with connect("wss://localhost:8443/api/v1/exchange/stream?symbol=BTCUSDT",
             ssl=ssl.create_default_context(cadata=root), sock=socket.create_connection(("edge", 8443), timeout=10),
             proxy=None, origin="https://localhost:8443") as ws:
    ws.send(json.dumps({"type": "subscribe", "token": session["access_token"]}))
    message = json.loads(ws.recv(timeout=10))
    assert message["market"] and message["account"]["user"]["id"] == session["user_id"]
""", stdin=json.dumps([root, login]))


def rehearse(compose):
    request, root = start(compose)
    admin = dict(email="admin@example.com", password=secrets.token_hex(18))
    customer = dict(email="trader@example.com", password=secrets.token_hex(18))
    register, login = AUTH + "/register", AUTH + "/login"
    assert request(register, admin, expected=403)["error"]["code"] == "trial_required"
    compose("exec", "-T", "api", "python", "launch.py", "trial-invite", "--email", admin["email"])
    first = request(register, dict(admin, trial_code=mail_code(compose, admin["email"], 1)), expected=201)
    assert first["is_admin"] is False
    token = request(login, admin)["access_token"]
    invite = dict(email=customer["email"], current_password=admin["password"])
    request(INVITE, invite, token, expected=403)
    compose("exec", "-T", "api", "python", "launch.py", "admin", "--email", admin["email"], "--grant")
    request(PORTFOLIO, token=token, expected=401)
    admin_token = request(login, admin)["access_token"]
    request(INVITE, invite, admin_token, expected=201)
    wrong = request(register, dict(customer, trial_code="0" * 32), expected=400)
    assert wrong["error"]["code"] == "trial_invalid_code"
    member = request(register, dict(customer, trial_code=mail_code(compose, customer["email"], 1)), expected=201)
    assert member["is_admin"] is False
    assert request(USERS, token=admin_token)["total"] == 2
    session = request(login, customer)
    assert session["user_id"] == member["id"]
    token = session["access_token"]
    request(USERS, token=token, expected=403)
    request(INVITE, dict(email="another@example.com", current_password=customer["password"]), token, expected=403)
    assert request(PORTFOLIO, token=token)["user"]["id"] == member["id"]
    check_stream(compose, root, session)
    order = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                 limit_price="100", post_only=True, request_id=str(uuid4()),
                 quoted_at=request(EXCHANGE + "/markets?symbol=BTCUSDT")["time"])
    placed = request(EXCHANGE + "/orders", order, token)
    assert placed["event"] == "HOLD" and not placed["replayed"]
    print("TLS, WSS, invite-only enrollment, roles and a synthetic order verified.")

    request(AUTH + "/trial/request-reset", dict(email=customer["email"]), expected=202)
    reset = dict(email=customer["email"], code=mail_code(compose, customer["email"], 2),
                 new_password=secrets.token_hex(18))
    request(AUTH + "/trial/reset", reset, expected=204)
    request(PORTFOLIO, token=token, expected=401)
    request(login, customer, expected=401)
    customer["password"] = reset["new_password"]
    new_session = request(login, customer)
    assert new_session["user_id"] == session["user_id"]
    assert request(PORTFOLIO, token=new_session["access_token"])["user"]["id"] == member["id"]

    compose("down")
    request, retained = start(compose)
    assert root == retained
    request(PORTFOLIO, token=new_session["access_token"], expected=401)
    token = request(login, customer)["access_token"]
    retry = request(EXCHANGE + "/orders", order, token)
    assert retry["replayed"] and retry["id"] == placed["id"]
    admin_token = request(login, admin)["access_token"]
    assert request(USERS, token=admin_token)["total"] == 2
    disable = dict(action="disable", reason="End of offline trial",
                   request_id=str(uuid4()), password=admin["password"])
    request(USERS + "/" + member["id"], disable, admin_token)
    request(PORTFOLIO, token=token, expected=401)
    request(login, customer, expected=403)
    assert request(USERS, token=admin_token)["active"] == 1
    print("Reset, revocation, CA, roles, durable order replay and customer deactivation verified.")


def main():
    if not __debug__:
        raise SystemExit("Run the rehearsal without Python optimization")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subnet", type=IPv4Network, help="Unused private /27 if Docker's default pools are full")
    subnet = parser.parse_args().subnet
    env = {key: value for key, value in local_env().items() if not key.startswith("FD_TRIAL_")}
    # Even if the operator's normal configuration selects a public feed, the
    # trial must resolve to synthetic. Check the merged plan before starting.
    env.update(FD_TRIAL_HTTPS_PORT="0", EXCHANGE_QUOTE_SOURCE="public")
    with TemporaryDirectory() as directory:
        files = [TRIAL]
        if subnet:
            private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            if subnet.prefixlen != 27 or not any(subnet.subnet_of(IPv4Network(p)) for p in private):
                parser.error("Choose a free RFC 1918 /27 subnet")
            networks = {
                name: {"ipam": {"config": [{"subnet": str(block)}]}}
                for name, block in zip(("backend", "frontend"), subnet.subnets())
            }
            overlay = Path(directory) / "networks.json"
            overlay.write_text(json.dumps({"networks": networks}), encoding="utf-8")
            files.append(str(overlay))
        compose = project(env, *files)
        check_config(env, compose)
        try:
            compose("build")
            rehearse(compose)
        finally:
            compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
