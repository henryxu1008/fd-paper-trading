"""Rehearse the complete customer trial using only an isolated local Compose project."""

import argparse
import json
import re
import secrets
import socket
import ssl
import sys
from decimal import Decimal
from functools import partial
from http.client import HTTPSConnection
from ipaddress import IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from exchange_compose import ROOT, local_env, project

TRIAL = "compose.exchange.trial.yaml"
QUOTES = "compose.exchange.trial.quotes.yaml"
AUTH = "/api/v1/auth"
EXCHANGE = "/api/v1/exchange"
INVITE = EXCHANGE + "/admin/trial/invitations"
PORTFOLIO = EXCHANGE + "/portfolio"
USERS = EXCHANGE + "/admin/users"


def check_quotes(compose, *, offline=False):
    plan = json.loads(compose("config", "--format", "json", capture=True))
    services = plan["services"]
    api, feed = services["api"], services["quote-feed"]
    assert api["environment"]["FD_TRIAL_LIVE_QUOTES"] == "1"
    assert api["environment"]["EXCHANGE_QUOTE_SOURCE"] == "synthetic"
    assert api["network_mode"] == "service:gateway" and "quote-feed" in api["depends_on"]
    assert set(services["gateway"]["networks"]) == {"backend"}
    assert all(services[name]["network_mode"] == "service:gateway" for name in ("db", "worker", "observer"))
    assert [k for k, v in services.items() if v.get("ports")] == ["edge"]
    assert [k for k, v in services.items() if "quote-egress" in v.get("networks", {})] == ["quote-feed"]
    assert set(feed["networks"]) == {"backend", "quote-egress"}
    assert feed["build"] == api["build"] and feed["build"]["target"] == "exchange"
    assert feed["read_only"] and feed["cap_drop"] == ["ALL"] and "no-new-privileges:true" in feed["security_opt"]
    assert not any(feed.get(k) for k in ("environment", "env_file", "secrets", "volumes", "configs",
                                        "network_mode", "privileged", "cap_add", "ports"))
    if offline:
        assert feed["entrypoint"] == ["python", "-c", FIXTURE]
        assert all(plan["networks"][name]["internal"] for name in feed["networks"])
    else:
        assert "fd_paper_trading.paper_exchange.quote_reader:app" in feed["entrypoint"]
        assert not plan["networks"]["quote-egress"].get("internal")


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
        assert "quote-feed" not in services
        check_quotes(partial(render, "-f", QUOTES))
        assert [key for key, service in services.items() if service.get("ports")] == ["edge"]
        for name in ("api", "worker", "observer"):
            settings = services[name]["environment"]
            assert settings["FD_TRIAL_ENABLED"] == "1" and settings["EXCHANGE_QUOTE_SOURCE"] == "synthetic"
        ports = services["edge"]["ports"]
        assert all(p["host_ip"] == "127.0.0.1" for p in ports)
        api = services["api"]
        assert api["environment"]["FD_TRIAL_PUBLIC_SIGNUP"] == "0"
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


def local_https(port, root):
    # Docker binds IPv4 only. Connect there directly and keep localhost for
    # TLS verification and SNI. Trying IPv6 first costs ~2 s/request on Windows.
    context = ssl.create_default_context(cadata=root)

    class LocalConnection(HTTPSConnection):
        def connect(self):
            if self.host != "localhost" or self.port != port:
                raise RuntimeError("Unexpected trial endpoint")
            with socket.create_connection(("127.0.0.1", port), self.timeout) as sock:
                self.sock = context.wrap_socket(sock, server_hostname="localhost")

    class LocalHandler(HTTPSHandler):
        def https_open(self, req):
            return self.do_open(LocalConnection, req)

    return build_opener(ProxyHandler({}), LocalHandler())


def start(compose, *, quotes="local_synthetic"):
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
            http = local_https(int(address.split(":")[1]), root)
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
    assert health["exchange"] and health["quotes"] == quotes

    def request(path, body=None, token=None, *, expected=200, method=None):
        headers = {"Content-Type": "application/json", "Origin": base}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = json.dumps(body).encode() if body is not None else None
        try:
            response = http.open(Request(base + path, data=data, headers=headers, method=method), timeout=15)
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


