"""Account management service: creation, balances, summary, reset.

Owns the transaction boundary for account mutations. The fill-engine execution
engine is the live trading cache; Postgres (via this service) is the durable
source of truth.
"""

import uuid
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings, get_settings
from ..marketdata import MarketDataProvider
from ..persistence.models import Account, BalanceTransaction, OrderStatus
from ..persistence.repositories import AccountRepository, PositionLotRepository
from ..valuation import marked_equity_by_currency


class UnconfirmedVenueOrders(ValueError):
    """Resetting local balances cannot settle exposure at an external venue."""


class AccountService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
        provider: MarketDataProvider | None = None,
    ) -> None:
        self.session = session
        self.repo = AccountRepository(session)
        self.settings = settings or get_settings()
        # Optional: with it, equity marks positions at the latest close; without
        # it, the shared helper falls back to book value.
        self.provider = provider

    async def create(
        self,
        user_id: uuid.UUID,
        name: str,
        starting_balance: Decimal | None,
        asset_classes: list[str] | None = None,
    ) -> Account:
        settings = self.settings
        balance = (
            starting_balance if starting_balance is not None else settings.default_starting_balance
        )
        venue = "PAPER-" + uuid.uuid4().hex[:12].upper()
        account = Account(
            user_id=user_id,
            name=name,
            venue=venue,
            currency=settings.account_currency,
            asset_classes=asset_classes,
            starting_balance=balance,
            cash_balance=balance,
        )
        account = await self.repo.create(account)
        await self.repo.add_balance_transaction(
            BalanceTransaction(
                account_id=account.id,
                type="deposit",
                amount=balance,
                balance_after=balance,
                reference="initial",
            )
        )
        return account

    async def deposit(self, account: Account, amount: Decimal) -> Account:
        if amount == 0:
            raise ValueError("amount must be non-zero")
        new_balance = account.cash_balance + amount
        if new_balance < 0:
            raise ValueError("insufficient cash for withdrawal")
        account.cash_balance = new_balance
        await self.repo.add_balance_transaction(
            BalanceTransaction(
                account_id=account.id,
                type="deposit" if amount > 0 else "withdrawal",
                amount=amount,
                balance_after=new_balance,
            )
        )
        return account

    async def summary(self, account: Account) -> dict:
        open_orders = await self.repo.count_open_orders(account.id)
        open_positions = sum(1 for p in account.positions if p.quantity != 0)
        equity_by_currency = await marked_equity_by_currency(
            self.session, account, self.provider
        )
        multi_currency = len(equity_by_currency) > 1
        equity = equity_by_currency.get(account.currency, account.cash_balance)
        return {
            "id": account.id,
            "name": account.name,
            "venue": account.venue,
            "currency": account.currency,
            "cash_balance": account.cash_balance,
            "equity": equity,
            "equity_by_currency": equity_by_currency,
            "multi_currency": multi_currency,
            "open_positions": open_positions,
            "open_orders": open_orders,
            "created_at": account.created_at,
        }

    async def reset(
        self,
        account: Account,
        starting_balance: Decimal | None,
    ) -> Account:
        """Cancel open orders, flatten positions, and restore the starting balance.

        Positions are currently flattened at cost basis (zero realized PnL)
        because live market prices are not yet available; once the market-data
        layer is wired, this will flatten at current market. When the execution
        engine is integrated, open orders will also be cancelled on the engine.
        """
        active = await self.repo.list_open_orders(account.id)
        if any(not order.is_paper for order in active):
            raise UnconfirmedVenueOrders("Verify outstanding orders at the venue before resetting the account")
        for order in active:
            order.status = OrderStatus.CANCELLED
            order.reject_reason = "account reset"

        # Flatten at cost basis: return each position's cost to cash.
        for pos in list(account.positions):
            if pos.quantity != 0:
                account.cash_balance += pos.quantity * pos.avg_price
                pos.quantity = Decimal("0")

        # Clear every lot (change paper-fees-and-t1-settlement): a reset account
        # that kept lots would have a sellable balance with no position behind it,
        # and the next buy's T+1 gate would be measured against stale batches.
        await PositionLotRepository(self.session).delete_for_account(account.id)

        target = (
            starting_balance if starting_balance is not None else account.starting_balance
        )
        delta = target - account.cash_balance
        account.cash_balance = target
        account.starting_balance = target
        await self.repo.add_balance_transaction(
            BalanceTransaction(
                account_id=account.id,
                type="reset",
                amount=delta,
                balance_after=target,
                reference="account reset",
            )
        )
        await self.session.flush()
        return account
