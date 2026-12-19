"""Transactional exercise ledger backed by one locked PostgreSQL wallet per user."""

from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Callable, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..isolated_contract import (
    IsolatedPosition,
    closing_pnl,
    is_liquidatable,
    liquidation_price,
    opening_amounts,
    unrealized_pnl,
)
from ..paper_markets.domain import quote_state, utcnow
from ..paper_markets.models import ExerciseMarketTick
from ..paper_markets.service import MarketAuthority
from ..persistence.repositories import AccountRepository
from .models import ExerciseJournal, ExercisePosition, ExerciseReceipt, ExerciseRequest, ExerciseWallet

_LEVERAGES = (1, 2, 5, 10)
_GRANT = Decimal("10000")
_STEP = Decimal("0.000001")
_MONEY = Decimal("0.00000001")
_FEE = Decimal("0.0004")
_MAINTENANCE = Decimal("0.005")
_ZERO = Decimal(0)
_VISIBLE_HISTORY = 50


def _money(amount: Decimal, *, debit: bool = False) -> Decimal:
    return amount.quantize(_MONEY, rounding=ROUND_CEILING if debit else ROUND_HALF_EVEN)


def _number(amount: Decimal) -> str:
    return format(_money(amount), "f")


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _arithmetic(position: ExercisePosition) -> IsolatedPosition:
    return IsolatedPosition(
        side=cast(Literal["long", "short"], position.side.lower()),
        quantity=position.quantity,
        entry_price=position.entry_price,
        leverage=position.leverage,
        open_fee_rate=position.trade_fee_rate,
        maintenance_margin_rate=position.maintenance_rate,
    )


def _receipt(receipt: ExerciseReceipt) -> dict:
    return {
        "id": str(receipt.id),
        "position_id": str(receipt.position_id),
        "kind": receipt.kind,
        "side": receipt.side,
        "quantity": _number(receipt.quantity),
        "price": _number(receipt.price),
        "fee": _number(receipt.fee),
        "realized_pnl": _number(receipt.realized_pnl),
        "occurred_at": _time(receipt.occurred_at),
    }


