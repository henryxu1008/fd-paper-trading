"""Local service evidence, privileged operator responses and transactional audit history."""

import asyncio
import csv
from hashlib import sha256
from io import StringIO
from uuid import UUID, uuid4

from sqlalchemy import select

from fd_paper_trading.paper_exchange import permissions, supervision
from fd_paper_trading.paper_exchange.access import AdminAudit
from fd_paper_trading.paper_exchange.telemetry import Telemetry
from test_exchange_governance import PORTAL, administrator, delegate, read, write
from test_exchange_security import PASSWORD, api_token
from test_paper_exchange import BASE, order, venue, wallet

PATH = "/admin/incidents"
OVERVIEW = "/admin/overview"
METRICS = "/admin/metrics"


async def board(v, auth):
    data = await read(v, auth, OVERVIEW)
    alarms = {*data["platform"]["alerts"], *data["platform"]["services"]["alerts"]}
    assert {i["code"] for i in data["incidents"] if i["active"]} == alarms
    return {item["code"]: item for item in data["incidents"]}


def respond(item):
    return dict(request_id=str(uuid4()), code=item["code"], operation=item["next"], revision=item["revision"])


async def test_recovery_requires_live_confirmation_and_closed_incidents_reopen_with_a_fresh_revision(venue):
    v = venue
    state = v.app.state
    admin = await administrator(v)
    assert {"incident_manage", "runtime", "metrics_export"} <= set((await read(v, admin, PORTAL))["permissions"])
    item = (await board(v, admin))["worker"]
    assert item["active"] and item["observable"] and item["status"] == "open" and item["revision"] == 0
    initial = respond(item)
    results = await asyncio.gather(*(write(v, admin, PATH, **initial) for _ in range(2)))
    assert results[0]["replayed"] != results[1]["replayed"] and results[0]["id"] == results[1]["id"]
    await write(v, admin, PATH, 409, **initial, reason="different reason")
    item = (await board(v, admin))["worker"]
    assert item["status"] == "acknowledged" and item["revision"] == results[0]["id"]
    assert item["active"] and item["next"] == "handle" and item["updated_at"] and item["actor"]
    completed = await write(v, admin, PATH, **respond(item), reason="Restarted the worker")
    item = (await board(v, admin))["worker"]
    assert item["active"] and item["next"] is None and item["reason"] == "Restarted the worker"
    assert item["status"] == "handled" and item["revision"] == completed["id"]
    worker = uuid4()
    await supervision.worker_pulse(state, worker, 1, 0, None)
    recovered = (await board(v, admin))["worker"]
    assert not recovered["active"] and recovered["next"] == "verify"
    # The heartbeat changed after review but before the operator confirmed.
    await supervision.worker_pulse(state, worker, 1, 1, None)
    await write(v, admin, PATH, 409, **respond(recovered))
    await supervision.worker_pulse(state, worker, 1, 0, None)
    verified = await write(v, admin, PATH, **respond(recovered))
    assert "worker" not in await board(v, admin)
    await supervision.worker_pulse(state, worker, 1, 1, None)
    reopened = (await board(v, admin))["worker"]
    assert reopened["status"] == "open" and reopened["revision"] == verified["id"]
    assert reopened["actor"] is reopened["reason"] is reopened["updated_at"] is None
    assert (await write(v, admin, PATH, **initial)) == {"replayed": True, "id": results[0]["id"]}
    await write(v, admin, PATH, 409, **(initial | {"request_id": str(uuid4())}))
    assert (await board(v, admin))["worker"] == reopened

    audit = (await read(v, admin, "/admin/audit?q=incident/worker"))["items"]
    assert [r["action"] for r in audit] == ["incident_verify", "incident_handle", "incident_acknowledge"]
    assert f"v{completed['id']} → v{verified['id']} · active=0 · observable=1" == audit[0]["change"]
    csv_report = await read(v, admin, "/admin/audit.csv?action=incident_handle")
    handling, = csv.DictReader(StringIO(csv_report))
    assert int(handling["id"]) == completed["id"] and handling["reason"] == "Restarted the worker"
    async with state.db.session_factory() as db:
        records = (await db.scalars(select(AdminAudit).where(AdminAudit.target == "incident/worker"))).all()
        assert len(records) == 3 and all(PASSWORD not in str(r.intent) for r in records)


async def test_two_admins_have_one_winner_per_step_and_stopping_a_job_is_not_recovery(venue, monkeypatch):
    v = venue
    first, second = await administrator(v), await administrator(v)
    runtime = v.app.state.exchange_runtime
    previous = runtime.snapshot
    status = "error"

    def snapshot():
        result = previous()
        result["jobs"]["settlement"]["status"] = status
        result["alerts"] = ["settlement"] if status == "error" else []
        return result

    monkeypatch.setattr(runtime, "snapshot", snapshot)

    async def compete(item):
        payload = respond(item) | {"password": PASSWORD, "reason": "Operator update"}
        result = await asyncio.gather(*(v.client.post(BASE + PATH, headers=auth, json=payload) for auth in (first, second)))
        assert sorted(r.status_code for r in result) == [200, 409]
        assert not next(r for r in result if r.status_code == 200).json()["replayed"]

    await compete((await board(v, first))["settlement"])
    await compete((await board(v, second))["settlement"])
    for status in ("starting", "stopped"):
        item = (await board(v, first))["settlement"]
        assert item["next"] is None and not item["active"] and not item["observable"]
        await write(v, first, PATH, 409, **(respond(item) | {"operation": "verify"}))
    status = "ok"
    await compete((await board(v, first))["settlement"])
    assert "settlement" not in await board(v, second)
    assert len((await read(v, second, "/admin/audit?q=incident/settlement"))["items"]) == 3


