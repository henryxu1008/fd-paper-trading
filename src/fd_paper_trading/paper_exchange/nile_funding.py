"""An isolated, append-only testnet deposit ledger. No production wallet access."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Numeric, String, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, tron_nile
from .identity_review import IdentityReview

PAGE_SIZE = 25
MAX_CLAIMS = 200
POOL_LOCK = 0x46444E494C45504C


class NileAddress(ExchangeBase):
    __tablename__ = "exchange_nile_addresses"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    address: Mapped[str] = mapped_column(String(34), unique=True)
    contract: Mapped[str] = mapped_column(String(34))
    created_at: Mapped[int] = mapped_column(BigInteger)


class NileClaim(ExchangeBase):
    __tablename__ = "exchange_nile_claims"
    __table_args__ = (
        CheckConstraint("state IN ('pending','failed','unmatched','credited')", name="ck_nile_claim_state"),
        Index("ix_nile_claim_time", "updated_at", "user_id", "tx_id"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey(NileAddress.user_id), primary_key=True)
    tx_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(12))
    updated_at: Mapped[int] = mapped_column(BigInteger)


class NileCredit(ExchangeBase):
    __tablename__ = "exchange_nile_credits"
    __table_args__ = (
        CheckConstraint("amount_atomic > 0 AND log_index >= 0 AND block_number > 0", name="ck_nile_credit_value"),
        Index("ix_nile_credit_owner", "user_id"),
    )
    tx_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    log_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(NileAddress.user_id))
    block_number: Mapped[int] = mapped_column(BigInteger)
    amount_atomic: Mapped[Decimal] = mapped_column(Numeric(78, 0))


def amount(value: int | Decimal | None) -> str:
    whole, cents = divmod(int(value or 0), 1_000_000)
    return f"{whole}.{cents:06d}"


def claim_view(claim: NileClaim, total: int | Decimal | None) -> dict:
    return {"tx_id": claim.tx_id, "state": claim.state, "amount": amount(total), "updated_at": claim.updated_at}


async def eligible(db, user: User) -> bool:
    return not user.is_admin and await db.scalar(select(IdentityReview.status).where(
        IdentityReview.user_id == user.id,
    )) == "approved"


async def require_eligible(db, user: User) -> None:
    if not await eligible(db, user):
        raise APIError("nile_identity_required", "Manual identity review is required for the test", 403)


def verify_contract(settings: tron_nile.NileSettings, account: NileAddress) -> None:
    if account.contract != settings.contract:
        raise APIError("nile_contract_changed", "The test token configuration has changed", 409)


async def totals(db, owner: UUID) -> dict[str, Decimal]:
    query = (select(NileCredit.tx_id, func.sum(NileCredit.amount_atomic))
             .where(NileCredit.user_id == owner).group_by(NileCredit.tx_id))
    return dict((await db.execute(query)).all())


async def overview(db, user: User, settings: tron_nile.NileSettings | None) -> dict:
    if settings is None:
        return {"enabled": False}
    account = await db.get(NileAddress, user.id)
    if account:
        verify_contract(settings, account)
    claims = await db.scalars(select(NileClaim).where(NileClaim.user_id == user.id)
                              .order_by(NileClaim.updated_at.desc(), NileClaim.tx_id).limit(PAGE_SIZE))
    sums = await totals(db, user.id)
    return {"enabled": True, "network": "tron-nile", "contract": settings.contract,
            "eligible": await eligible(db, user), "address": account.address if account else None,
            "balance": amount(sum(int(value) for value in sums.values())),
            "items": [claim_view(claim, sums.get(claim.tx_id)) for claim in claims]}


async def allocate(db, user: User, settings: tron_nile.NileSettings) -> dict:
    await require_eligible(db, user)
    account = await db.get(NileAddress, user.id)
    if account:
        verify_contract(settings, account)
        return {"address": account.address}
    await db.execute(select(func.pg_advisory_xact_lock(POOL_LOCK)))
    deployed = await db.scalar(select(NileAddress.contract).limit(1))
    if deployed is not None and deployed != settings.contract:
        raise APIError("nile_contract_changed", "The test token configuration has changed", 409)
    occupied = set(await db.scalars(select(NileAddress.address)))
    for address in settings.addresses:
        if address not in occupied:
            db.add(NileAddress(user_id=user.id, address=address, contract=settings.contract, created_at=access.now()))
            await db.commit()
            return {"address": address}
    raise APIError("nile_pool_empty", "No test receiving address is available", 409)


async def record(db, user: User, settings: tron_nile.NileSettings, tx_id: str) -> dict:
    await require_eligible(db, user)
    account = await db.get(NileAddress, user.id)
    if account is None:
        raise APIError("nile_address_required", "Create a test receiving address first", 409)
    verify_contract(settings, account)
    key = {"user_id": user.id, "tx_id": tx_id}
    claim = await db.get(NileClaim, key)
    if claim is not None and claim.state == "credited":
        total = await db.scalar(select(func.sum(NileCredit.amount_atomic)).where(
            NileCredit.tx_id == tx_id, NileCredit.user_id == user.id,
        ))
        return claim_view(claim, total)
    if claim is None and await db.scalar(select(func.count()).select_from(NileClaim).where(
        NileClaim.user_id == user.id,
    )) >= MAX_CLAIMS:
        raise APIError("nile_claim_limit", "The sandbox claim limit has been reached", 429)

    result = await tron_nile.verify(settings, tx_id, account.address)
    if claim is None:
        claim = NileClaim(**key, state=result.state, updated_at=access.now())
        db.add(claim)
    else:
        claim.state, claim.updated_at = result.state, access.now()
    total = 0
    if result.transfers:
        entries = [dict(**key, log_index=item.log_index, amount_atomic=item.amount_atomic, block_number=result.block)
                   for item in result.transfers]
        await db.execute(insert(NileCredit).values(entries).on_conflict_do_nothing(
            index_elements=[NileCredit.tx_id, NileCredit.log_index]
        ))
        persisted = (await db.execute(select(NileCredit.log_index, NileCredit.user_id, NileCredit.amount_atomic,
                                             NileCredit.block_number).where(
            NileCredit.tx_id == tx_id, NileCredit.log_index.in_([item.log_index for item in result.transfers]),
        ))).all()
        expected = {(item.log_index, user.id, item.amount_atomic, result.block) for item in result.transfers}
        if {tuple(row) for row in persisted} != expected:
            raise APIError("nile_conflict", "The confirmed event differs from the sandbox ledger", 409)
        total = sum(item.amount_atomic for item in result.transfers)
    response = claim_view(claim, total)
    await db.commit()
    return response


async def admin_view(db, offset: int) -> dict:
    total = await db.scalar(select(func.sum(NileCredit.amount_atomic)))
    credits = select(func.sum(NileCredit.amount_atomic)).where(
        NileCredit.user_id == NileClaim.user_id, NileCredit.tx_id == NileClaim.tx_id,
    ).correlate(NileClaim).scalar_subquery()
    rows = (await db.execute(select(NileClaim, User.email, NileAddress.address, credits)
                             .join(User, User.id == NileClaim.user_id)
                             .join(NileAddress, NileAddress.user_id == NileClaim.user_id)
                             .order_by(NileClaim.updated_at.desc(), NileClaim.user_id, NileClaim.tx_id)
                             .offset(offset).limit(PAGE_SIZE + 1))).all()
    return {
        "enabled": True, "total_credited": amount(total),
        "items": [{**claim_view(claim, credited), "user_id": str(claim.user_id),
                   "email": email, "address": address} for claim, email, address, credited in rows[:PAGE_SIZE]],
        "next": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
    }


async def reconcile(db, user_id: UUID, tx_id: str, settings: tron_nile.NileSettings) -> dict:
    address = await db.get(NileAddress, user_id)
    claim = await db.get(NileClaim, {"user_id": user_id, "tx_id": tx_id})
    if address is None or claim is None:
        raise APIError("not_found", "Unknown Nile claim", 404)
    verify_contract(settings, address)
    result = await tron_nile.verify(settings, tx_id, address.address)
    saved = (await db.execute(select(NileCredit.log_index, NileCredit.amount_atomic, NileCredit.block_number)
                              .where(NileCredit.user_id == user_id, NileCredit.tx_id == tx_id))).all()
    expected = {(item.log_index, item.amount_atomic, result.block) for item in result.transfers}
    return {"chain_state": result.state, "chain_amount": amount(sum(item.amount_atomic for item in result.transfers)),
            "ledger_amount": amount(sum(int(row.amount_atomic) for row in saved)),
            "matches": result.state != "pending" and {tuple(row) for row in saved} == expected}