def feedback(compose, request, admin, manager, customer):
    # A separately invited account takes the existing scoped support role.
    agent = dict(email="agent@example.com", password=secrets.token_hex(18))
    request(INVITE, dict(email=agent["email"], current_password=admin["password"], batch="team"),
            manager, expected=201)
    registered = request(AUTH + "/register", dict(agent, trial_code=mail_code(compose, agent["email"], 1)),
                         expected=201)
    grant = dict(role="support", previous_role="member", reason="Local support rehearsal",
                 password=admin["password"], request_id=str(uuid4()))
    request(USERS + "/" + registered["id"] + "/role", grant, manager)
    operator = request(AUTH + "/login", agent)["access_token"]
    request(INVITE, token=operator, expected=403)
    support = EXCHANGE + "/support"
    request(support + "?staff=true", token=customer, expected=403)
    question = dict(title="First order", text="Where is my order?", category="onboarding", request_id=str(uuid4()))
    ticket = request(support, question, customer)
    assert ticket["due_at"] == ticket["created"] + 86400
    assert request(support, question, customer)["id"] == ticket["id"]
    url = support + "/" + str(ticket["id"])
    queue = request(support + "?staff=true&batch=pilot-a&category=onboarding", token=manager)
    assert len(queue["items"]) == 1 and queue["items"][0]["batch"] == "pilot-a"
    assert request(support + "?staff=true&batch=team", token=manager)["items"] == []
    request(url + "?staff=true", token=operator, expected=404)
    action = dict(action="assign", assignee_id=registered["id"], request_id=str(uuid4()))
    assert request(url + "?staff=true", action, manager)["assignee_id"] == registered["id"]
    for name, text in [("reply", "Open Orders"), ("resolve", "Located the order"), ("followup", "All set?")]:
        result = request(url + "?staff=true", dict(action=name, text=text, request_id=str(uuid4())), operator)
        assert result["first_response_at"] and result["mine"]
    assert result["resolved_at"] and result["state"] == "resolved"
    rating = dict(action="rate", rating=5, request_id=str(uuid4()))
    closed = request(url, rating, customer)
    assert closed["state"] == "closed" and closed["rating"] == 5 and closed["closed_at"]
    assert request(url, rating, customer) == closed
    assert "batch" not in closed and "assignee_id" not in closed
    print("Customer feedback, scoped assignment, first response, follow-up and rating verified.")
    return url, closed


