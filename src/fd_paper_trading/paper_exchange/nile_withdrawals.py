"""Review and settle withdrawals from the isolated Nile test ledger."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Numeric, String, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, nile_funding, tron_nile

FROZEN = ("pending", "approved", "confirming", "failed", "mismatch")


class Withdrawal(ExchangeBase):
    __tablename__ = "exchange_nile_withdrawals"
    __table_args__ = (
        CheckConstraint("amount_atomic > 0", name="ck_nile_withdrawal_amount"),
        CheckConstraint("state IN ('pending','rejected','approved','confirming','failed','mismatch','paid')",
                        name="ck_nile_withdrawal_state"),
        Index("ix_nile_withdrawal_owner", "user_id", "created_at", "id"),
        Index("ix_nile_withdrawal_queue", "state", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(nile_funding.NileAddress.user_id))
    destination: Mapped[str] = mapped_column(String(34))
    amount_atomic: Mapped[Decimal] = mapped_column(Numeric(24, 0))
    state: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[int] = mapped_column(BigInteger)
    reviewer_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    reviewed_at: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str | None] = mapped_column(String(160))
    payout_address: Mapped[str | None] = mapped_column(String(34))
    tx_id: Mapped[str | None] = mapped_column(String(64))
    paid_block: Mapped[int | None] = mapped_column(BigInteger)


class PayoutProof(ExchangeBase):
    __tablename__ = "exchange_nile_payout_proofs"
    tx_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    withdrawal_id: Mapped[UUID] = mapped_column(ForeignKey(Withdrawal.id))


def view(row: Withdrawal) -> dict:
    return {"id": str(row.id), "destination": row.destination, "amount": nile_funding.amount(row.amount_atomic),
            "state": row.state, "created_at": row.created_at, "reviewed_at": row.reviewed_at,
            "reason": row.reason, "tx_id": row.tx_id, "paid_block": row.paid_block}


async def balances(db, owner: UUID) -> dict[str, int]:
    credit = (select(func.coalesce(func.sum(nile_funding.NileCredit.amount_atomic), 0))
              .where(nile_funding.NileCredit.user_id == owner).scalar_subquery())
    frozen = func.coalesce(func.sum(Withdrawal.amount_atomic).filter(Withdrawal.state.in_(FROZEN)), 0)
    paid = func.coalesce(func.sum(Withdrawal.amount_atomic).filter(Withdrawal.state == "paid"), 0)
    incoming, reserved, spent = (await db.execute(select(credit, frozen, paid)
                                                  .where(Withdrawal.user_id == owner))).one()
    return {"available": int(incoming) - int(reserved) - int(spent), "frozen": int(reserved), "paid": int(spent)}


async def overview(db, user: User, settings: tron_nile.NileSettings | None) -> dict:
    if settings is None or settings.payout_address is None:
        return {"enabled": False}
    account = await db.get(nile_funding.NileAddress, user.id)
    if account:
        nile_funding.verify_contract(settings, account)
    rows = await db.scalars(select(Withdrawal).where(Withdrawal.user_id == user.id)
                            .order_by(Withdrawal.created_at.desc(), Withdrawal.id).limit(nile_funding.PAGE_SIZE))
    return {"enabled": True, "eligible": await nile_funding.eligible(db, user),
            **{key: nile_funding.amount(value) for key, value in (await balances(db, user.id)).items()},
            "items": [view(row) for row in rows]}


async def require_external_destination(db, settings: tron_nile.NileSettings, destination: str) -> None:
    try:
        payload = tron_nile.address_hex(destination)
    except (ValueError, OverflowError):
        raise APIError("nile_invalid_destination", "Enter a valid TRON receiving address", 422) from None
    internal = await db.scalar(select(nile_funding.NileAddress.user_id).where(
        nile_funding.NileAddress.address == destination,
    ))
    if payload == "0" * 40 or internal or destination in (*settings.addresses, settings.payout_address, settings.contract):
        raise APIError("nile_invalid_destination", "Use an external Nile test wallet address", 422)


async def submit(db, user: User, settings: tron_nile.NileSettings, ident: UUID, destination: str, amount: str) -> dict:
    await nile_funding.require_eligible(db, user)
    units = int(Decimal(amount) * 1_000_000)
    if units <= 0:
        raise APIError("nile_invalid_amount", "Enter a positive test token amount", 422)
    account = await db.get(nile_funding.NileAddress, user.id)
    if account is None:
        raise APIError("nile_address_required", "Create a test receiving address first", 409)
    nile_funding.verify_contract(settings, account)
    existing = await db.get(Withdrawal, ident)
    if existing is not None:
        if (existing.user_id, existing.destination, existing.amount_atomic) != (user.id, destination, units):
            raise APIError("nile_withdrawal_conflict", "This request ID is already in use", 409)
        return view(existing)
    await require_external_destination(db, settings, destination)
    # Owner auth holds this user's row lock. Concurrent submissions and deposit credits serialize.
    if (await balances(db, user.id))["available"] < units:
        raise APIError("nile_insufficient", "Insufficient available test balance", 409)
    row = Withdrawal(id=ident, user_id=user.id, destination=destination, amount_atomic=units,
                     state="pending", created_at=access.now())
    statement = insert(Withdrawal).values(
        id=row.id, user_id=row.user_id, destination=row.destination,
        amount_atomic=row.amount_atomic, state=row.state, created_at=row.created_at,
    ).on_conflict_do_nothing().returning(Withdrawal.id)
    inserted = await db.scalar(statement)
    if inserted is None:
        raise APIError("nile_withdrawal_conflict", "This request ID is already in use", 409)
    await db.commit()
    return view(row)


async def queue(db, admin: User, settings: tron_nile.NileSettings | None, state: str | None, offset: int) -> dict:
    if settings is None or settings.payout_address is None:
        return {"enabled": False}
    query = (select(Withdrawal, User.email).join(User, User.id == Withdrawal.user_id)
             .order_by(Withdrawal.created_at.desc(), Withdrawal.id).offset(offset).limit(nile_funding.PAGE_SIZE + 1))
    if state is not None:
        query = query.where(Withdrawal.state == state)
    rows = (await db.execute(query)).all()
    return {"enabled": True, "contract": settings.contract,
            "items": [{**view(row), "email": email, "payout_address": row.payout_address,
                       "operator": row.reviewer_id == admin.id} for row, email in rows[:nile_funding.PAGE_SIZE]],
            "next": offset + nile_funding.PAGE_SIZE if len(rows) > nile_funding.PAGE_SIZE else None}


async def locked(db, ident: UUID) -> Withdrawal:
    row = await db.get(Withdrawal, ident, with_for_update=True)
    if row is None:
        raise APIError("not_found", "Unknown test withdrawal", 404)
    return row


async def review(db, admin: User, settings: tron_nile.NileSettings, ident: UUID, decision: str, reason: str | None) -> dict:
    row = await locked(db, ident)
    if row.state != "pending":
        if row.state == decision and row.reviewer_id == admin.id and row.reason == reason:
            return view(row)
        raise APIError("nile_withdrawal_conflict", "This test withdrawal has already been reviewed", 409)
    if decision == "approved":
        owner = await access.locked_user(db, row.user_id)
        if owner is None or not owner.is_active:
            raise APIError("nile_identity_required", "An active, approved customer is required", 403)
        await nile_funding.require_eligible(db, owner)
        nile_funding.verify_contract(settings, await db.get(nile_funding.NileAddress, row.user_id))
        await require_external_destination(db, settings, row.destination)
        row.payout_address = settings.payout_address
    row.state, row.reason, row.reviewer_id, row.reviewed_at = decision, reason, admin.id, access.now()
    result = view(row)
    await db.commit()
    return result


async def settle(db, admin: User, settings: tron_nile.NileSettings, ident: UUID, tx_id: str) -> dict:
    row = await locked(db, ident)
    if row.reviewer_id != admin.id or row.state not in ("approved", "confirming", "paid", "failed", "mismatch"):
        raise APIError("nile_withdrawal_conflict", "Only the approving admin can reconcile an approved test withdrawal", 409)
    if row.state in ("paid", "failed", "mismatch") and row.tx_id == tx_id:
        return view(row)
    if row.state in ("paid", "confirming") and row.tx_id != tx_id:
        raise APIError("nile_withdrawal_conflict", "Recheck the registered payout transaction", 409)
    nile_funding.verify_contract(settings, await db.get(nile_funding.NileAddress, row.user_id))
    result = await tron_nile.verify(settings, tx_id, row.destination, source=row.payout_address)
    if result.state == "pending":
        state = "confirming"
    elif result.timestamp_ms is None or row.reviewed_at is None or result.timestamp_ms < row.reviewed_at * 1000:
        state = "mismatch"
    elif result.state == "failed":
        state = "failed"
    elif sum(item.amount_atomic for item in result.transfers) == row.amount_atomic:
        state = "paid"
    else:
        state = "mismatch"
    if row.tx_id != tx_id and (state == "mismatch" or (row.state == "mismatch" and state != "paid")):
        raise APIError("nile_payout_mismatch", "Nile proof does not match the approved withdrawal", 409)
    await db.execute(insert(PayoutProof).values(tx_id=tx_id, withdrawal_id=row.id).on_conflict_do_nothing())
    if await db.scalar(select(PayoutProof.withdrawal_id).where(PayoutProof.tx_id == tx_id)) != row.id:
        raise APIError("nile_withdrawal_conflict", "This payout transaction belongs to another test withdrawal", 409)
    row.tx_id, row.state = tx_id, state
    row.paid_block = result.block if state == "paid" else None
    response = view(row)
    await db.commit()
    return response
