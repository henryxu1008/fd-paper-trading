"""A restored binding stays read-only until the owner reviews orders and a later statement.

Mutations share the owner lock with sync, order receipts and interactive consent.
There are no calls to a venue in this module.
"""
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text

from . import access, venue_config, venue_snapshots
from .recovery_hold import SCOPE, binding_key
from .venue_errors import VenueError
from .venue_control import UNCERTAIN, fresh, revoke
from .venue_models import Control, VenueDay, VenueOrder, audit, scoped


async def status(db, account):
    row = (await db.execute(text(f"""
        SELECT recovery_id, started_at, cardinality(pending) AS pending, after_revision, missing_orders
        FROM exchange_work.recovery WHERE {SCOPE}
    """), binding_key(account))).mappings().one_or_none()
    if row is None:
        return None
    unresolved = scoped(VenueOrder, account).where(
        VenueOrder.status.in_(UNCERTAIN) | (VenueOrder.busy_until != 0)
        | VenueOrder.routing["pending"].astext.is_not(None)
    )
    checked = not row.pending and not await db.scalar(unresolved.limit(1))
    snapshot = await db.get(venue_snapshots.VenueSnapshot, (account.owner, account.binding), populate_existing=True)
    revision = snapshot.revision if snapshot else 0
    funds = bool(checked and revision > row.after_revision and fresh(await venue_snapshots.latest(db, account))
                 and not await db.scalar(scoped(VenueDay, account).where(VenueDay.blocked).limit(1)))
    # The original lookup list and references absent from the dump are
    # independent. A fresh balance cannot prove what happened to a missing order.
    params = dict(binding_key(account), rid=row.recovery_id, revision=revision)
    gaps = (await db.execute(text(f"""
        WITH known AS (
            SELECT request_id, coalesce(revision=:revision AND reviewed_at IS NOT NULL
                   AND evidence IS NOT NULL AND outcome IS NOT NULL, false) AS verified
            FROM exchange_work.recovery_gaps WHERE {SCOPE} AND recovery_id=:rid
        )
        SELECT count(*) AS known, count(*) FILTER (WHERE verified) AS reviewed,
               ARRAY(SELECT request_id FROM known WHERE NOT verified ORDER BY request_id LIMIT 20) AS next_ids
        FROM known
    """), params)).mappings().one()
    verified = checked and row.missing_orders == gaps.known == gaps.reviewed
    return dict(recovery_id=row.recovery_id, started_at=row.started_at, pending=row.pending,
                restored_orders_verified=checked, orders_verified=verified, funds_verified=funds,
                snapshot_revision=revision, missing_orders=row.missing_orders,
                unidentified_orders=abs(row.missing_orders - gaps.known),
                reviewed_gaps=gaps.reviewed, gap_requests=gaps.next_ids, can_confirm=verified and funds)


async def review_gap(db, account, payload):
    review = await status(db, account)
    if (not review or payload.recovery_id != review["recovery_id"]
            or payload.snapshot_revision != review["snapshot_revision"]
            or payload.request_id not in review["gap_requests"]):
        raise VenueError("conflict")
    if not payload.reviewed or not review["funds_verified"]:
        raise VenueError("unconfirmed")
    recorded = await db.scalar(text(f"""
        UPDATE exchange_work.recovery_gaps SET evidence=:reference, outcome=:outcome,
            reviewed_at=:now, revision=:revision
        WHERE {SCOPE} AND recovery_id=:rid AND request_id=:request
          AND revision IS DISTINCT FROM :revision RETURNING true
    """), dict(binding_key(account), reference=payload.evidence_ref, outcome=payload.outcome,
               now=access.now(), revision=payload.snapshot_revision, rid=payload.recovery_id,
               request=payload.request_id))
    if not recorded:
        raise VenueError("conflict")
    audit(db, account, "restore_gap", payload.request_id)
    await db.commit()


