"""Synthetic account, order and ledger workload for the local capacity drill."""
import asyncio
import secrets
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from math import ceil
from time import perf_counter
from uuid import UUID, uuid4

import aiohttp
from sqlalchemy import insert, select

from fd_paper_trading.auth.security import hash_exchange_password
from fd_paper_trading.paper_exchange.accounting import inspect_wallet
from fd_paper_trading.paper_exchange.catalogue import GRANT
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from fd_paper_trading.persistence.models import User

API = "/api/v1/exchange"


def http_pool(server_idle_seconds):
    # Release idle sockets before Uvicorn does. Two stale sockets can
    # exhaust even aiohttp's built-in reconnect for an idempotent GET.
    return aiohttp.TCPConnector(limit=0, keepalive_timeout=server_idle_seconds - 2)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def distribution(samples):
    ordered = sorted(samples)
    return {"count": len(samples), **{
        f"p{p}_ms": round(ordered[ceil(len(ordered) * p / 100) - 1], 2) for p in (50, 95, 99)
    }}


@dataclass
class Participant:
    uid: UUID
    headers: dict = field(default_factory=dict, repr=False)
    effects: dict = field(default_factory=dict)

    def record(self, command, receipt, kind):
        require(receipt["event"] == kind and receipt["replayed"] is False, "wrong command effect")
        require(receipt["sequence"] == len(self.effects) + 2, "unexpected journal sequence")
        self.effects[UUID(command["request_id"])] = (kind, UUID(receipt["id"]), receipt["sequence"])


async def seed(state, client, count, active):
    # Fixture creation is outside the measurement. Login and subsequent requests
    # use the normal session, permission and rate checks.
    password = secrets.token_hex(20)
    hashed = hash_exchange_password(password)
    people = [Participant(uuid4()) for _ in range(count)]
    users = [dict(id=p.uid, email=f"capacity-{p.uid.hex}@example.invalid", password_hash=hashed)
             for p in people]
    now = state.exchange_clock()
    async with state.db.session_factory.begin() as db:
        await db.execute(insert(User), users)
        await db.execute(insert(Wallet), [
            dict(user_id=p.uid, available=GRANT, sequence=1) for p in people
        ])
        await db.execute(insert(Entry), [
            dict(user_id=p.uid, sequence=1, amount=GRANT, balance=GRANT, occurred_at=now,
                 kind="GRANT", detail={"booked_at": now}) for p in people
        ])

    async def login(p, user):
        async with client.post("/api/v1/auth/login", json=dict(email=user["email"], password=password)) as r:
            r.raise_for_status()
            data = await r.json()
            require(UUID(data["user_id"]) == p.uid, "login mismatch")
            p.headers = {"Authorization": "Bearer " + data["access_token"]}

    for first in range(0, active, 4):
        await asyncio.gather(*(login(people[i], users[i]) for i in range(first, min(first + 4, active))))

    return people


async def warmup(client, people):
    async def warm(p):
        async with client.get(API + "/portfolio", headers=p.headers) as r:
            r.raise_for_status()
            require((await r.json())["user"]["id"] == str(p.uid), "warmup mismatch")

    # Keep one connection per active client open through the paced bursts.
    # TCP handshake scheduling on loopback can otherwise serialize arrivals.
    await asyncio.gather(*(warm(p) for p in people))


class Rejected(RuntimeError):
    """A non-success HTTP response, distinct from timeouts and invalid receipts."""