def rehearse(compose):
    request, root = start(compose)
    assert request(AUTH + "/trial")["public_signup"] is False
    admin = dict(email="admin@example.com", password=secrets.token_hex(18))
    customer = dict(email="trader@example.com", password=secrets.token_hex(18))
    register, login = AUTH + "/register", AUTH + "/login"
    assert request(register, admin, expected=403)["error"]["code"] == "trial_required"
    compose("exec", "-T", "api", "python", "launch.py", "trial-invite", "--email", admin["email"])
    first = request(register, dict(admin, trial_code=mail_code(compose, admin["email"], 1)), expected=201)
    assert first["is_admin"] is False
    token = request(login, admin)["access_token"]
    invite = dict(email=customer["email"], current_password=admin["password"], batch="pilot-a")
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
    progress = EXCHANGE + "/trial/progress"
    first_visit = request(progress, token=token)
    assert first_visit["verified_at"] and first_visit["login_at"] and first_visit["funded_at"] is None
    assert request(PORTFOLIO, token=token)["user"]["id"] == member["id"]
    assert request(progress, token=token)["funded_at"]
    check_stream(compose, root, session)
    order = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                 limit_price="100", post_only=True, request_id=str(uuid4()),
                 quoted_at=request(EXCHANGE + "/markets?symbol=BTCUSDT")["time"])
    placed = request(EXCHANGE + "/orders", order, token)
    assert placed["event"] == "HOLD" and not placed["replayed"]
    milestones = request(progress, token=token)
    assert milestones["first_order_at"]
    assert request(INVITE, token=admin_token)["batches"] == [
        dict(batch="pilot-a", invited=1, verified=1, logged_in=1, funded=1, first_order=1, pending=0)]
    print("TLS, WSS, invite-only enrollment, progress and first order verified.")
    ticket_url, closed = feedback(compose, request, admin, admin_token, token)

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
    manual = request(INVITE + "/manual", dict(count=2, valid_days=7, initial_usdt=3250,
                     current_password=admin["password"], batch="offline"), admin_token, expected=201)["items"]
    assert len(manual) == 2 and manual[0]["code"] != manual[1]["code"]
    assert all(item["email"] is None and item["delivery"] == "manual" for item in manual)

    compose("down")
    request, retained = start(compose)
    assert root == retained
    request(PORTFOLIO, token=new_session["access_token"], expected=401)
    token = request(login, customer)["access_token"]
    retry = request(EXCHANGE + "/orders", order, token)
    assert retry["replayed"] and retry["id"] == placed["id"]
    admin_token = request(login, admin)["access_token"]
    assert request(USERS, token=admin_token)["total"] == 3
    assert request(progress, token=token) == milestones
    assert request(ticket_url, token=token) == closed
    disable = dict(action="disable", reason="End of offline trial",
                   request_id=str(uuid4()), password=admin["password"])
    request(USERS + "/" + member["id"], disable, admin_token)
    request(PORTFOLIO, token=token, expected=401)
    request(login, customer, expected=403)
    request(ticket_url, token=token, expected=401)
    assert request(USERS, token=admin_token)["active"] == 2
    print("Reset, revocation, CA, roles, durable order replay and customer deactivation verified.")

    enable = dict(disable, action="enable", request_id=str(uuid4()))
    account_path = USERS + "/" + member["id"]
    request(account_path, enable, admin_token)
    token = request(login, customer)["access_token"]
    privacy = EXCHANGE + "/privacy"
    verify = dict(current_password=customer["password"])
    confirm = dict(verify, confirm_email=customer["email"])
    assert request(privacy, token=token)["blockers"] == ["active_orders"]
    data = request(privacy + "/export", verify, token)
    assert data["user_id"] == member["id"] and data["orders"][0]["id"] == placed["id"]
    assert data["tickets"] and data["ticket_messages"] and admin["email"] not in json.dumps(data)
    request(privacy + "/close", confirm, token, expected=409)
    request(EXCHANGE + "/orders/" + placed["id"] + "/cancel", dict(request_id=str(uuid4())), token)
    request(privacy + "/close", confirm, token, expected=204)
    request(privacy, token=token, expected=401)
    request(account_path, dict(enable, request_id=str(uuid4())), admin_token, expected=404)
    request(ticket_url + "?staff=true", token=admin_token, expected=404)
    assert request(INVITE, token=admin_token)["registered"] == 2
    # Codes survive a full service restart but must not be recoverable via the directory.
    directory = request(INVITE + "?batch=offline", token=admin_token)
    assert directory["pending"] == 2 and all("code" not in row for row in directory["items"])
    request(INVITE + "/" + manual[1]["id"] + "/revoke", dict(current_password=admin["password"]),
            admin_token, expected=204)
    recipient = dict(email="offline-seat@example.com", password=secrets.token_hex(18))
    request(register, dict(recipient, trial_code=manual[1]["code"]), expected=400)
    request(register, dict(recipient, trial_code=manual[0]["code"]), expected=201)
    request(register, dict(recipient, trial_code=manual[0]["code"]), expected=400)
    activated = request(login, recipient)["access_token"]
    assert request(progress, token=activated)["email_verified"] is False
    assert request(PORTFOLIO, token=activated)["grant"] == "3250"
    assert request(EXCHANGE + "/accounting", token=activated)["ok"]
    print("Manual seats, single-use registration, custom funding and reconciliation verified.")
    marker = "trial-log-" + secrets.token_hex(12)
    request(USERS + "?q=" + marker, token=admin_token)
    logs = compose("logs", "--no-color", "api", "edge", "db", capture=True)
    assert all(item["code"] not in logs for item in manual)
    assert all(value not in logs for value in (marker, customer["email"], customer["password"], token))
    print("Private export, closure, account retirement and log minimization verified.")


def public_signup(compose):
    request, _ = start(compose)
    assert request(AUTH + "/trial")["public_signup"] is True
    visitor = dict(email="open@example.com", password=secrets.token_hex(18))
    account = request(AUTH + "/register", visitor, expected=201)
    assert account["is_admin"] is False
    token = request(AUTH + "/login", visitor)["access_token"]
    request(USERS, token=token, expected=403)
    assert request(EXCHANGE + "/trial/progress", token=token)["email_verified"] is False
    assert request(PORTFOLIO, token=token)["grant"] == "10000"
    assert request(EXCHANGE + "/accounting", token=token)["ok"]
    print("Public signup, unverified address, ordinary permissions and opening grant verified.")
    return visitor


