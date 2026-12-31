"""Real USDT bookkeeping, independent of the simulated and Nile ledgers."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Numeric, String, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, tron_nile
from .identity_review import IdentityReview

NETWORK = "tron-mainnet"
CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
ATOMIC = 1_000_000
MAX_ATOMIC = 10**24 - 1
TX_PATTERN = r"^[0-9a-f]{64}$"
AMOUNT_PATTERN = r"^(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,6})?$"


@dataclass(frozen=True)
class Transfer:
    network: str
    contract: str
    tx_id: str
    log_index: int
    destination: str
    amount_atomic: int


class Custody(Protocol):
    """Implemented only by a separately reviewed mainnet custody integration."""

    name: str
    network: str
    contract: str

    async def deposit_address(self, request_id: UUID) -> str:
        """Allocate one distinct address idempotently for this application."""
        ...

    async def confirmed_deposit(self, tx_id: str, log_index: int) -> Transfer | None:
        """Return a successful, sufficiently confirmed transfer, or None."""
        ...

    async def confirmed_payout(self, request_id: UUID, tx_id: str, log_index: int) -> Transfer | None:
        """Confirm a successful custody payout bound to this exact withdrawal ID."""
        ...

    async def allowed_destination(self, destination: str) -> bool:
        """Check the destination against custody controls and address restrictions."""
        ...


def configured(adapter: Custody | None) -> bool:
    return bool(adapter and adapter.name and len(adapter.name) <= 64
                and adapter.network == NETWORK and adapter.contract == CONTRACT)


class Account(ExchangeBase):
    __tablename__ = "exchange_real_usdt_accounts"
    __table_args__ = (CheckConstraint("available >= 0 AND held >= 0", name="ck_real_usdt_balance"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    available: Mapped[Decimal] = mapped_column(Numeric(24, 0))
    held: Mapped[Decimal] = mapped_column(Numeric(24, 0))


class Request(ExchangeBase):
    __tablename__ = "exchange_real_usdt_requests"
    __table_args__ = (
        CheckConstraint("amount_atomic > 0", name="ck_real_usdt_amount"),
        CheckConstraint(
            "(kind='deposit' AND state IN ('pending','credited') AND "
            "ticket_id IS NOT NULL AND ticket_id > 0 AND deposit_address IS NOT NULL AND destination IS NULL) OR "
            "(kind='withdrawal' AND state IN ('pending','approved','rejected','paid') AND "
            "ticket_id IS NULL AND deposit_address IS NULL AND destination IS NOT NULL) OR "
            "(kind='order' AND state IN ('reserved','released','spent') AND "
            "ticket_id IS NULL AND deposit_address IS NULL AND destination IS NULL)",
            name="ck_real_usdt_request",
        ),
        Index("ix_real_usdt_owner", "user_id", "created_at", "id"),
        Index("ix_real_usdt_queue", "kind", "state", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(Account.user_id))
    kind: Mapped[str] = mapped_column(String(12))
    state: Mapped[str] = mapped_column(String(12))
    amount_atomic: Mapped[Decimal] = mapped_column(Numeric(24, 0))
    provider: Mapped[str] = mapped_column(String(64))
    ticket_id: Mapped[int | None] = mapped_column(Integer)
    deposit_address: Mapped[str | None] = mapped_column(String(34), unique=True)
    destination: Mapped[str | None] = mapped_column(String(34))
    created_at: Mapped[int] = mapped_column(BigInteger)
    reviewed_at: Mapped[int | None] = mapped_column(BigInteger)
    reviewer_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    reason: Mapped[str | None] = mapped_column(String(160))


class Proof(ExchangeBase):
    __tablename__ = "exchange_real_usdt_proofs"
    __table_args__ = (CheckConstraint("log_index >= 0", name="ck_real_usdt_log"),)

    tx_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    log_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(ForeignKey(Request.id), unique=True)


class Entry(ExchangeBase):
    __tablename__ = "exchange_real_usdt_entries"

    request_id: Mapped[UUID] = mapped_column(ForeignKey(Request.id), primary_key=True)
    event: Mapped[str] = mapped_column(String(12), primary_key=True)
    available_delta: Mapped[Decimal] = mapped_column(Numeric(24, 0))
    held_delta: Mapped[Decimal] = mapped_column(Numeric(24, 0))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    created_at: Mapped[int] = mapped_column(BigInteger)


def amount_atomic(value: str) -> int:
    if not re.fullmatch(AMOUNT_PATTERN, value):
        raise APIError("invalid_amount", "Enter a USDT amount with up to six decimals", 422)
    result = int(Decimal(value) * ATOMIC)
    if not 0 < result <= MAX_ATOMIC:
        raise APIError("invalid_amount", "Enter a positive USDT amount", 422)
    return result


def amount(value) -> str:
    units, fraction = divmod(int(value), ATOMIC)
    return f"{units}.{fraction:06d}"


def valid_address(value: str) -> bool:
    try:
        return tron_nile.address_hex(value) != "0" * 40
    except (ValueError, OverflowError):
        return False


def view(row: Request) -> dict:
    return {"id": row.id, "kind": row.kind, "state": row.state, "amount": amount(row.amount_atomic),
            "address": row.deposit_address, "destination": row.destination, "ticket": row.ticket_id,
            "reason": row.reason, "created_at": row.created_at}


async def require_identity(db, user) -> None:
    approved = await db.scalar(select(IdentityReview.status).where(IdentityReview.user_id == user.id))
    if user.is_admin or not user.is_active or approved != "approved":
        raise APIError("real_identity_required", "Approved identity verification is required", 403)


async def account_lock(db, owner: UUID) -> Account:
    await db.execute(insert(Account).values(user_id=owner, available=0, held=0).on_conflict_do_nothing())
    return (await db.scalars(select(Account).where(Account.user_id == owner).with_for_update()
                             .execution_options(populate_existing=True))).one()


def post_entry(db, account, row, event, available, held, actor_id):
    next_available, next_held = int(account.available) + available, int(account.held) + held
    if min(next_available, next_held) < 0:
        raise APIError("real_balance_insufficient", "Insufficient real USDT balance", 409)
    if max(next_available, next_held) > MAX_ATOMIC:
        raise APIError("invalid_amount", "Real USDT ledger limit exceeded", 409)
    account.available, account.held = next_available, next_held
    db.add(Entry(request_id=row.id, event=event, available_delta=available, held_delta=held,
                 actor_id=actor_id, created_at=access.now()))


async def previous(db, ident, owner, kind, value, provider, **fields):
    row = await db.get(Request, ident, populate_existing=True)
    if row and ((row.user_id, row.kind, row.amount_atomic, row.provider) != (owner, kind, value, provider)
                or any(getattr(row, name) != field for name, field in fields.items())):
        raise APIError("conflict", "Request identifier already used", 409)
    return row


async def create(db, *, ident, owner, kind, value, provider, state="pending", **fields):
    result = await db.scalar(insert(Request).values(
        id=ident, user_id=owner, kind=kind, amount_atomic=value, provider=provider,
        state=state, created_at=access.now(), **fields,
    ).on_conflict_do_nothing().returning(Request.id))
    if result is None:
        raise APIError("conflict", "The request or deposit address is already in use", 409)
    return await db.get(Request, result)


async def start_deposit(db, user, adapter: Custody, ident: UUID, value: int, ticket_id: int) -> dict:
    await require_identity(db, user)
    await account_lock(db, user.id)
    row = await previous(db, ident, user.id, "deposit", value, adapter.name, ticket_id=ticket_id)
    if not row:
        destination = await adapter.deposit_address(ident)
        if not valid_address(destination) or destination == CONTRACT:
            raise APIError("real_custody_unavailable", "No verified deposit address is available", 503)
        row = await create(db, ident=ident, owner=user.id, kind="deposit", value=value, provider=adapter.name,
                           ticket_id=ticket_id, deposit_address=destination)
    result = view(row)
    await db.commit()
    return result


async def request_withdrawal(db, user, adapter: Custody, ident: UUID, value: int, destination: str) -> dict:
    await require_identity(db, user)
    account = await account_lock(db, user.id)
    row = await previous(db, ident, user.id, "withdrawal", value, adapter.name, destination=destination)
    if not row:
        internal = await db.scalar(select(Request.id).where(Request.deposit_address == destination).limit(1))
        if (not valid_address(destination) or destination == CONTRACT or internal
                or not await adapter.allowed_destination(destination)):
            raise APIError("invalid_withdrawal_address", "Choose an eligible TRON destination", 422)
        row = await create(db, ident=ident, owner=user.id, kind="withdrawal", value=value, provider=adapter.name,
                           destination=destination)
        post_entry(db, account, row, "reserved", -value, value, user.id)
    result = view(row)
    await db.commit()
    return result


async def lock_request(db, ident, kind, provider):
    owner = await db.scalar(select(Request.user_id).where(Request.id == ident, Request.kind == kind))
    if owner is None:
        raise APIError("not_found", "Funding request not found", 404)
    account = await account_lock(db, owner)
    row = await db.get(Request, ident, with_for_update=True, populate_existing=True)
    if row.provider != provider:
        raise APIError("real_custody_changed", "Custody configuration does not match the request", 409)
    return account, row


async def review_withdrawal(db, admin, adapter: Custody, ident, decision, reason):
    account, row = await lock_request(db, ident, "withdrawal", adapter.name)
    if row.state == "pending":
        row.state, row.reason = decision, reason
        row.reviewer_id, row.reviewed_at = admin.id, access.now()
        if decision == "rejected":
            value = int(row.amount_atomic)
            post_entry(db, account, row, "released", value, -value, admin.id)
    elif row.state != decision or row.reason != reason:
        raise APIError("revision_changed", "The withdrawal state changed", 409)
    result = view(row)
    await db.commit()
    return result


async def confirm_transfer(db, admin, adapter: Custody, ident, kind, tx_id, index):
    account, row = await lock_request(db, ident, kind, adapter.name)
    deposit = kind == "deposit"
    expected, final = ("pending", "credited") if deposit else ("approved", "paid")
    if row.state == final:
        receipt = await db.get(Proof, (tx_id, index))
        if receipt and receipt.request_id == row.id:
            return view(row)
    if row.state != expected:
        raise APIError("revision_changed", "The funding request state changed", 409)
    transfer = await (adapter.confirmed_deposit(tx_id, index) if deposit
                      else adapter.confirmed_payout(row.id, tx_id, index))
    target = row.deposit_address if deposit else row.destination
    if transfer is None:
        raise APIError("real_transfer_unconfirmed", "No confirmed mainnet USDT transfer was found", 409)
    value = int(row.amount_atomic)
    if transfer != Transfer(NETWORK, CONTRACT, tx_id, index, target, value):
        raise APIError("real_transfer_mismatch", "The transfer does not match the request", 409)
    proof = await db.scalar(insert(Proof).values(tx_id=tx_id, log_index=index, request_id=row.id)
                            .on_conflict_do_nothing().returning(Proof.tx_id))
    if proof is None:
        raise APIError("conflict", "The transfer was already reconciled", 409)
    row.state = final
    if deposit:
        row.reviewer_id, row.reviewed_at = admin.id, access.now()
    post_entry(db, account, row, final, value if deposit else 0, 0 if deposit else -value, admin.id)
    result = view(row)
    await db.commit()
    return result


async def reserve_order(db, user, ident: UUID, value: int, broker: str) -> Request:
    """Future execution integration only. Call inside its durable order transaction."""
    await require_identity(db, user)
    account = await account_lock(db, user.id)
    row = await previous(db, ident, user.id, "order", value, broker)
    if row:
        if row.state != "reserved":
            raise APIError("revision_changed", "The real order reservation has closed", 409)
        return row
    row = await create(db, ident=ident, owner=user.id, kind="order", value=value, provider=broker, state="reserved")
    post_entry(db, account, row, "reserved", -value, value, user.id)
    return row


async def finish_order(db, ident: UUID, broker: str, spent: int) -> None:
    """Release unused cash only after final broker evidence. Caller owns the transaction."""
    account, row = await lock_request(db, ident, "order", broker)
    value = int(row.amount_atomic)
    if not 0 <= spent <= value:
        raise APIError("invalid_amount", "Order spend exceeds reserved real funds", 409)
    event = "spent" if spent else "released"
    if row.state != "reserved":
        entry = await db.get(Entry, (ident, event))
        if row.state != event or not entry or entry.available_delta != value - spent:
            raise APIError("revision_changed", "The real order reservation has closed", 409)
        return
    row.state = event
    post_entry(db, account, row, event, value - spent, -value, row.user_id)
