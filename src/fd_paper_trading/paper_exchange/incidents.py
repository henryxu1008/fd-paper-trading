"""Operator responses to live local health checks. The audit is the only state log."""
from sqlalchemy import select, text

from ..errors import APIError
from . import supervision
from .access import AdminAudit
from .health_codes import REASONS

PREFIX = "incident/"
ACTIONS = {"incident_acknowledge": "acknowledged", "incident_handle": "handled", "incident_verify": "verified"}


async def snapshot(db, state):
    """Observe the same sources for display, Prometheus export and operator checks."""
    services = await supervision.summary(db)
    platform = state.exchange_runtime.snapshot()
    platform["services"] = services
    return platform


def _observable(platform, code):
    # A missing check is never proof of recovery. A stopped, removed or still
    # warming-up task does not appear in the runtime's list of active alarms.
    if code == "feed":
        return platform["feed_observed"]
    if code.startswith("feed_"):
        counts = platform.get("feeds", {}).get(code.removeprefix("feed_"))
        return bool(platform["feed_observed"] and counts and counts["expected"])
    if code == "lease":
        return platform["active"]
    if code in REASONS:
        return code != "database"  # Only the independent observer can report database loss.
    job = platform["jobs"].get(code)
    return bool(job and job["status"] in ("ok", "error", "delayed"))


def _item(code, platform, previous):
    active = code in platform["alerts"] or code in platform["services"]["alerts"]
    observable = _observable(platform, code)
    status = ACTIONS[previous.action] if previous else "open"
    revision = previous.id if previous else 0
    if status == "verified":
        # A recurrence is a new incident. Carry only the last revision to
        # prevent a stale open form from matching this new occurrence.
        status, previous = "open", None
    if status == "open":
        if not active:
            return None
        operation = "acknowledge"
    elif status == "acknowledged":
        operation = "handle"
    else:
        operation = "verify" if observable and not active else None
    return dict(code=code, active=active, observable=observable, status=status, revision=revision,
                next=operation, updated_at=previous.time if previous else None,
                actor=previous.actor if previous else None, reason=previous.reason if previous else None)


async def board(db, platform):
    latest = await db.scalars(select(AdminAudit).where(AdminAudit.action.in_(tuple(ACTIONS)))
                              .distinct(AdminAudit.target).order_by(AdminAudit.target, AdminAudit.id.desc()))
    rows = {row.target.removeprefix(PREFIX): row for row in latest}
    codes = set(platform["alerts"]).union(platform["services"]["alerts"], rows)
    return [item for code in sorted(codes) if (item := _item(code, platform, rows.get(code)))]


async def transition(db, state, actor, command):
    """User lock deduplicates one actor. The per-check lock also covers the first action by competing admins."""
    target = PREFIX + command.code
    action = "incident_" + command.operation
    fields = {"revision": command.revision}
    prior = await db.scalar(select(AdminAudit).where(
        AdminAudit.actor == actor.email, AdminAudit.request_id == command.request_id,
    ))
    if prior:
        if (prior.target, prior.action, prior.reason, (prior.intent or {}).get("fields")) != (
            target, action, command.reason, fields,
        ):
            raise APIError("conflict", "Request already used for a different operation", 409)
        return {"id": prior.id, "replayed": True}

    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('exchange_incidents'), hashtext(:code))"),
                     {"code": command.code})
    previous = await db.scalar(select(AdminAudit).where(
        AdminAudit.target == target, AdminAudit.action.in_(tuple(ACTIONS)),
    ).order_by(AdminAudit.id.desc()).limit(1))
    item = _item(command.code, await snapshot(db, state), previous)
    if not item or item["revision"] != command.revision or item["next"] != command.operation:
        raise APIError("conflict", "Check the latest incident and service health", 409)

    # No operator input can clear a monitor. Verification requires the current
    # underlying check itself to report recovery. Never store request secrets.
    audit = AdminAudit(actor=actor.email, request_id=command.request_id, target=target,
                       action=action, reason=command.reason,
                       intent={"fields": fields, "active": item["active"], "observable": item["observable"]})
    db.add(audit)
    await db.commit()
    return {"id": audit.id, "replayed": False}
