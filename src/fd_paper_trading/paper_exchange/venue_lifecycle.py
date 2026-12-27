"""Stage and settle live order attempts. The caller owns the transaction and all network I/O."""
from dataclasses import dataclass
from decimal import Decimal

from . import access, order_history, recovery_hold, venue_amendment, venue_linked
from .order_receipts import TERMINAL, merge_receipt
from .venue_errors import DENIED, VenueError, require
from .venue_models import VenueOrder, audit
from .venue_snapshots import invalidate_fill


@dataclass(frozen=True, slots=True)
class Attempt:
    """Fence a worker independently from the version the user reviewed."""
    order: VenueOrder
    initial: str
    revision: int
    before: tuple[str, Decimal | None, str | None]


def stage(db, a, operation, rows) -> tuple[Attempt, ...]:
    attempts = []
    for row in rows:
        initial = row.status
        row.busy_until = access.now() + 45
        reviewed = row.terms_version
        row.revision = (row.revision or 0) + 1
        row.review_revision = reviewed if operation == "fetch" and reviewed else row.revision
        audit(db, a, operation, row.request_id)
        if operation != "fetch" and row.status not in TERMINAL:
            if operation == "cancel":
                row.status = "cancel_pending"
            elif operation == "amend":
                row.status = "unknown"
            order_history.record(db, row, a.adapter, operation + "_intent", a.id)
        attempts.append(Attempt(row, initial, row.revision, order_history.state_of(row)))
    return tuple(attempts)


async def settle(db, a, operation, attempts, *, reply, error, sent) -> VenueError | None:
    """Fence both OCO legs before applying a reply or resolving a proven local refusal."""
    rows = tuple(attempt.order for attempt in attempts)
    order = rows[0]
    for attempt in attempts:
        await db.refresh(attempt.order, with_for_update=True)
        require(attempt.order.revision == attempt.revision, "conflict")
    for row in rows:
        row.busy_until = 0
    if error and not sent and operation in ("amend", "cancel"):
        if operation == "amend":
            await venue_amendment.not_sent(db, order)
        for attempt in attempts:
            attempt.order.status = attempt.initial
    if reply:
        try:
            if venue_amendment.pending(order):
                if operation == "cancel":
                    # A cancellation can race an amendment. Acknowledge the
                    # request but read back the final size before settlement.
                    require(reply.venue_order_id == order.venue_order_id, "unconfirmed")
                else:
                    await venue_amendment.settle(db, order, reply)
            elif "native" in order.fields:
                venue_linked.merge(rows, reply)
            else:
                merge_receipt(order, reply, order.fields["quantity"])
        except (VenueError, ArithmeticError, ValueError):
            error = VenueError("unconfirmed")
    elif not error:
        error = VenueError("unconfirmed")
    for row in rows:
        if row.status in TERMINAL:
            continue
        if error and operation == "place":
            definite = not sent or error.code in (*DENIED, "rejected")
            row.status = "rejected" if definite else "unknown"
        elif error and operation == "fetch" and row.status != "cancel_pending":
            # A failed lookup must not leave a stale open order eligible for new risk.
            row.status = "unknown"
    if any(row.status in ("submitting", "unknown") for row in rows):
        error = VenueError("unconfirmed")
    for attempt in attempts:
        row, previous = attempt.order, attempt.before
        changed = previous != order_history.state_of(row)
        if changed:
            row.review_revision = row.revision
        refused = error and not sent and operation != "fetch"
        await order_history.reconcile(
            db, row, a.adapter, "not_sent" if refused else operation, previous, account=a.id,
            failed=bool(error and not refused and row.status not in TERMINAL),
        )
        if Decimal(row.filled or "0") > (previous[1] or 0):
            await invalidate_fill(db, a)
        audit(db, a, row.status, row.request_id,
              refusal=error if operation == "place" and row.status == "rejected" else None)
        if operation in ("fetch", "cancel"):
            confirmed = (not error and not venue_amendment.pending(row)
                         and (row.status in TERMINAL or operation == "fetch" and row.status in ("open", "partial")))
            await recovery_hold.receipt(db, a, row, confirmed=confirmed, changed=changed)
    return error