# Replace only upstream I/O inside the disposable reader. The real ASGI
# protocol, internal HTTP streams, source parsers, tape, and scheduler run.
FIXTURE = """
import asyncio, time
from decimal import Decimal
from pathlib import Path
import uvicorn
from fd_paper_trading.paper_exchange import quote_reader as reader
from fd_paper_trading.paper_exchange.catalogue import PAIRS

# No default route, credential files or database socket in this container.
assert not any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])
assert not any(Path(path).exists() for path in (
    "/venue-login/password", "/venue-keys/totp.key", "/run/secrets/trial_smtp_password",
    "/var/run/postgresql/.s.PGSQL.5432",
))
def ms():
    return int(time.time() * 1000) - 200

def price(symbol):
    return {"BTCUSDT": "45678.25", "EURUSD": "1.2345", "XAUUSD": "2543.21"}.get(symbol, PAIRS[symbol].anchor)

def depth(symbol):
    mid = Decimal(price(symbol))
    tick = PAIRS[symbol].price_step
    return [str(mid - tick), str(mid + tick)]

async def stream(source):
    while True:
        at = ms()
        if source == "spot":
            for symbol in reader.CRYPTO:
                px = price(symbol)
                bid, ask = depth(symbol)
                yield dict(stream=symbol.lower()+"@ticker", data=dict(E=at, c=px, o=px, h=px, l=px, v="50"))
                yield dict(stream=symbol.lower()+"@depth20",
                           data=dict(E=at, lastUpdateId=at, bids=[[bid, "5"]], asks=[[ask, "5"]]))
        else:
            assert source == "fx"
            yield [dict(market=name, updatedAt=at, mark=price(s), index=price(s)) for s, name in reader.FX.items()]
        await asyncio.sleep(.7)

async def read(source, url, *, body=None, params=None):
    if url.endswith("/time"):
        return {"serverTime": int(time.time() * 1000)}
    if source == "xyz":
        coin = body.get("coin") or body["req"]["coin"]
        symbol = next(s for s, value in reader.XYZ.items() if value == coin)
        if body["type"] == "l2Book":
            return dict(coin=coin, time=ms(), levels=[[dict(px=px, sz="5")] for px in depth(symbol)])
        interval = body["req"]["interval"]
    else:
        interval = params["interval"]
        symbol = params["symbol"] if source == "spot" else next(
            s for s, name in reader.FX.items() if name.replace("/", "%2F") in url)
    step = reader.TIMEFRAMES[interval] * 1000
    at = ms() // step * step - step
    px = price(symbol)
    if source == "spot":
        return [[at, px, px, px, px, "5"]]
    end = int(time.time() * 1000) // step * step
    stamps = range(end - (100 if interval == "15m" else 1) * step, end, step)
    if source == "fx":
        return {"data": [dict(time=t, open=px, high=px, low=px, close=px) for t in stamps]}
    return [dict(t=t, s=coin, i=interval, o=px, h=px, l=px, c=px, v="5") for t in stamps]

reader._read, reader._websocket = read, stream
uvicorn.run(reader.app, host="0.0.0.0", port=8080, ws="none", access_log=False)
"""


def observed(request, *, disconnected=False):
    deadline = monotonic() + 35
    while monotonic() < deadline:
        page = request(EXCHANGE + "/markets")
        assert page["source"] == "trial_quotes"
        rows = {m["symbol"]: m for m in page["markets"]}
        assert len(rows) == len(page["markets"]) == 26 and "XGUSD" not in rows
        if disconnected:
            if all(m["quality"] in ("stale", "closed") and not m["open"] for m in rows.values()):
                assert rows["BTCUSDT"]["quality"] == "stale"
                return page["time"]
        elif all(m["observed_at"] and m["quality"] in ("ok", "closed") for m in rows.values()):
            sources = {"crypto": "binance_spot", "forex": "gtrade_fx",
                       "stock": "hyperliquid_xyz", "commodities": "hyperliquid_xyz"}
            for row in rows.values():
                assert row["source"] == sources[row["category"]]
                assert row["book_kind"] == ("simulated" if row["category"] == "forex" else "public")
                assert Decimal(row["bid"]) < Decimal(row["ask"])
                assert row["open"] == (row["quality"] == "ok")
            assert rows["BTCUSDT"]["open"]
            assert {row["category"] for row in rows.values()} == set(sources)
            for symbol, px in (("BTCUSDT", "45678.25"), ("EURUSD", "1.2345"), ("XAUUSD", "2543.21")):
                assert Decimal(rows[symbol]["price"]) == Decimal(px)
            return page["time"]
        sleep(.5)
    raise RuntimeError("Expected trial feed state was not observed")


