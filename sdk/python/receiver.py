"""Run after installing the SDK with its receiver extra. Loopback only."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response
from standardwebhooks.webhooks import WebhookVerificationError

from fd_paper_sdk.webhook import Receiver


def remember(path: Path, event: dict) -> None:
    # The durable side effect in this example is a single inbox insert. In a
    # real consumer, commit local business work with the deduplication record.
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS inbox (id TEXT PRIMARY KEY, kind TEXT NOT NULL)")
        db.execute("INSERT INTO inbox VALUES (?, ?) ON CONFLICT(id) DO NOTHING",
                   (event["id"], event["data"]["kind"]))


def create_receiver(secret: str, path: Path) -> FastAPI:
    from starlette.concurrency import run_in_threadpool

    receiver = Receiver(secret)
    app = FastAPI(openapi_url=None, redirect_slashes=False)

    @app.options("/webhook")
    async def prove(request: Request):
        try:
            proof = receiver.challenge(request.headers.get("webhook-challenge", ""))
        except ValueError:
            return Response(status_code=400)
        return Response(status_code=204, headers={"webhook-challenge-response": proof})

    @app.post("/webhook")
    async def receive(request: Request):
        for key in ("webhook-signature", "webhook-id", "webhook-timestamp"):
            if len(request.headers.getlist(key)) != 1:
                return Response(status_code=400)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 16384:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            event = receiver.verify(bytes(body), request.headers)
        except (WebhookVerificationError, ValueError):
            return Response(status_code=400)
        await run_in_threadpool(remember, path, event)
        return Response(status_code=204)

    return app


if __name__ == "__main__":
    port = int(os.environ.get("FD_PAPER_PORT", "38981"))
    if port not in (38981, 39081):
        raise SystemExit("Use 38981 or 39081 for a host-side receiver")
    application = create_receiver(os.environ["FD_PAPER_WEBHOOK_SECRET"],
                                  Path(os.environ.get("FD_PAPER_INBOX", "fd-paper-inbox.sqlite3")))
    uvicorn.run(application, host="127.0.0.1", port=39481 if port == 38981 else 39482,
                proxy_headers=False, access_log=False)
