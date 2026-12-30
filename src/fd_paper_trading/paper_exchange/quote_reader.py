"""Credential-free egress process. Only named public observations flow into the trial.

No caller-supplied URLs, bodies, headers, subscriptions or forwarding protocol.
The API and ledger remain on the internal Docker network.
"""

import asyncio
import json
import logging
import time
from contextlib import aclosing, asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .catalogue import TIMEFRAMES
from .public_data import CRYPTO, REST, SPOT_STREAMS, WSS
from .trial_quotes import FX, XYZ, XYZ_INTERVAL

log = logging.getLogger(__name__)
INFO = "https://api.hyperliquid.xyz/info"
GAINS = "https://api.gains.trade/v1/arbitrum"
PRICES = "wss://api.gains.trade/v1/arbitrum/ws"


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        app.state.client = client
        app.state.active = set()
        app.state.cooldown = {}
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _blocked(source):
    return app.state.cooldown.get(source, 0) > time.monotonic()


def _pause(source, response):
    if response.status_code in (403, 418, 429, 451):
        retry = response.headers.get("Retry-After", "")
        delay = max(60, int(retry)) if retry.isdecimal() else 300
        app.state.cooldown[source] = time.monotonic() + delay


async def _read(source, url, *, body=None, params=None):
    if _blocked(source):
        raise HTTPException(503)
    try:
        client = app.state.client
        result = await client.get(url, params=params) if body is None else await client.post(url, json=body)
        _pause(source, result)
        return result.raise_for_status().json()
    except (ValueError, httpx.HTTPError):
        raise HTTPException(502) from None


@app.get("/time")
async def clock():
    return await _read("spot", REST + "/time")


@app.get("/bars/{symbol}/{interval}")
async def bars(symbol: str, interval: str):
    if interval not in TIMEFRAMES:
        raise HTTPException(404)
    if symbol in CRYPTO:
        return await _read("spot", REST + "/klines", params=dict(symbol=symbol, interval=interval, limit=300))
    stop = int(time.time() * 1000)
    start = stop - TIMEFRAMES[interval] * 300_000
    if symbol in XYZ:
        # One history call per three seconds across all symbols and visitors.
        # Together with 12 public books per 3s this leaves room under 1200/min.
        if _blocked("history"):
            raise HTTPException(429)
        app.state.cooldown["history"] = time.monotonic() + 3
        req = dict(coin=XYZ[symbol], interval=interval, startTime=start, endTime=stop)
        return await _read("xyz", INFO, body=dict(type="candleSnapshot", req=req))
    if symbol in FX:
        market = FX[symbol].replace("/", "%2F")
        return await _read("fx", f"{GAINS}/markets/{market}/candles",
                           params={"interval": interval, "from": start, "to": stop})
    raise HTTPException(404)


async def _websocket(source):
    spot = source == "spot"
    url = WSS + SPOT_STREAMS if spot else PRICES
    async with connect(url, proxy=None, open_timeout=8, close_timeout=2, max_queue=64) as socket:
        if not spot:
            await socket.send('{"op":"subscribe","channel":"prices"}')
        sequence = None
        while True:
            message = json.loads(await asyncio.wait_for(socket.recv(), timeout=8))
            if spot:
                if message.get("data", {}).get("e") == "serverShutdown":
                    return
                yield message
            elif message.get("op") == "ping":
                await socket.send('{"op":"pong"}')
            elif message.get("op") == "error":
                return
            elif message.get("channel") == "prices" and "data" in message:
                seq = message["seq"]
                if type(seq) is not int or (not message.get("snapshot") and
                                            (sequence is None or seq != sequence + 1)):
                    return  # reconnect with a new snapshot on a gap
                sequence = seq
                yield [row for row in message["data"] if row.get("market") in FX.values()]


async def _books():
    async def one(coin):
        try:
            snapshot = await _read("xyz", INFO, body={"type": "l2Book", "coin": coin})
            if snapshot.get("coin") == coin:
                return snapshot
        except (HTTPException, AttributeError):
            pass  # A single unavailable market must not freeze its peers.

    while not _blocked("xyz"):
        start = time.monotonic()
        rows = await asyncio.gather(*(one(coin) for coin in XYZ.values()))
        yield [row for row in rows if row]
        await asyncio.sleep(max(0, XYZ_INTERVAL - (time.monotonic() - start)))


async def _lines(source):
    try:
        async with aclosing(_books() if source == "xyz" else _websocket(source)) as rows:
            async for row in rows:
                yield json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n"
    except InvalidStatus as error:
        _pause(source, error.response)
    except (WebSocketException, OSError, TimeoutError, ValueError, KeyError, AttributeError, TypeError) as error:
        log.warning("Public %s feed interrupted (%s)", source, type(error).__name__)
    finally:
        app.state.active.discard(source)


@app.get("/live/{source}")
async def live(source: str, request: Request):
    if source not in ("spot", "fx", "xyz") or request.query_params:
        raise HTTPException(404)
    if _blocked(source) or source in app.state.active:
        raise HTTPException(503)
    app.state.active.add(source)
    return StreamingResponse(_lines(source), media_type="application/x-ndjson")