async def test_incident_management_requires_password_and_distinct_permission_and_metrics_download_is_audited(
    venue, monkeypatch,
):
    v = venue
    admin = await administrator(v)
    key = await api_token(v, admin)
    item = (await board(v, admin))["scheduler"]
    action = respond(item)
    await write(v, None, PATH, 401, **action)
    await write(v, v.auth, PATH, 403, **action)
    await write(v, key, PATH, 403, **action)
    await write(v, admin, PATH, 403, **action, password="wrong")
    await write(v, admin, PATH, 409, **(action | {"operation": "verify"}))
    await write(v, admin, PATH, 409, **(action | {"code": "imaginary"}))
    await write(v, admin, PATH, 422, **action, active=False)
    await write(v, admin, PATH, 422, **(action | {"revision": False}))
    assert (await board(v, admin))["scheduler"] == item
    auditor = await delegate(v, admin, "auditor")
    assert set((await read(v, auditor, PORTAL))["permissions"]) == {"runtime", "audit", "audit_export", "metrics_export"}
    await write(v, auditor, PATH, 403, **action)
    recorded = await write(v, admin, PATH, **action)
    assert (await board(v, auditor))["scheduler"]["revision"] == recorded["id"]
    uid = UUID((await wallet(v, auditor))["user"]["id"])
    with v.app.state.workspace_limits.exports.claim(uid):
        assert (await v.client.get(BASE + METRICS, headers=auditor)).status_code == 429
    assert (await v.client.get(BASE + METRICS, headers=key)).status_code == 403
    export = await v.client.get(BASE + METRICS, headers=auditor)
    assert export.status_code == 200 and "paper_alert_active" in export.text
    # Both roles have download permission today. A future read-only runtime
    # grant must not confer the ability to export or create an audit receipt.
    policy = permissions._policy()
    assert policy.remove_policy("auditor", "metrics_export")
    monkeypatch.setattr(permissions, "_policy_engine", policy)
    await read(v, auditor, OVERVIEW)
    await read(v, auditor, METRICS, 403)
    entry, = (await read(v, admin, "/admin/audit?action=metrics_export"))["items"]
    assert entry["target"] == "metrics.prom" and entry["reason"] == "Prometheus export"
    assert entry["change"] == "SHA-256 " + sha256(export.content).hexdigest()
    assert entry["actor"] == (await wallet(v, auditor))["user"]["email"]


async def test_quality_matches_trace_records_without_identifier_leaks_or_self_polling(venue):
    v = venue
    admin = await administrator(v)
    v.app.state.telemetry.recent.rows.clear()
    empty = (await read(v, admin, OVERVIEW))["quality"]
    assert empty["sampled"] == 0 and empty["oldest"] is empty["newest"] is empty["p95_ms"] is None
    raw = order()
    trade = await v.client.post(BASE + "/orders", headers=v.auth, json=raw)
    assert trade.status_code == 200
    await read(v, v.auth, "/accounting/entries/98765432", 404)
    await read(v, admin, "/admin/traces")
    quality = (await read(v, admin, OVERVIEW))["quality"]
    assert quality["sampled"] == 2 and quality["ok"] == quality["rejected"] == 1
    assert not quality["errors"] and not quality["cancelled"] and not quality["truncated"]
    assert quality["oldest"] <= quality["newest"]
    assert {s["operation"] for s in quality["items"]} == {"POST /orders", "GET /accounting/entries/{sequence}"}
    assert quality["p95_ms"] == max(s["duration_ms"] for s in quality["items"])
    assert all(x not in str(quality) for x in [raw["request_id"], trade.json()["id"], "98765432"])
    for item in quality["items"]:
        assert item["parent"] is None
        assert item in (await read(v, admin, "/admin/traces?trace_id=" + item["trace"]))["items"]
    assert (await read(v, admin, OVERVIEW))["quality"]["items"] == quality["items"]


def test_quality_uses_nearest_rank_and_marks_bounded_trace_history():
    meter = Telemetry()
    try:
        for _ in range(192):
            with meter.operation("queue.reconcile"):
                pass
        assert not meter.recent.quality()["truncated"]
        for i in range(1, 21):
            with meter.operation("GET /markets") as span:
                span.set_attribute("result", "cancelled" if i == 2 else "error" if i == 3 else "ok")
            meter.recent.rows[0]["duration_ms"] = i
        report = meter.recent.quality()
        assert report["truncated"] and report["retained"] == report["capacity"] == 192
        assert report["p95_ms"] == 19 and report["sampled"] == 20 and report["ok"] == 18
        assert report["errors"] == report["cancelled"] == 1 and len(report["items"]) == 20
    finally:
        meter.provider.shutdown()
