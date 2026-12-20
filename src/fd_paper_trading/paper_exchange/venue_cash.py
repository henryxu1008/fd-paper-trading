"""Read-only trading-account cash movements. Never retain addresses, memos or raw exchange replies."""
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .venue_client_transport import require


class Movement(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: Literal["transfer", "deposit", "withdrawal"]
    at: int = Field(ge=0, le=9999999999)
    millisecond: int | None = Field(default=None, ge=0, lt=1000, exclude_if=lambda v: v is None)
    asset: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
    amount: str = Field(pattern=r"^-?[0-9]{1,24}(?:\.[0-9]{1,24})?$")
    fee: str = Field(default="0", pattern=r"^-?[0-9]{1,24}(?:\.[0-9]{1,24})?$")

    @model_validator(mode="after")
    def directions(self):
        amount, fee = Decimal(self.amount), Decimal(self.fee)
        if (not amount or fee > 0 or self.kind != "withdrawal" and fee
                or self.kind == "deposit" and amount < 0 or self.kind == "withdrawal" and amount > 0):
            raise ValueError("Invalid account movement")
        return self


def _negative(raw):
    require(isinstance(raw, str) and not raw.startswith("-"))
    return "-" + raw if raw != "0" else raw


def _settled(row, action):
    if action == "transfers":
        if row["status"] != "CONFIRMED":
            return None
        require(isinstance(row["amount"], str) and not row["amount"].startswith("-"))
        return Movement(id=str(row["tranId"]), kind="transfer", asset=row["asset"], at=row["timestamp"] // 1000,
                        millisecond=row["timestamp"] % 1000,
                        amount=_negative(row["amount"]) if row["type"] == "MAIN_FUNDING" else row["amount"])
    withdrawal = action == "withdrawals"
    # Funding-wallet receipts are outside the spot account balance.
    if row["walletType"] != 0 or row["status"] != (6 if withdrawal else 1):
        return None
    if withdrawal:
        when = datetime.strptime(row["completeTime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        return Movement(id=row["id"], kind="withdrawal", asset=row["coin"], at=int(when.timestamp()),
                        amount=_negative(row["amount"]), fee=_negative(row["transactionFee"]))
    when = row.get("completeTime") or row["insertTime"]
    return Movement(id=str(row["id"]), kind="deposit", asset=row["coin"],
                    at=when // 1000, millisecond=when % 1000, amount=row["amount"])


async def read_movements(wire, start: int, end: int):
    """Bound history and preserve the sync cursor on a truncated or inconsistent page."""
    result = {}

    def add(item):
        if item and start <= item.at <= end:
            key = item.kind, item.id
            require(item == result.setdefault(key, item), "conflict")

    finish = str(end * 1000 + 999)
    if wire.binance:
        window = dict(startTime=str(start * 1000), endTime=finish)
        for action, direction in (("deposits", None), ("withdrawals", None),
                                  ("transfers", "MAIN_FUNDING"), ("transfers", "FUNDING_MAIN")):
            seen = set()
            for page in range(5):
                if direction:
                    raw = await wire.request(action, dict(window, type=direction, current=str(page + 1), size="100"))
                    require(isinstance(raw, dict) and type(raw.get("total")) is int and raw["total"] >= 0)
                    rows = raw.get("rows", [])
                    require(isinstance(rows, list) and len(rows) <= 100 and (rows or not raw["total"]))
                    require(all(r["type"] == direction for r in rows))
                    done = page * 100 + len(rows) == raw["total"]
                    require(done or len(rows) == 100)
                else:
                    rows = await wire.request(action, dict(window, limit="1000", offset=str(page * 1000)))
                    require(isinstance(rows, list) and len(rows) <= 1000)
                    done = len(rows) < 1000
                # Offset pagination may shift while new receipts arrive.
                # Never call an overlapping page a complete history.
                current = {str(row["tranId" if direction else "id"]) for row in rows}
                require(seen.isdisjoint(current), "conflict")
                seen.update(current)
                for row in rows:
                    add(_settled(row, action))
                if done:
                    break
            else:
                return list(result.values()), False
    else:
        # OKX trading balances change at the transfer between funding and
        # trading accounts. Deposits into the separate funding account do not count twice.
        fields = dict(type="1", begin=str(start * 1000), end=finish, limit="100")
        seen = set()
        for _ in range(5):
            rows = await wire.request("bills", fields)
            require(isinstance(rows, list) and len(rows) <= 100)
            current = {row["billId"] for row in rows}
            require(seen.isdisjoint(current), "conflict")
            seen.update(current)
            for row in rows:
                require(row["type"] == "1" and row["subType"] in ("11", "12"))
                when = int(row["ts"])
                item = Movement(id=row["billId"], kind="transfer", at=when // 1000, millisecond=when % 1000,
                                asset=row["ccy"], amount=row["balChg"])
                require((Decimal(item.amount) > 0) == (row["subType"] == "11"))
                add(item)
            if len(rows) < 100:
                break
            cursor = rows[-1]["billId"]
            require(cursor.isdigit() and cursor != fields.get("after"))
            fields = {**fields, "after": cursor}
        else:
            return list(result.values()), False
    return list(result.values()), True