def check_statistics(request):
    # Exercise the actual reader budget, including a possible 15-minute rollover.
    deadline = monotonic() + 110
    while monotonic() < deadline:
        data = request(EXCHANGE + "/markets")
        rolling = [m for m in data["markets"] if m["category"] == "crypto"]
        refs = [m for m in data["markets"] if m["category"] != "crypto"]
        assert len(rolling) == 10 and len(refs) == 16
        assert all(m.get("statistics") is None for m in rolling)
        if not all(m.get("statistics", {}).get("status") == "ready" for m in refs):
            sleep(2)
            continue
        for row in refs:
            window = row["statistics"]
            assert window["count"] == window["expected"] == 96
            assert window["interval"] == "15m" and window["through"] % 900 == 0
            assert 0 <= data["time"] - window["through"] < 990
            assert row["change_pct"] == 0 and row["high"] == row["low"]
            assert row["volume"] == (None if row["category"] == "forex" else 480)
        print("All reference windows populated from 96 complete bars with source-specific volume.")
        return
    raise RuntimeError("Trial statistics never became ready")


def start_copy(request, token):
    path = EXCHANGE + "/fill-channels"
    request(path, expected=401)
    owner = request(PORTFOLIO, token=token)["user"]["id"]
    channel = request(path, dict(owner=owner, request_id=str(uuid4()), product="spot",
                                 symbol="BTCUSDT", consent=True), token)
    visitor = dict(email="copy@example.com", password=secrets.token_hex(18))
    request(AUTH + "/register", visitor, expected=201)
    follower = request(AUTH + "/login", visitor)["access_token"]
    url = path + "/" + channel["id"]
    preview = request(url, token=follower)
    assert not preview["mine"] and not preview["signals"] and owner not in str(preview)
    terms = dict(request_id=str(uuid4()), budget="200", fixed="20", slippage_pct="1",
                 stop_pct="15", leverage=1, quoted_at=observed(request))
    receipt = request(url + "/copy", terms, follower)
    assert not receipt["replayed"] and request(url + "/copy", terms, follower)["replayed"]
    return url, follower


def verify_copy(request, token, url, follower):
    def wait_for(expected_active):
        deadline = monotonic() + 30
        while monotonic() < deadline:
            wallet = request(PORTFOLIO, token=follower)
            assert not wallet["holdings"] and not wallet["active"]
            if expected_active and wallet["copies"] and wallet["copies"][0]["fills"] == 1:
                assert Decimal(wallet["available"]) == 9800
                return
            if not expected_active and not wallet["copies"]:
                return
            sleep(1)
        raise RuntimeError("Follower did not advance")

    wait_for(True)
    signals = request(url, token=follower)["signals"]
    assert len(signals) == 1 and set(signals[0]) == {"kind", "side", "price", "occurred_at"}
    request(url, token=follower, method="DELETE", expected=404)
    request(url, token=token, method="DELETE")
    request(url, token=follower, expected=404)
    wait_for(False)
    assert request(EXCHANGE + "/accounting", token=follower)["ok"]
    print("Opt-in, deduplication, limited disclosure, copy settlement and withdrawal verified.")


