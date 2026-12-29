"""An independent, read-only watchdog. No dependency on API sessions, HTTP or exchange clients."""
import asyncio
import json
import time

from prometheus_client import CollectorRegistry, Gauge, start_http_server
from sqlalchemy import text

from .health_codes import REASONS
from .ops_identity import read_venue
from .supervision import summary


class ServiceMetrics:
    def __init__(self, registry):
        self.alert = Gauge("paper_service_alert", "Current service alarm", ("reason",), registry=registry)
        self.depth = Gauge("paper_queued_checks", "Outstanding wallet checks", registry=registry)
        self.due = Gauge("paper_checks_due", "Wallets currently due", registry=registry)
        self.unqueued = Gauge("paper_checks_unqueued", "Due wallets without a queued check", registry=registry)
        self.overdue = Gauge("paper_overdue_seconds", "Longest wait since a wallet became due", registry=registry)
        self.age = Gauge("paper_oldest_check_seconds", "Oldest outstanding check", registry=registry)
        self.seen = Gauge("paper_service_poll_seconds", "Last service check (Unix time)", registry=registry)
        self.success = Gauge("paper_service_read_seconds", "Last successful database read (Unix time)", registry=registry)
        self.workers = Gauge("paper_active_workers", "Live reconciliation processes", registry=registry)
        self.unverified = Gauge("paper_unverified_workers", "Unverified live reconciliation processes", registry=registry)
        self.jobs = Gauge("paper_checks", "Cumulative check attempts", ("outcome",), registry=registry)
        self.beat = Gauge("paper_heartbeat_age_seconds", "Seconds since last heartbeat", ("role",), registry=registry)

    def record(self, view):
        for code in REASONS:
            self.alert.labels(code).set(int(code in view["alerts"]))
        self.depth.set(view.get("depth", float("nan")))
        self.age.set(view.get("oldest", float("nan")))
        for field in ("due", "unqueued", "overdue"):
            getattr(self, field).set(view.get(field, float("nan")))
        self.seen.set(time.time())
        if "database" not in view["alerts"]:
            self.success.set(time.time())
        self.workers.set(view.get("workers", float("nan")))
        self.unverified.set(view.get("unverified_workers", float("nan")))
        self.jobs.labels("processed").set(view.get("processed", float("nan")))
        self.jobs.labels("failed").set(view.get("failed", float("nan")))
        for role in ("api", "worker"):
            delay = view.get(role + "_age")
            self.beat.labels(role).set(float("nan") if delay is None else delay)


async def poll(database, source, *, include_leader=False):
    try:
        async with asyncio.timeout(4), database.session_factory.begin() as db:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            workspace = await read_venue(db, source, legacy=True)
            view = await summary(db, include_leader=include_leader)
            if include_leader:
                view["workspace_id"] = str(workspace) if workspace else None
            return view
    except Exception:
        return {"alerts": ["database"]}


async def watch(database, source, *, once=False, port=None):
    registry = CollectorRegistry()
    metrics = ServiceMetrics(registry)
    server = None
    previous = None
    try:
        while True:
            view = await poll(database, source, include_leader=True)
            metrics.record(view)
            # Labeled gauges are created by record(). The first scrape must
            # include them, including when the first poll reports a DB error.
            if port and server is None:
                server, _ = start_http_server(port, addr="127.0.0.1", registry=registry)
            reasons = [key for key in REASONS if key in view["alerts"]]
            if reasons != previous or once:
                cleared = sorted(set(previous or []) - set(reasons))
                print(json.dumps(dict(at=int(time.time()), alerts=reasons, cleared=cleared)), flush=True)
                previous = reasons
            if once:
                return 2 if reasons else 0
            await asyncio.sleep(5)
    finally:
        if server:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
