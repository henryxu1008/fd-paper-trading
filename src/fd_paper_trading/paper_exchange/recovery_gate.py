"""A restored binding stays read-only until the owner reviews orders and a later statement.

Mutations share the owner lock with sync, order receipts and interactive consent.
There are no calls to a venue in this module.
"""
from sqlalchemy import text

from . import venue_accounts
from .venue_client import VenueError


def _key(account):
    return {"owner": account.owner, "binding": account.binding}


_WHERE = "owner=:owner AND binding=:binding"


async def held(db, account):
    return await db.scalar(text(f"SELECT EXISTS (SELECT FROM exchange_work.recovery WHERE {_WHERE})"),
                           _key(account))


async def receipt(db, account, order, *, confirmed, changed):
    """Consume a pending lookup only with an authoritative receipt.

    A state change (including a cancel) invalidates any earlier or in-flight
    statement. An unchanged repeat poll must not invalidate a later sync.
    """
    await db.execute(text(f"""
        UPDATE exchange_work.recovery
        SET pending=CASE WHEN :confirmed THEN array_remove(pending, CAST(:rid AS uuid)) ELSE pending END,
            after_revision=greatest(after_revision, coalesce((
                SELECT revision FROM exchange_venue_snapshots WHERE user_id=:owner AND binding=:binding
            ), 0))
        WHERE {_WHERE} AND (:changed OR (:confirmed AND CAST(:rid AS uuid)=ANY(pending)))
    """), dict(_key(account), rid=order.request_id, confirmed=confirmed, changed=changed))


async def status(db, account):
    from .venue_control import UNCERTAIN, VenueOrder, fresh, scoped
    from .venue_statement import VenueDay

    row = (await db.execute(text(f"""
        SELECT recovery_id, started_at, cardinality(pending) AS pending, after_revision, missing_orders
        FROM exchange_work.recovery WHERE {_WHERE}
    """), _key(account))).mappings().one_or_none()
    if row is None:
        return None
    unresolved = scoped(VenueOrder, account).where(
        VenueOrder.status.in_(UNCERTAIN) | (VenueOrder.busy_until != 0)
        | VenueOrder.routing["pending"].astext.is_not(None)
    )
    checked = not row.pending and not await db.scalar(unresolved.limit(1))
    snapshot = await db.get(venue_accounts.VenueSnapshot, (account.owner, account.binding), populate_existing=True)
    revision = snapshot.revision if snapshot else 0
    funds = bool(checked and revision > row.after_revision and fresh(await venue_accounts.latest(db, account))
                 and not await db.scalar(scoped(VenueDay, account).where(VenueDay.blocked).limit(1)))
    return dict(recovery_id=row.recovery_id, started_at=row.started_at, pending=row.pending,
                orders_verified=checked, funds_verified=funds, snapshot_revision=revision,
                missing_orders=row.missing_orders,
                can_confirm=checked and funds)


async def confirm(db, account, payload):
    from .venue_control import Control, audit, revoke

    review = await status(db, account)
    if not review or (payload.recovery_id, payload.snapshot_revision) != (
        review["recovery_id"], review["snapshot_revision"]
    ):
        raise VenueError("conflict")
    if not payload.reviewed or not review["can_confirm"]:
        raise VenueError("unconfirmed")
    deleted = await db.scalar(text(f"""
        DELETE FROM exchange_work.recovery WHERE {_WHERE} AND recovery_id=:rid RETURNING true
    """), dict(_key(account), rid=payload.recovery_id))
    if not deleted:
        raise VenueError("conflict")
    ctl = await db.get(Control, (account.owner, account.binding))
    if ctl:
        revoke(db, ctl)
    audit(db, account, "restore_review", payload.recovery_id)
    await db.commit()
