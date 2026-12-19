"""Loopback-only functional proof; call with seed, trade, or restart in a fresh DB."""

import argparse
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx

_ORIGIN = "http://127.0.0.1:38791"
_ROOT = "/api/v1"
_PAPER = "/paper-perpetual"


def reply(response, status=200):
    assert response.status_code == status, (response.status_code, response.text)
    return response.json()


def login(client, identity):
    session = reply(client.post(_ROOT + "/auth/login", json=identity))
    return {"Authorization": f"Bearer {session['access_token']}"}


def register(client):
    identity = {"email": f"perp-{uuid4().hex}@example.invalid", "password": "fake-local-perp-smoke"}
    reply(client.post(_ROOT + "/auth/register", json=identity), 201)
    return identity


def create_account(client, headers):
    account = reply(client.post(_ROOT + "/accounts", headers=headers, json={
        "name": "preexisting spot", "starting_balance": "1234.50",
    }), 201)
    return account


def seed(client, state):
    identity = register(client)
    headers = login(client, identity)
    owned = create_account(client, headers)
    second = create_account(client, headers)
    other_identity = register(client)
    other = create_account(client, login(client, other_identity))
    path = _ROOT + "/accounts/" + owned["id"]
    reply(client.get(path + _PAPER, headers=headers), 404)
    state.update(identity=identity, account=owned["id"], second=second["id"], foreign=other["id"])
    print("PASS: same preexisting spot login and accounts created before perpetual capability")


def q(obj, name):
    return Decimal(obj[name])


def trade(client, state):
    headers = login(client, state["identity"])
    path = _ROOT + "/accounts/" + state["account"]
    spot_before = reply(client.get(path, headers=headers))
    assert q(spot_before, "cash_balance") == Decimal("1234.50")
    perp = path + _PAPER
    first = reply(client.get(perp, headers=headers))
    other_own = reply(client.get(_ROOT + "/accounts/" + state["second"] + _PAPER, headers=headers))
    assert first["wallet"] == other_own["wallet"]
    assert first["journal"] == other_own["journal"] and len(first["journal"]) == 1
    assert q(first["wallet"], "available") == 10000 and first["position"] is None
    assert first["journal"][0]["kind"] == "GRANT"
    reply(client.get(_ROOT + "/accounts/" + state["foreign"] + _PAPER, headers=headers), 404)
    reply(client.get(perp), 401)
    reply(client.post(perp + "/scenario", headers=headers, json={
        "client_request_id": "invalid-price", "scenario": "UP", "mark_price": "90000",
    }), 422)

    def post(kind, request_id, status=200, **fields):
        return reply(client.post(perp + "/" + kind, headers=headers, json={
            "client_request_id": request_id, **fields,
        }), status)

    long_fields = {"side": "LONG", "quantity": "0.02", "leverage": 10}
    opened = post("open", "long-open", **long_fields)
    hold = opened["snapshot"]
    assert opened["receipt"]["kind"] == "OPEN" and opened["replayed"] is False
    assert q(hold["wallet"], "available") == Decimal("9899.6")
    assert q(hold["wallet"], "reserved") == 100
    assert q(hold["position"], "entry_price") == 50000
    assert post("open", "second-open", status=409, **long_fields)["error"]["code"] == "position_exists"
    reply(client.post(_ROOT + "/accounts/" + state["second"] + _PAPER + "/scenario", headers=headers, json={
        "client_request_id": "other-own-account", "scenario": "DOWN",
    }), 409)
    up = post("scenario", "long-up", scenario="UP")
    assert up["receipt"] is None and q(up["snapshot"]["position"], "unrealized_pnl") == 240
    closed = post("close", "long-close", position_id=hold["position"]["id"])
    assert closed["receipt"]["kind"] == "CLOSE"
    assert q(closed["receipt"], "fee") == Decimal("0.496")
    assert q(closed["receipt"], "realized_pnl") == Decimal("239.104")
    assert q(closed["snapshot"]["wallet"], "available") == Decimal("10239.104")
    assert closed["snapshot"]["position"] is None and q(closed["snapshot"]["wallet"], "reserved") == 0
    assert post("open", "long-open", **long_fields) == {**opened, "replayed": True}
    assert post("open", "long-open", status=409, **{**long_fields, "quantity": "0.03"})["error"]["code"] == "idempotency_conflict"

    post("scenario", "short-reset", scenario="RESET")
    short = post("open", "short-open", side="SHORT", quantity="0.02", leverage=10)
    assert q(short["snapshot"]["wallet"], "available") == Decimal("10138.704")
    forced = post("scenario", "short-forced", scenario="UP")
    assert forced["receipt"]["kind"] == "LIQUIDATION"
    assert q(forced["receipt"], "fee") == 0   # nothing left in isolated collateral after this gap
    assert q(forced["receipt"], "realized_pnl") == Decimal("-100.4")
    assert forced["snapshot"]["position"] is None
    assert q(forced["snapshot"]["wallet"], "available") == q(short["snapshot"]["wallet"], "available")
    assert q(forced["snapshot"]["wallet"], "reserved") == 0
    assert post("close", "already-liquidated", status=409, position_id=short["snapshot"]["position"]["id"])["error"]["code"] == "position_not_active"
    final = reply(client.get(perp, headers=headers))
    assert sum(q(row, "amount") for row in final["journal"]) == q(final["wallet"], "available")
    assert q(reply(client.get(path, headers=headers), 200), "cash_balance") == q(spot_before, "cash_balance")
    state.update(final=final, forced=forced)
    print("PASS: grant once, account scope, market long/cash settlement, short liquidation capped to margin, exact replay, no USD effect")


def restart(client, state):
    headers = login(client, state["identity"])
    perp = _ROOT + "/accounts/" + state["account"] + _PAPER
    start = reply(client.get(perp, headers=headers))
    assert start == state["final"]
    restored = reply(client.post(perp + "/scenario", headers=headers, json={
        "client_request_id": "short-forced", "scenario": "UP",
    }))
    assert restored == {**state["forced"], "replayed": True}
    assert reply(client.get(perp, headers=headers)) == start
    print("PASS: restart retains mark, wallet, journal and liquidation; same request still replays exactly once")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "trade", "restart"))
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    db = {} if args.phase == "seed" else json.loads(args.state.read_text(encoding="utf-8"))
    with httpx.Client(base_url=_ORIGIN, timeout=15, trust_env=False) as client:
        {"seed": seed, "trade": trade, "restart": restart}[args.phase](client, db)
    args.state.write_text(json.dumps(db), encoding="utf-8")


if __name__ == "__main__":
    main()
