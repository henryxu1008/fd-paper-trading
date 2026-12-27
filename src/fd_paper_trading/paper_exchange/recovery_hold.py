"""Restored binding holds and order receipts shared by execution and review."""
from sqlalchemy import text


def binding_key(account):
    return {"owner": account.owner, "binding": account.binding}


SCOPE = "owner=:owner AND binding=:binding"


async def held(db, account):
    return await db.scalar(text(f"SELECT EXISTS (SELECT FROM exchange_work.recovery WHERE {SCOPE})"),
                           binding_key(account))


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
        WHERE {SCOPE} AND (:changed OR (:confirmed AND CAST(:rid AS uuid)=ANY(pending)))
    """), dict(binding_key(account), rid=order.request_id, confirmed=confirmed, changed=changed))