class PaperPerpetual:
    def __init__(
        self, session: AsyncSession, user_id: UUID, account_id: UUID, *, clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.account_id = account_id
        self.clock = clock
        self.market = MarketAuthority(session, user_id)

    async def _lock_wallet(self) -> ExerciseWallet:
        if self.session.get_bind().dialect.name != "postgresql":
            raise APIError("paper_perpetual_unavailable", "Local PostgreSQL is required", 503)
        owner_account = await AccountRepository(self.session).get_for_user(
            self.account_id, self.user_id, eager=False,
        )
        if owner_account is None:
            raise APIError("not_found", "Account not found", 404)

        created = await self.session.scalar(
            insert(ExerciseWallet)
            .values(user_id=self.user_id, available=_ZERO, reserved=_ZERO, scenario="RESET", journal_sequence=0)
            .on_conflict_do_nothing(index_elements=[ExerciseWallet.user_id])
            .returning(ExerciseWallet.user_id)
        )
        wallet = await self.session.get(
            ExerciseWallet, self.user_id, with_for_update=True, populate_existing=True,
        )
        if wallet is None:
            raise RuntimeError("Exercise wallet missing after initialization")
        if created is not None:
            self._book(wallet, "GRANT", _GRANT, self.clock())
        return wallet

    def _book(self, wallet: ExerciseWallet, kind: str, amount: Decimal, now: datetime) -> None:
        wallet.available += amount
        wallet.journal_sequence += 1
        self.session.add(ExerciseJournal(
            id=uuid4(), user_id=self.user_id, sequence=wallet.journal_sequence, kind=kind,
            amount=amount, balance_after=wallet.available, occurred_at=now,
        ))

    async def _position(self) -> ExercisePosition | None:
        return await self.session.get(ExercisePosition, self.user_id)

    async def _snapshot(self, wallet: ExerciseWallet, quote: ExerciseMarketTick, now: datetime) -> dict:
        await self.session.flush()
        mark = quote.price
        observed_at = int(quote.observed_at.timestamp())
        position = await self._position()
        current = None
        equity = wallet.available
        if position is not None:
            contract = _arithmetic(position)
            pnl = unrealized_pnl(contract, mark)
            equity += max(_ZERO, position.margin + pnl)
            if position.account_id == self.account_id:
                liq = liquidation_price(contract)
                current = {
                    "id": str(position.id),
                    "side": position.side,
                    "quantity": _number(position.quantity),
                    "leverage": position.leverage,
                    "entry_price": _number(position.entry_price),
                    "isolated_margin": _number(position.margin),
                    "liquidation_price": _number(liq) if liq is not None else None,
                    "unrealized_pnl": _number(pnl),
                    "opened_at": _time(position.opened_at),
                }
        recent_receipts = (await self.session.scalars(
            select(ExerciseReceipt).where(
                ExerciseReceipt.user_id == self.user_id,
                ExerciseReceipt.account_id == self.account_id,
            ).order_by(ExerciseReceipt.occurred_at.desc(), ExerciseReceipt.id.desc())
            .limit(_VISIBLE_HISTORY)
        )).all()
        recent_entries = (await self.session.scalars(
            select(ExerciseJournal).where(ExerciseJournal.user_id == self.user_id)
            .order_by(ExerciseJournal.sequence.desc()).limit(_VISIBLE_HISTORY)
        )).all()
        return {
            "market": {
                "symbol": "BTC-USDT", "mark_price": _number(mark), "scenario": quote.scenario,
                "observed_at": observed_at, "source": "local_synthetic", "market_state": "open",
                "quote_state": quote_state(observed_at, int(now.timestamp())),
                "quantity_step": format(_STEP, "f"), "leverage_options": list(_LEVERAGES),
                "fee_rate": format(_FEE, "f"),
            },
            "wallet": {
                "currency": "USDT",
                "available": _number(wallet.available),
                "reserved": _number(wallet.reserved),
                "equity": _number(equity),
            },
            "position": current,
            "receipts": [_receipt(row) for row in recent_receipts],
            "journal": [
                {
                    "id": str(row.id), "kind": row.kind, "amount": _number(row.amount),
                    "balance_after": _number(row.balance_after), "occurred_at": _time(row.occurred_at),
                }
                for row in recent_entries
            ],
        }

    async def snapshot(self) -> dict:
        wallet = await self._lock_wallet()
        now = self.clock()
        quote = await self.market.initialize(now, scenario=wallet.scenario)
        result = await self._snapshot(wallet, quote, now)
        await self.session.commit()
        return result

    async def apply(self, request_id: str, action: str, fields: dict) -> dict:
        wallet = await self._lock_wallet()
        payload = {"action": action, "account_id": str(self.account_id), **fields}
        existing = await self.session.get(ExerciseRequest, (self.user_id, request_id))
        if existing is not None:
            if existing.payload != payload:
                raise APIError("idempotency_conflict", "This request ID is already bound to another exercise action", 409)
            result = {"replayed": True, **existing.result}
            await self.session.commit()
            return result

        position = await self._position()
        if position is not None and position.account_id != self.account_id:
            raise APIError("position_in_other_account", "The active position belongs to another one of your accounts", 409)
        now = self.clock()
        if action == "open":
            if position is not None:
                raise APIError("position_exists", "Close the active position before opening another", 409)
            quote = await self.market.execution_quote(now)
            receipt = self._open(wallet, fields, now, quote.price)
        elif action == "close":
            if position is None or fields["position_id"] != str(position.id):
                raise APIError("position_not_active", "The selected position is not active", 409)
            quote = await self.market.execution_quote(now)
            receipt = await self._settle(wallet, position, now, quote.price, liquidation=False)
        elif action == "scenario":
            quote = await self.market.scenario(now, request_id, fields["scenario"], wallet.scenario)
            wallet.scenario = quote.scenario
            receipt = None
            if position is not None and is_liquidatable(_arithmetic(position), quote.price):
                receipt = await self._settle(wallet, position, now, quote.price, liquidation=True)
        else:
            raise RuntimeError("Unknown exercise action")

        result = {
            "receipt": _receipt(receipt) if receipt is not None else None,
            "snapshot": await self._snapshot(wallet, quote, now),
        }
        self.session.add(ExerciseRequest(
            user_id=self.user_id, client_request_id=request_id, payload=payload, result=result,
        ))
        await self.session.commit()
        return {"replayed": False, **result}

    def _open(self, wallet: ExerciseWallet, fields: dict, now: datetime, price: Decimal) -> ExerciseReceipt:
        quantity = Decimal(fields["quantity"])
        leverage = fields["leverage"]
        if not _STEP <= quantity <= 10 or quantity % _STEP or leverage not in _LEVERAGES:
            raise APIError("invalid_order", "Quantity or leverage is outside the exercise rules", 400)
        if wallet.reserved != _ZERO:
            raise RuntimeError("An inactive exercise wallet must not hold collateral")
        position = ExercisePosition(
            user_id=self.user_id, id=uuid4(), account_id=self.account_id,
            side=fields["side"], quantity=quantity, leverage=leverage, entry_price=price,
            trade_fee_rate=_FEE, maintenance_rate=_MAINTENANCE, opened_at=now,
        )
        figure = opening_amounts(_arithmetic(position))
        position.margin = _money(figure.initial_margin, debit=True)
        position.opening_fee = _money(figure.open_fee, debit=True)
        if wallet.available < position.margin + position.opening_fee:
            raise APIError("insufficient_usdt", "Not enough virtual USDT for collateral and opening fee", 400)
        wallet.reserved = position.margin
        self._book(wallet, "OPEN_MARGIN", -position.margin, now)
        self._book(wallet, "OPEN_FEE", -position.opening_fee, now)
        self.session.add(position)
        return self._record(position, "OPEN", price, position.opening_fee, _ZERO, now)

    async def _settle(
        self, wallet: ExerciseWallet, position: ExercisePosition, now: datetime, price: Decimal, *, liquidation: bool,
    ) -> ExerciseReceipt:
        if wallet.reserved != position.margin:
            raise RuntimeError("Exercise collateral invariant failed")
        figure = closing_pnl(_arithmetic(position), price, close_fee_rate=position.trade_fee_rate)
        # Collateral alone absorbs losses: an adverse gap cannot debit spare
        # wallet funds. Charge only the fee that can be paid from proceeds.
        recovery = max(_ZERO, _money(position.margin + figure.gross_pnl))
        close_fee = min(recovery, _money(figure.close_fee, debit=True))
        payout = recovery - close_fee
        round_trip_pnl = payout - position.margin - position.opening_fee
        wallet.reserved = _ZERO
        kind = "LIQUIDATION" if liquidation else "CLOSE"
        self._book(wallet, f"{kind}_SETTLEMENT", payout, now)
        await self.session.delete(position)
        return self._record(position, kind, price, close_fee, round_trip_pnl, now)

    def _record(
        self, position: ExercisePosition, kind: str, price: Decimal, fee: Decimal,
        realized_pnl: Decimal, now: datetime,
    ) -> ExerciseReceipt:
        receipt = ExerciseReceipt(
            id=uuid4(), user_id=self.user_id, account_id=self.account_id, position_id=position.id,
            kind=kind, side=position.side, quantity=position.quantity, price=price, fee=fee,
            realized_pnl=realized_pnl, occurred_at=now,
        )
        self.session.add(receipt)
        return receipt
