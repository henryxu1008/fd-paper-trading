"""Interoperate with a real signed webhook, including redelivery after restart."""

import base64
import json
import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from standardwebhooks.webhooks import Webhook

from test_exchange_webhooks import create, show, site
from test_paper_exchange import order, submit, venue


@pytest.mark.parametrize("port", [39481, 39482])
async def test_receiver_verifies_challenge_bytes_and_duplicate_deliveries(tmp_path, port, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "sdk" / "python"))
    from receiver import create_receiver

    secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    verifier = Webhook(secret)
    path = tmp_path / "events.sqlite3"
    challenge = secrets.token_urlsafe(32)
    event = {"id": "test.42", "type": "ledger.entry", "data": {"kind": "FILL"}}
    body = json.dumps(event).encode()
    now = datetime.now(UTC)

    def headers(at):
        return {"webhook-id": event["id"], "webhook-timestamp": str(int(at.timestamp())),
                "webhook-signature": verifier.sign(event["id"], at, body)}

    for _ in range(2):
        app = create_receiver(secret, path)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url=f"http://127.0.0.1:{port}") as client:
            assert (await client.options("/webhook", headers={"webhook-challenge": "x"})).status_code == 400
            proof = await client.options("/webhook", headers={"webhook-challenge": challenge})
            assert proof.status_code == 204
            verifier.verify_endpoint_verification_response(challenge, proof.headers["webhook-challenge-response"])
            assert (await client.post("/webhook", headers=headers(now), content=body + b" ")).status_code == 400
            assert (await client.post("/webhook", headers=headers(now - timedelta(hours=1)),
                                      content=body)).status_code == 400
            assert (await client.post("/webhook", headers=headers(now), content=body)).status_code == 204
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM inbox").fetchall() == [("test.42", "FILL")]


async def test_ledger_to_sdk_inbox(site, monkeypatch, tmp_path):
    """Use both production adapters and substitute only the TCP connection."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "sdk" / "python"))
    from receiver import create_receiver

    grant = await create(site)
    path = tmp_path / "ledger.sqlite3"
    transport = httpx.ASGITransport(app=create_receiver(grant["secret"], path))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    await submit(site, order())
    runtime = site.app.state.exchange_runtime
    assert await runtime._invoke("webhooks", 0) == (1, 0)
    hook = (await show(site))["webhook"]
    assert hook["last_status"] == 204 and hook["delivered"] == 1
    assert await runtime._invoke("webhooks", 0) == (0, 0)
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT * FROM inbox").fetchall()
        assert len(rows) == 1 and rows[0][0] == hook["last_event_id"] and rows[0][1]
