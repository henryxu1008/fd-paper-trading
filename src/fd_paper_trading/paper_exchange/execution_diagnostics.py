"""Project an execution path from existing, owner-scoped receipts. Never contact an adapter."""
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, select

from .matching import COPY_FILLS, FILLS
from .models import Entry
from .venue_control import Plan, VenueAudit, VenueOrder


def _step(stage, state, at=None, reference=None):
    return dict(stage=stage, state=state, at=at, reference=str(reference) if reference is not None else None)


def _source(steps, entry, automated):
    sample = entry.get("sample")
    steps.append(_step("market", "recorded" if sample is not None else "missing", sample))
    if automated:
        signal = entry.get("signal_at")
        steps.append(_step("signal", "recorded" if signal is not None else "missing", signal, entry.get("sequence")))


def paper(order, local):
    steps = []
    entries = local["entries"]
    first, last = entries[0], entries[-1]
    fills = [e for e in entries if e["kind"] in FILLS]
    _source(steps, fills[0] if fills else first, first["kind"] in COPY_FILLS)
    hold = next((e for e in entries if e["kind"] == "HOLD" or Decimal(e.get("reserved") or 0) > 0), None)
    if hold:
        steps.append(_step("reservation", "recorded", hold["time"], hold["sequence"]))
    steps.append(_step("submission", "recorded", first["time"], first.get("request_id")))
    if fills:
        steps.append(_step("fills", "recorded", fills[-1]["time"], fills[-1]["sequence"]))
    elif order["active"]:
        steps.append(_step("fills", "waiting"))
    steps.append(_step("ledger", "recorded", last["time"], last["sequence"]))
    reason = order["attention"]
    next_action = "review_liquidation" if reason == "liquidated" else "monitor" if order["active"] else "none"
    return dict(steps=steps, reason=reason, next=next_action, source_order=None,
                plan_id=first.get("copy_id"), risks=[])


async def _signal(db, order):
    """A grant may have been replaced. Follow the immutable reservation, never today's cursor."""
    sequence = (order.routing or {}).get("signal_sequence")
    if type(sequence) is not int:
        return {}
    row = (await db.execute(select(Entry.detail, Entry.kind, Plan.source_id).join(Plan, and_(
        Plan.id == order.plan_id, Plan.owner == Entry.user_id, Plan.binding == order.binding,
    )).where(Entry.user_id == order.owner, Entry.sequence == sequence))).one_or_none()
    if (not row or row.kind not in COPY_FILLS or row.detail.get("copy_id") != str(row.source_id)
            or row.detail.get("symbol") != order.fields["symbol"]
            or row.kind != "COPY_" + order.fields["side"]
            or row.detail.get("strategy_release") != order.routing.get("source_release")):
        return {}
    return dict(sequence=sequence, sample=row.detail.get("sample"), signal_at=row.detail.get("signal_at"))


async def _intent(db, uid, row, steps, refused):
    order = await db.get(VenueOrder, (uid, UUID(row.reference)))
    diagnosis, source, plan_id = {}, None, None
    if order and order.binding == row.binding:
        plan_id = order.plan_id
        if plan_id:
            entry = await _signal(db, order)
            _source(steps, entry, True)
            if entry:
                source = f"copy-{entry['sequence']}"
        if row.status == "rejected":
            log = await db.scalar(select(VenueAudit).where(
                VenueAudit.owner == uid, VenueAudit.binding == row.binding,
                VenueAudit.request_id == order.request_id, VenueAudit.action == "rejected",
            ).order_by(VenueAudit.id.desc()).limit(1))
            diagnosis = (log.diagnosis if log else None) or {}
        # Reservation proves initial admission, not transmission or a later risk check.
        if not order.fields.get("reduce_only"):
            steps.append(_step("risk", "blocked" if refused else "recorded",
                               refused["at"] if refused else order.created_at))
        steps.append(_step("reservation", "recorded", order.created_at, order.request_id))
    return plan_id, source, diagnosis


