"""Run safe functional checks against the loopback paper simulator with synthetic accounts."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import httpx


async def account_for(client: httpx.AsyncClient, initial: str) -> tuple[dict, str]:
    identity = {"email": f"qa-{uuid4().hex}@example.invalid", "password": "local-test-only-123"}
    response = await client.post("/api/v1/auth/register", json=identity)
    assert response.status_code == 201, response.text
    response = await client.post("/api/v1/auth/login", json=identity)
    assert response.status_code == 200, response.text
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    response = await client.post("/api/v1/accounts", headers=headers, json={
        "name": "functional-regression", "starting_balance": initial, "asset_classes": ["crypto_spot"],
    })
    assert response.status_code == 201, response.text
    return headers, response.json()["id"]


async def main() -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:38581", trust_env=False, timeout=30) as client:
        assert (await client.get("/health")).json() == {"status": "ok", "mode": "local_paper"}
        headers, account = await account_for(client, "10000")
        other, _ = await account_for(client, "1000")
        path = f"/api/v1/accounts/{account}"
        assert (await client.get(path, headers=other)).status_code == 404
        assert (await client.get(path + "/live", headers=headers)).status_code == 404
        assert (await client.get("/mcp")).status_code == 404
        assert (await client.get("/api/v1/strategies", headers=headers)).status_code == 404

        order = {
            "account_id": account, "symbol": "BTC-USD", "side": "BUY",
            "order_type": "MARKET", "quantity": "0.01",
        }
        bad = await client.post("/api/v1/orders", headers=headers, json={**order, "execution_mode": "live"})
        assert bad.status_code == 400 and "paper_only" in bad.text, bad.text

        # Two ordinary, fully funded orders in parallel must both be recorded exactly once.
        keys = [uuid4().hex, uuid4().hex]
        replies = await asyncio.gather(*(client.post(
            "/api/v1/orders", headers=headers, json={**order, "client_order_id": key},
        ) for key in keys))
        assert all(r.status_code == 202 for r in replies), [r.text for r in replies]
        filled = [r.json() for r in replies]
        assert all(x["status"] == "FILLED" and len(x["fills"]) == 1 for x in filled), filled
        replay = await client.post("/api/v1/orders", headers=headers, json={**order, "client_order_id": keys[0]})
        assert replay.status_code == 202 and replay.json()["id"] == filled[0]["id"], replay.text
        bids = sum(Decimal(f["price"]) * Decimal(f["quantity"]) + Decimal(f["commission"]) + Decimal(f["stamp_tax"])
                   for x in filled for f in x["fills"])
        view = (await client.get(path, headers=headers)).json()
        assert abs(Decimal(view["cash_balance"]) - (Decimal(10000) - bids)) < Decimal("0.0002"), view
        position = (await client.get(path + "/positions", headers=headers)).json()[0]
        assert Decimal(position["quantity"]) == Decimal("0.02"), position

        resting = await client.post("/api/v1/orders", headers=headers, json={
            **order, "order_type": "LIMIT", "limit_price": "45000",
        })
        assert resting.status_code == 202 and resting.json()["status"] == "OPEN", resting.text
        cancelled = await client.delete("/api/v1/orders/" + resting.json()["id"], headers=headers)
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED", cancelled.text
        sold = await client.post("/api/v1/orders", headers=headers, json={
            **order, "side": "SELL", "quantity": "0.02",
        })
        assert sold.status_code == 202 and sold.json()["status"] == "FILLED", sold.text
        pos = (await client.get(path + "/positions", headers=headers)).json()
        assert all(Decimal(p["quantity"]) == 0 for p in pos), pos
        daily = (await client.get(path + "/daily-pnl", headers=headers)).json()
        assert daily["as_of"].endswith("Z") and Decimal(daily["realized_today"]) < 0, daily
        print("PASS: paper-only gates, two users, concurrent valid fills, idempotent replay, cash/position reconciliation, limit cancellation, T+0 sell, UTC P&L")


if __name__ == "__main__":
    asyncio.run(main())