async def confirm(db, account, payload):
    review = await status(db, account)
    if not review or (payload.recovery_id, payload.snapshot_revision) != (
        review["recovery_id"], review["snapshot_revision"]
    ):
        raise VenueError("conflict")
    if not payload.reviewed or not review["can_confirm"]:
        raise VenueError("unconfirmed")
    await _release(db, account, payload.recovery_id)
    ctl = await db.get(Control, (account.owner, account.binding))
    if ctl:
        revoke(db, ctl)
    audit(db, account, "restore_review", payload.recovery_id)
    await db.commit()


async def _release(db, account, recovery_id):
    deleted = await db.scalar(text(f"""
        DELETE FROM exchange_work.recovery WHERE {SCOPE} AND recovery_id=:rid RETURNING true
    """), dict(binding_key(account), rid=recovery_id))
    if not deleted:
        raise VenueError("conflict")


@dataclass(frozen=True)
class DetachedReview:
    owner: UUID
    binding: str
    recovery_id: UUID
    public: dict  # Never send the internal binding to the account page.


async def detached_reviews(db, owner, configured):
    """Only verified read-only history can be reviewed without reattaching.

    Every hold continues to block the portfolio and the operations monitor
    until the owner explicitly completes the matching recovery review.
    """
    active = {a.binding for a in configured}
    rows = (await db.execute(text("""
        SELECT r.binding, r.recovery_id, r.started_at, cardinality(r.pending) AS pending,
               r.after_revision, r.missing_orders, s.revision, s.synced_at, s.busy_until, s.data,
               EXISTS (SELECT FROM exchange_venue_controls c WHERE c.owner=r.owner AND c.binding=r.binding)
               OR EXISTS (SELECT FROM exchange_venue_plans p WHERE p.owner=r.owner AND p.binding=r.binding)
               OR EXISTS (SELECT FROM exchange_venue_orders o WHERE o.owner=r.owner AND o.binding=r.binding)
               OR EXISTS (SELECT FROM exchange_venue_events e WHERE e.user_id=r.owner AND e.binding=r.binding)
               OR EXISTS (SELECT FROM exchange_venue_days d
                          WHERE d.owner=r.owner AND d.binding=r.binding AND d.blocked) AS exposure
        FROM exchange_work.recovery r
        LEFT JOIN exchange_venue_snapshots s ON s.user_id=r.owner AND s.binding=r.binding
        WHERE r.owner=:owner ORDER BY r.recovery_id
    """), {"owner": owner})).mappings()
    result = []
    for row in rows:
        if row.binding in active:
            continue
        data = row.data or {}
        profile = data.get("restore_profile", {})
        # A missing statement or missing provenance is not proof of a
        # read-only account. Retain the original rebind/review workflow.
        clean = bool(
            profile.get("trading") is False and data.get("restore_clean") is True
            and data.get("changes") == ["restore_required"] and data.get("ledger")
            and row.revision == row.after_revision and row.synced_at and not row.busy_until
            and data.get("positions") == [] and "balances" in data
            and not any(Decimal(b["locked"]) for b in data["balances"])
            and not (row.exposure or row.pending or row.missing_orders)
        )
        detached = dict(recovery_id=row.recovery_id, started_at=row.started_at,
                        snapshot_revision=row.revision or 0, synced_at=row.synced_at,
                        alias=profile.get("alias"), venue=profile.get("venue"), site=profile.get("site"),
                        pending=row.pending, missing_orders=row.missing_orders,
                        can_archive=clean)
        result.append(DetachedReview(owner, row.binding, row.recovery_id, detached))
    return result


async def archive(db, owner, payload):
    # The interactive owner lock also serializes configuration changes and
    # order receipts. Recompute eligibility instead of trusting the browser.
    records = await detached_reviews(db, owner, venue_config.accounts(owner))
    record = next((r for r in records if r.recovery_id == payload.recovery_id), None)
    if not record or record.public["snapshot_revision"] != payload.snapshot_revision:
        raise VenueError("conflict")
    if not payload.reviewed or not record.public["can_archive"]:
        raise VenueError("unconfirmed")
    # Release just this review. Keep the sealed snapshot untradeable until
    # a fresh sync if this identity is configured again.
    await _release(db, record, record.recovery_id)
    audit(db, record, "restore_archive", record.recovery_id)
    await db.commit()