def live_quotes(compose, visitor):
    request, root = start(compose, quotes="trial_quotes")
    session = request(AUTH + "/login", visitor)
    token = session["access_token"]
    observed(request)
    check_stream(compose, root, session)
    request(EXCHANGE + "/markets?symbol=XGUSD", expected=404)
    for symbol in ("BTCUSDT", "EURUSD", "XAUUSD"):
        deadline = monotonic() + 15
        while True:
            page = request(EXCHANGE + "/markets?symbol=" + symbol)
            detail = page["detail"]
            if detail["candles"]:
                assert detail["book"]["asks"] and detail["book"]["bids"]
                row = next(m for m in page["markets"] if m["symbol"] == symbol)
                assert detail["source"] == row["source"] and detail["candles"][-1]["close"] == row["price"]
                break
            if monotonic() > deadline:
                raise RuntimeError("Missing offline chart for " + symbol)
            sleep(.5)
    url, follower = start_copy(request, token)
    orders = EXCHANGE + "/orders"
    buy = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.01", request_id=str(uuid4()),
               quoted_at=observed(request))
    filled = request(orders, buy, token)
    assert filled["event"] == "BUY" and not filled["replayed"]
    assert Decimal(filled["execution"]["price"]) == Decimal("45678.26")
    verify_copy(request, token, url, follower)
    check_statistics(request)
    resting = dict(buy, request_id=str(uuid4()), quoted_at=observed(request), limit_price="100", post_only=True)
    pending = request(orders, resting, token)
    assert pending["event"] == "HOLD"
    print("All 26 trial symbols, three source protocols, charts, WSS and simulated spot fill verified.")
    compose("stop", "--timeout", "2", "quote-feed")
    stale = dict(buy, request_id=str(uuid4()), quoted_at=observed(request, disconnected=True))
    assert request(orders, stale, token, expected=409)["error"]["code"] == "feed_stale"
    cancel = request(orders + "/" + pending["id"] + "/cancel", dict(request_id=str(uuid4())), token)
    assert cancel["event"] == "CANCEL" and cancel["id"] == pending["id"]
    print("Feed loss blocks placements without disabling cancellation.")
    compose("down")
    request, retained = start(compose, quotes="trial_quotes")
    assert root == retained
    observed(request)
    session = request(AUTH + "/login", visitor)
    token = session["access_token"]
    retry = request(orders, buy, token)
    assert retry["replayed"] and retry["id"] == filled["id"]
    wallet = request(PORTFOLIO, token=token)
    assert not wallet["active"] and len(wallet["holdings"]) == 1
    assert wallet["holdings"][0]["symbol"] == "BTCUSDT" and Decimal(wallet["holdings"][0]["quantity"]) == Decimal(".01")
    assert request(EXCHANGE + "/accounting", token=token)["ok"]
    print("Quote reader restart, retained holding, original receipt and reconciliation verified.")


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
    if sys.platform == "win32":
        env["COMPOSE_PARALLEL_LIMIT"] = "1"
    with TemporaryDirectory() as directory:
        files = [TRIAL]
        reader_network = {"internal": True}
        if subnet:
            private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            if subnet.prefixlen != 27 or not any(subnet.subnet_of(IPv4Network(p)) for p in private):
                parser.error("Choose a free RFC 1918 /27 subnet")
            backend, rest = subnet.subnets()
            frontend, reader = rest.subnets()
            networks = {
                "backend": {"ipam": {"config": [{"subnet": str(backend)}]}},
                "frontend": {"ipam": {"config": [{"subnet": str(frontend)}]}},
            }
            reader_network["ipam"] = {"config": [{"subnet": str(reader)}]}
            overlay = Path(directory) / "networks.json"
            overlay.write_text(json.dumps({"networks": networks}), encoding="utf-8")
            files.append(str(overlay))
        compose = project(env, *files)
        check_config(env, compose)
        fixture = Path(directory) / "offline-feed.json"
        fixture.write_text(json.dumps({
            "services": {"quote-feed": {"entrypoint": ["python", "-c", FIXTURE]}},
            "networks": {"quote-egress": reader_network},
        }), encoding="utf-8")
        # Use the same generated project name, release image builds, database
        # and certificates across the upgrade. Never start the egress plan.
        quotes = partial(compose, "-f", QUOTES, "-f", str(fixture))
        check_quotes(quotes, offline=True)
        try:
            quotes("build")
            rehearse(compose)
            env["FD_TRIAL_PUBLIC_SIGNUP"] = "1"
            visitor = public_signup(compose)
            compose("down")
            live_quotes(quotes, visitor)
        finally:
            quotes("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
