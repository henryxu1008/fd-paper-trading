"""Funding and conversion commands for virtual balances. No payment or address fields."""

from decimal import Decimal

from sqlalchemy import select

from ..errors import APIError
from . import fill_channels
from .account_context import AccountContext, AssetWriter
from .catalogue import PAIRS, QUANTITY_STEP
from .copying import active
from .matching import buy_size
from .models import Balance, EquityPoint, Holding, Wallet
from .rules import ZERO, cash, number


# Classroom units per USDT. Non-tradable currencies have no route to a market
# position. Crypto always goes through the regular spot book and holdings.
RATES = {asset: Decimal(rate) for asset, rate in {
    "USDT": "1", "USD": "1", "USDC": "1", "EUR": "0.92", "GBP": "0.78", "THB": "34",
    "JPY": "150", "AUD": "1.5", "TWD": "32", "CAD": "1.35", "BRL": "5",
    "IDR": "16000", "HKD": "7.8", "CNY": "7.2", "TRY": "35",
}.items()}
CRYPTO = {p.base: p for p in PAIRS.values() if p.category == "crypto"}
CASH_EVENTS = ("GRANT", "DEPOSIT", "WITHDRAW", "TRANSFER_IN", "TRANSFER_OUT", "CONVERT", "RESET")


def balance_query(owner):
    return select(Balance).where(Balance.user_id == owner, Balance.amount > 0)


async def balances(exchange: AccountContext) -> list[dict]:
    rows = await exchange.session.scalars(balance_query(exchange.user_id).order_by(Balance.asset))
    return currency_values(rows)


def currency_values(rows):
    return [{"asset": r.asset, "amount": number(r.amount), "value": number(cash(r.amount / RATES[r.asset]))}
            for r in rows]


async def convert(exchange: AssetWriter, wallet: Wallet, intent: dict, amount: Decimal, now: int):
    src, dst = intent["from_asset"], intent["to_asset"]
    if src == dst:
        raise APIError("invalid_conversion", "Choose two different currencies")
    if src in CRYPTO or dst in CRYPTO:
        if "USDT" not in (src, dst):
            raise APIError("invalid_conversion", "Crypto conversion requires a USDT side")
        buy = src == "USDT"
        pair = CRYPTO[dst if buy else src]
        frame = exchange.frame(pair.symbol, now).require(now)
        if buy and amount > wallet.available:
            raise APIError("insufficient_usdt", "Insufficient available balance")
        if buy and amount < 10:
            raise APIError("minimum_conversion", "Minimum conversion is 10 USDT")
        size = buy_size(wallet, frame, amount) if buy else amount
        if not size:
            raise APIError("no_depth", "No remaining depth", 409)
        if size % QUANTITY_STEP:
            raise APIError("invalid_quantity", "Check spot lot size")
        if not buy:
            holding = await exchange._holding(pair.symbol)
            unlocked = holding.quantity - holding.locked
            if size > unlocked:
                raise APIError("insufficient_position", "Insufficient unlocked quantity")
            if size * frame.quote.bid < 10 and size != unlocked:
                raise APIError("minimum_conversion", "Small residuals may be converted in full")
        entry = await exchange._place(wallet, {
            "product": "spot", "symbol": pair.symbol, "side": "BUY" if buy else "SELL", "quantity": str(size),
        }, now)
        entry.detail = {**entry.detail, "from_asset": src, "to_asset": dst,
                        "sent": number(-entry.amount) if buy else entry.detail["quantity"],
                        "received": entry.detail["quantity"] if buy else number(entry.amount)}
        return entry

    if src not in RATES or dst not in RATES:
        raise APIError("invalid_conversion", "Unknown currency")
    source = None
    if src != "USDT":
        source = await exchange.session.get(Balance, (wallet.user_id, src))
        if not source or source.amount < amount:
            raise APIError("insufficient_asset", "Insufficient currency balance")
    if amount < 10 * RATES[src] and not (source and amount == source.amount and dst == "USDT"):
        raise APIError("minimum_conversion", "Minimum conversion is 10 USDT")
    received = cash(amount * RATES[dst] / RATES[src])
    if not received:
        raise APIError("invalid_conversion", "Conversion below currency precision")
    if source:
        source.amount -= amount
        if source.amount and not cash(source.amount / RATES[src]):
            raise APIError("currency_dust", "Convert the entire balance to avoid a sub-cent residual")
    if dst != "USDT":
        target = await exchange.session.get(Balance, (wallet.user_id, dst))
        if not target:
            target = Balance(user_id=wallet.user_id, asset=dst, amount=ZERO)
            exchange.session.add(target)
        target.amount += received
    delta = -amount if src == "USDT" else received if dst == "USDT" else ZERO
    return exchange._book(wallet, None, "CONVERT", delta, now, from_asset=src, to_asset=dst,
                          sent=number(amount), received=number(received), rate=number(RATES[dst] / RATES[src]))


async def move(exchange: AssetWriter, wallet: Wallet, intent: dict, now: int):
    operation = intent["operation"]
    if operation == "reset":
        if wallet.sequence != intent["expected_sequence"]:
            raise APIError("wallet_changed", "Review the latest balances before resetting", 409)
        held = await exchange.session.scalar(
            select(Holding.symbol).where(Holding.user_id == wallet.user_id, Holding.quantity > 0).limit(1)
        )
        if exchange.active_count or held or await active(exchange) or await balances(exchange):
            raise APIError("wallet_in_use", "Exit positions, copies, balances and orders before resetting", 409)
        # Explicit opt-in belongs to this round. Keep the receipt for replay,
        # but never expose a new round through an old grant.
        await fill_channels.revoke(exchange.session, wallet.user_id)
        previous = wallet.funding + wallet.available
        grant = Decimal(wallet.initial_usdt)
        wallet.funding = wallet.net_flow = ZERO
        wallet.reset_at = now
        point = await exchange.session.get(EquityPoint, (wallet.user_id, now // 3600))
        if point:
            point.at, point.equity, point.pnl = now, grant, ZERO
        else:
            exchange.session.add(EquityPoint(user_id=wallet.user_id, hour=now // 3600, at=now, equity=grant, pnl=ZERO))
        return exchange._book(wallet, None, "RESET", grant - wallet.available, now,
                              previous_value=number(previous), funding_change=number(wallet.available - previous),
                              funding_balance="0", flow=number(grant - previous))
    amount = Decimal(intent["amount"])
    if amount <= 0:
        raise APIError("invalid_quantity", "Amount must be positive")
    if operation == "deposit" and amount >= 1_000_000_000:
        raise APIError("invalid_quantity", "Deposit must be below one billion practice USDT")
    if operation == "convert":
        return await convert(exchange, wallet, intent, amount, now)
    # Deposit and withdrawal affect net contributions. Internal transfers do not.
    funding = amount if operation in ("deposit", "transfer_out") else -amount
    if wallet.funding + funding < 0:
        raise APIError("insufficient_funding", "Insufficient funding balance")
    wallet.funding += funding
    internal = operation in ("transfer_in", "transfer_out")
    if not internal:
        wallet.net_flow += funding
    return exchange._book(wallet, None, operation.upper(), -funding if internal else ZERO, now,
                          funding_change=number(funding), funding_balance=number(wallet.funding),
                          flow="0" if internal else number(funding))