def _accounting(steps, postings):
    """Every linked fill needs a posting and a corresponding balanced statement day."""
    if any(not p or p.data.get("incomplete") for p, _ in postings):
        steps.extend((_step("ledger", "missing"), _step("reconciliation", "missing")))
        return "no_evidence"
    steps.append(_step("ledger", "recorded", max(p.at for p, _ in postings)))
    blocked = next((d for _, d in postings if d and d.blocked), None)
    if blocked:
        steps.append(_step("reconciliation", "conflict", blocked.through, blocked.reference))
        return "statement_mismatch"
    if any(not d for _, d in postings):
        # A fill can predate the opening or still await assignment to a statement.
        steps.append(_step("reconciliation", "waiting"))
        return "no_evidence"
    latest = max((d for _, d in postings), key=lambda day: day.through)
    steps.append(_step("reconciliation", "recorded", latest.through, latest.reference))
    return None


async def remote(db, uid, row, events, postings, attributed, pending):
    steps, risks = [], []
    reason, source, plan_id = row.attention, None, None
    intent = next((e for e in events if e["operation"] == "place_intent"), None)
    # A failed cancel/amend must never be mistaken for an unsent placement.
    refused = next((e for e in events if e["operation"] == "not_sent"
                    and e["status"] == "rejected" and not e["venue_order_id"]), None)
    if row.origin == "live":
        plan_id, source, diagnosis = await _intent(db, uid, row, steps, refused)
        if refused:
            reason, risks = diagnosis.get("reason", "not_sent"), diagnosis.get("risks", [])
        elif diagnosis:
            reason, risks = diagnosis["reason"], diagnosis["risks"]
    if row.origin != "imported":
        if refused:
            steps.append(_step("submission", "blocked", refused["at"], row.reference))
        elif intent:
            steps.append(_step("submission", "recorded", intent["at"], row.reference))
        else:
            steps.append(_step("submission", "missing"))
    if refused:
        return dict(steps=steps, reason=reason, risks=risks, next="review_risk",
                    source_order=source, plan_id=plan_id)

    uncertain = reason in ("unknown", "submitting", "cancel_pending", "unverified")
    observations = [e for e in events if not e.get("fill")]
    receipts = [e for e in observations if not e["operation"].endswith("_intent")
                and e["operation"] not in ("unverified", "not_sent", "gap")]
    receipt = receipts[-1] if receipts else None
    if pending:
        reason = reason or "pending_amend"
    state = ("conflict" if row.ambiguous or reason == "order_mismatch" else "waiting" if uncertain or pending
             else "missing" if not receipt else "blocked" if row.status == "rejected" else "recorded")
    if state == "waiting" and observations:
        receipt = observations[-1]
    steps.append(_step("receipt", state, receipt["at"] if receipt else None, row.venue_order_id))
    if state == "missing":
        reason = reason or "no_evidence"
    if row.environment == "live":
        fills = [e for e in events if e.get("fill")]
        if fills or row.opening_unitemized or Decimal(row.filled or 0) or row.status in ("partial", "filled"):
            gap = (row.filled is None or not fills or attributed != Decimal(row.filled)
                   or row.ambiguous or row.attention in ("order_mismatch", "fill_mismatch"))
            if gap:
                reason = reason or ("opening_unitemized" if row.opening_unitemized else "missing_fills")
            conflict = gap and fills and not row.opening_unitemized
            steps.append(_step("fills", "conflict" if conflict else "missing" if gap else "recorded",
                               fills[-1]["at"] if fills else None, fills[-1]["event_id"] if fills else None))
            if gap:
                steps.extend((_step("ledger", "missing"), _step("reconciliation", "missing")))
            else:
                accounting = _accounting(steps, postings)
                reason = reason or accounting
        elif row.active:
            steps.append(_step("fills", "waiting"))
    if reason == "unbound":
        action = "rebind"
    elif uncertain or pending:
        action = "verify_order"
    elif row.status == "rejected":
        action = "review_risk"
    elif reason:
        action = "reconcile"
    else:
        action = "monitor" if row.active else "none"
    return dict(steps=steps, reason=reason, risks=risks, next=action, source_order=source, plan_id=plan_id)