class Workload:
    def __init__(self, client, state, readers=()):
        self.readers = readers
        self.receipt_reads = 0
        self.client = client
        self.state = state
        self.samples = defaultdict(list)
        self.flows = defaultdict(list)
        self.peak = self.in_flight = 0

    async def request(self, name, person, path, body=None):
        start = perf_counter()
        self.in_flight += name == "place"
        self.peak = max(self.peak, self.in_flight)
        try:
            headers = {**person.headers, "X-Probe-Operation": name}
            client = self.client
            if name == "lookup" and self.readers:
                client = self.readers[person.uid.int % len(self.readers)]
            async with client.request("GET" if body is None else "POST", API + path,
                                           headers=headers, json=body, allow_redirects=False) as response:
                data = await response.json()
                if response.status != 200:
                    code = data.get("error", {}).get("code", "unknown")
                    elapsed = (perf_counter() - start) * 1000
                    raise Rejected(f"{name} HTTP {response.status} ({code}) after {elapsed:.0f} ms")
                self.samples[name].append((perf_counter() - start) * 1000)
                return data
        finally:
            self.in_flight -= name == "place"

    async def trade(self, person, rest):
        now = self.state.exchange_clock()
        intent = dict(request_id=str(uuid4()), symbol="BTCUSDT", product="spot", side="BUY",
                      quoted_at=now - now % self.state.exchange_tape.tick, quantity="0.001")
        if rest:
            intent.update(limit_price="100", post_only=True, quantity="0.02")
        started = perf_counter()
        receipt = await self.request("place", person, "/orders", intent)
        person.record(intent, receipt, "HOLD" if rest else "BUY")
        replay = await self.request("replay", person, "/orders", intent)
        require(replay == dict(receipt, replayed=True), "idempotent receipt changed")
        lookup = await self.request("lookup", person, "/commands/" + intent["request_id"])
        require(lookup["owner_id"] == str(person.uid) and lookup["result"] == replay, "receipt mismatch")
        self.receipt_reads += bool(self.readers)
        if rest:
            cancel = dict(request_id=str(uuid4()))
            result = await self.request("cancel", person, f"/orders/{receipt['id']}/cancel", cancel)
            require(result["id"] == receipt["id"], "wrong cancellation")
            person.record(cancel, result, "CANCEL")
        account = await self.request("portfolio", person, "/portfolio")
        require(account["user"]["id"] == str(person.uid)
                and account["sequence"] == len(person.effects) + 1, "wrong account projection")

        # Faster lookups can move cancellations and reads into the placement
        # queue sooner. Measure the complete path, never add percentiles.
        self.flows["rest_cancel" if rest else "immediate"].append((perf_counter() - started) * 1000)

    def stats(self, seconds):
        count = sum(map(len, self.samples.values()))
        return dict(requests=count, requests_per_second=round(count / seconds, 2),
                    peak_clients=self.peak, errors=0,
                    flows={k: distribution(v) for k, v in self.flows.items()},
                    latency={k: distribution(v) for k, v in sorted(self.samples.items())})


def verify_entries(people, entries):
    expected = {(p.uid, key): value for p in people for key, value in p.effects.items()}
    seen = Counter()
    for owner, key, kind, trade, sequence in entries:
        require(expected.get((owner, key)) == (kind, trade, sequence), "unexpected command effect")
        seen[owner, key] += 1
    require(seen.keys() == expected.keys(), "missing command effect")
    duplicates = sum(n - 1 for n in seen.values())
    require(not duplicates, "duplicate command effects")
    return dict(command_effects=len(seen), duplicates=duplicates)


async def audit(state, people):
    # No clients or workers are running during the full read-only inspection.
    async with state.db.session_factory() as db:
        rows = await db.execute(select(Entry.user_id, Entry.request_id, Entry.kind, Entry.trade_id, Entry.sequence)
                                .where(Entry.request_id.is_not(None)))
        result = verify_entries(people, rows)
        require(set(await db.scalars(select(Wallet.user_id))) == {p.uid for p in people}, "wallet set mismatch")

    async def inspect(person):
        async with state.db.session_factory() as db:
            wallet = await db.get(Wallet, person.uid)
            require(wallet.sequence == 1 + len(person.effects), "extra journal entries")
            return (await inspect_wallet(db, wallet))["ok"] is True

    differences = 0
    for first in range(0, len(people), 10):
        ok = await asyncio.gather(*(inspect(p) for p in people[first:first + 10]))
        differences += ok.count(False)
    require(not differences, "accounting differences")
    return dict(result, wallets=len(people), differences=differences)
