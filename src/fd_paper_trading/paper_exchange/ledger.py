"""Reconstruct the practice books from immutable facts, without prices or order execution."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException

from . import copy_contracts as contracts
from .catalogue import PAIRS
from .ledger_facts import COPY_FILLS, FILLS
from .matching import average_price, settle_spot
from .models import Entry, Trade
from .rules import ZERO, close_amounts, is_cross, margin_cost, number, option_payout, order_reserve


def _amount(raw) -> Decimal:
    value = Decimal(raw)
    if not value.is_finite() or (value and abs(value.adjusted()) > 50):
        raise ValueError("Invalid ledger amount")
    return value


def _decimal(value) -> str:
    # A statement must compare equal after a NUMERIC round trip or snapshot restore.
    return number(value.normalize()) if isinstance(value, Decimal) and value else str(value or 0)


@dataclass
class Inventory:
    symbol: str
    quantity: Decimal = ZERO
    cost_basis: Decimal = ZERO
    cash: Decimal = ZERO
    # Used by settle_spot. Basis, not a display average, drives partial sales.
    avg_price: Decimal = ZERO
    realized_pnl: Decimal = ZERO
    contracts: dict = field(default_factory=dict)


@dataclass
class Lot:
    symbol: str
    side: str
    product: str
    quantity: Decimal
    collateral: Decimal
    opening_fee: Decimal = ZERO
    funding: Decimal = ZERO
    realized: Decimal = ZERO
    cross: bool = False


@dataclass
class Books:
    available: Decimal = ZERO
    funding: Decimal = ZERO
    net_flow: Decimal = ZERO
    currencies: dict[str, Decimal] = field(default_factory=dict)
    holdings: dict[str, Inventory] = field(default_factory=dict)
    plans: dict[str, Inventory] = field(default_factory=dict)
    orders: dict[str, Lot] = field(default_factory=dict)
    positions: dict[str, Lot] = field(default_factory=dict)
    cross_debt: Decimal = ZERO

    def checkpoint(self):
        # Kept on the last verified report only. Historical UTC statements
        # retain their original, immutable balance format.
        return dict(cross_debt=_decimal(self.cross_debt), lots={
            key: dict(fee=_decimal(lot.opening_fee), funding=_decimal(lot.funding),
                      realized=_decimal(lot.realized), cross=lot.cross)
            for key, lot in self.positions.items()
        })

    def resume(self, checkpoint):
        self.cross_debt = _amount(checkpoint["cross_debt"])
        for key, lot in self.positions.items():
            values = checkpoint["lots"][key]
            lot.opening_fee = _amount(values["fee"])
            lot.funding = _amount(values["funding"])
            lot.realized = _amount(values["realized"])
            lot.cross = values["cross"]

    def locks(self):
        locked = {}
        for t in self.orders.values():
            if t.side == "SELL":
                locked[t.symbol] = locked.get(t.symbol, ZERO) + t.quantity
        return locked

    def snapshot(self, locks=None):
        if locks is None:
            locks = self.locks()

        def lots(rows):
            return [dict(id=k, symbol=v.symbol, product=v.product, side=v.side,
                         quantity=_decimal(v.quantity), collateral=_decimal(v.collateral))
                    for k, v in sorted(rows.items())]

        def collateral(product):
            return _decimal(sum(v.collateral for v in self.positions.values() if v.product == product))

        return dict(
            available=_decimal(self.available), funding=_decimal(self.funding), net_flow=_decimal(self.net_flow),
            reserved=_decimal(sum(v.collateral for v in self.orders.values())),
            margin=collateral("futures"), premium=collateral("options"),
            copy_cash=_decimal(sum(p.cash for p in self.plans.values())),
            orders=lots(self.orders), positions=lots(self.positions),
            holdings=[dict(symbol=s, quantity=_decimal(h.quantity), locked=_decimal(locks.get(s, ZERO)),
                           cost_basis=_decimal(h.cost_basis))
                      for s, h in sorted(self.holdings.items()) if h.quantity or locks.get(s)],
            currencies=[dict(asset=s, amount=_decimal(v)) for s, v in sorted(self.currencies.items()) if v],
            plans=[dict(id=k, symbol=v.symbol, quantity=_decimal(v.quantity),
                        cash=_decimal(v.cash), cost_basis=_decimal(v.cost_basis),
                        **({"contracts": v.contracts} if v.contracts else {}))
                   for k, v in sorted(self.plans.items())],
        )

    @classmethod
    def restore(cls, snapshot):
        def lots(key):
            return {r["id"]: Lot(r["symbol"], r["side"], r["product"], _amount(r["quantity"]),
                                 _amount(r["collateral"])) for r in snapshot[key]}

        def inventory(key, by):
            return {r[by]: Inventory(r["symbol"], _amount(r["quantity"]), _amount(r["cost_basis"]),
                                     _amount(r.get("cash", 0)), contracts=r.get("contracts", {})) for r in snapshot[key]}

        return cls(_amount(snapshot["available"]), _amount(snapshot["funding"]), _amount(snapshot["net_flow"]),
                   {r["asset"]: _amount(r["amount"]) for r in snapshot["currencies"]},
                   inventory("holdings", "symbol"), inventory("plans", "id"), lots("orders"), lots("positions"))


class Replay:
    def __init__(self, prior=None, verified_sequence=0, report=None, *, initial_usdt: int):
        self.grant = Decimal(initial_usdt)
        self.book = Books.restore(prior["snapshot"]) if prior else Books()
        self.unverified = None
        if prior:
            self.book.resume(report["settlement"])
            self.unverified = report["unverified_pnl"]
        self.days: dict[date, dict] = {}
        self.current = date.fromisoformat(prior["day"]) if prior else None
        self.sequence = prior["last_sequence"] if prior else 0
        if prior:
            self.days[self.current] = dict(prior)
        self.checks = []
        self.issues = []
        self.issue_count = 0
        self.references = {}
        self.verified_sequence = verified_sequence
        self.verified_tail = prior

    def check(self, code, expected, actual, key=None, *, current=False):
        if expected == actual and not current:
            return
        if current and key:
            seq = self.references.get((code, key), self.references.get(key))
        elif current and code in ("available", "funding", "net_flow"):
            seq = self.references.get(code)
        else:
            seq = self.sequence or None
        row = dict(code=code, key=key, sequence=seq, expected=_decimal(expected),
                   actual=_decimal(actual), ok=expected == actual)
        if current:
            self.checks.append(row)
        if not row["ok"]:
            self.issue_count += 1
            if len(self.issues) < 100:
                self.issues.append(row)

    def close_day(self):
        if self.current is not None:
            self.days[self.current]["snapshot"] = self.book.snapshot()

    def check_statements(self, saved):
        # A transaction can be booked before midnight and commit after the first
        # reader on the new day. Compare exactly the prefix that reader observed.
        verified = {d: row for d, row in self.days.items() if row["first_sequence"] <= self.verified_sequence}
        if self.verified_tail:
            verified[date.fromisoformat(self.verified_tail["day"])] = self.verified_tail
        for day in sorted(verified.keys() | saved.keys()):
            if day not in verified or verified[day] != saved.get(day):
                key = day.isoformat()
                self.references[key] = verified.get(day, {}).get("last_sequence")
                self.check("statement", 1, 0, key, current=True)

    def _post(self, e: Entry, trade: Trade | None):
        data = e.detail or {}
        # A delayed match has two dates: market time and transaction booking time.
        # Legacy records only have the first. Never insert before a preceding posting.
        day = datetime.fromtimestamp(data.get("booked_at", e.occurred_at), UTC).date()
        book = self.book
        if self.current is None or day > self.current:
            self.close_day()
            self.current = day
            self.days[day] = dict(day=day.isoformat(), opening=_decimal(book.available), change="0",
                                  fees="0", flow="0", entries=0, first_sequence=e.sequence)
        row = self.days[self.current]
        fee = e.fee or ZERO
        before = book.available
        book.available += e.amount
        if e.amount:
            self.references["available"] = e.sequence
        if "funding_change" in data:
            self.references["funding"] = e.sequence
        if e.kind in ("RESET", "DEPOSIT", "WITHDRAW"):
            self.references["net_flow"] = e.sequence
        self.check("balance", book.available, e.balance)
        row.update(entries=row["entries"] + 1, last_sequence=e.sequence, closing=_decimal(book.available),
                   change=_decimal(book.available - _amount(row["opening"])),
                   fees=_decimal(_amount(row["fees"]) + fee),
                   flow=_decimal(_amount(row["flow"]) + _amount(data.get("flow", 0))))
        kind = e.kind
        if kind == "GRANT":
            self.check("entry", 1, e.sequence)
            self.check("balance", self.grant, e.amount)
        elif kind == "RESET":
            self.check("balance", self.grant - before, e.amount)
            self.check("funding_balance", -book.funding, _amount(data["funding_change"]))
            self.check("funding_balance", ZERO, _amount(data["funding_balance"]))
            self.check("net_flow", self.grant - before - book.funding, _amount(data["flow"]))
            book.funding = book.net_flow = ZERO
        elif kind in ("DEPOSIT", "WITHDRAW", "TRANSFER_IN", "TRANSFER_OUT"):
            change = _amount(data["funding_change"])
            internal = kind.startswith("TRANSFER")
            self.check("balance", -change if internal else ZERO, e.amount)
            self.check("entry", 1, int(change != 0 and (change > 0) == (kind in ("DEPOSIT", "TRANSFER_OUT"))))
            self.check("net_flow", ZERO if internal else change, _amount(data["flow"]))
            book.funding += change
            if not internal:
                book.net_flow += change
            self.check("funding_balance", book.funding, _amount(data["funding_balance"]))
        elif kind == "CONVERT":
            cash = ZERO
            for asset, delta in ((data["from_asset"], -_amount(data["sent"])),
                                 (data["to_asset"], _amount(data["received"]))):
                if asset == "USDT":
                    cash += delta
                else:
                    book.currencies[asset] = book.currencies.get(asset, ZERO) + delta
                    self.references[asset] = e.sequence
            self.check("balance", cash, e.amount)
        elif kind.startswith("COPY_"):
            self._copy(e, data)
        elif trade is not None:
            self._trade(e, trade, data)
        else:
            self.check("entry", 1, 0)

    def _missing(self, e, key):
        if "booked_at" in (e.detail or {}):
            self.check("entry", 1, 0, key)
        elif self.unverified is None:
            self.unverified = e.sequence

    def _realized(self, e, expected, key):
        value = (e.detail or {}).get("realized_pnl")
        if value is None:
            self._missing(e, key)
        else:
            self.check("realized_pnl", expected, _amount(value), key)

    def _execution_price(self, e, data, key):
        if not data.get("fills"):
            self._missing(e, key)
            return None
        levels = [(_amount(f["price"]), _amount(f["quantity"])) for f in data["fills"]]
        if any(px <= 0 or size <= 0 for px, size in levels):
            raise ValueError("Invalid fill")
        quantity = sum(size for _, size in levels)
        self.check("entry", _amount(data["quantity"]), quantity, key)
        price = average_price(sum(px * size for px, size in levels), quantity)
        self.check("fill_price", price, _amount(data["price"]), key)
        return price

    def _fill(self, e: Entry, data: dict, inventory: Inventory, side: str, key: str, trade=None):
        if self._execution_price(e, data, key) is None:
            return None
        if side == "SELL" and _amount(data["quantity"]) > inventory.quantity:
            self.check("entry", 1, 0, key)
        delta, fee, realized = settle_spot(inventory, PAIRS[inventory.symbol], side, data)
        self.check("fee", fee, e.fee, key)
        if side == "SELL":
            self._realized(e, realized, key)
            if trade is not None:
                self.check("trade_pnl", realized, trade.realized_pnl, str(trade.id))
        return delta

    def _contract_copy(self, e, data, p, key):
        slot = data["slot"]
        self.check("balance", ZERO, e.amount, key)
        self.check("entry", 1, int(data["product"] == "futures" and data["symbol"] == p.symbol), key)
        lots = dict(p.contracts)
        at = data["sample"]
        if e.kind == "COPY_FUNDING":
            lots[slot], change = contracts.funded(
                p.symbol, lots[slot], _amount(data["price"]), _amount(data["funding_rate"]), at,
            )
            self.check("funding_allocated", change, _amount(data["funding"]), key)
        else:
            price = self._execution_price(e, data, key)
            if not price:
                raise ValueError("Missing copy fill")
            size = _amount(data["quantity"])
            if e.kind == "COPY_OPEN":
                self.check("entry", 0, int(slot in lots), key)
                lots[slot], margin, fee = contracts.opened(p.symbol, data["side"], data["leverage"], size, price, at)
                change = -margin - fee
            else:
                lot = lots[slot]
                self.check("entry", 1, int((data["side"], data["leverage"]) == (lot["side"], lot["leverage"])), key)
                self.check("entry_price", _amount(lot["entry_price"]), _amount(data["entry_price"]), key)
                rest, result = contracts.reduced(p.symbol, lot, size, price)
                change, fee, margin = result.payout, result.fee, result.margin
                self._realized(e, result.realized, key)
                self.check("funding_allocated", result.funding, _amount(data["funding"]), key)
                if rest:
                    lots[slot] = rest
                else:
                    del lots[slot]
            self.check("margin", margin, _amount(data["collateral"]), key)
            self.check("fee", fee, e.fee, key)
            self.check("copy_cash", change, _amount(data["copy_change"]), key)
            p.cash += change
        p.contracts = lots
        contracts.update(p, lots)

    def _copy(self, e, data):
        key = data["copy_id"]
        self.references[key] = e.sequence
        plans = self.book.plans
        if e.kind == "COPY_START":
            self.check("entry", 0, int(key in plans), key)
            plans[key] = Inventory(data["symbol"], cash=_amount(data["budget"]))
            self.check("balance", -plans[key].cash, e.amount, key)
        p = plans[key]
        if e.kind in ("COPY_OPEN", "COPY_CLOSE", "COPY_FUNDING"):
            self._contract_copy(e, data, p, key)
        elif e.kind in COPY_FILLS:
            side = e.kind.removeprefix("COPY_")
            change = self._fill(e, data, p, side, key)
            if change is None:
                change = _amount(data["copy_change"])
                p.quantity = _amount(data["copy_quantity"])
            p.cash += change
            self.check("copy_cash", change, _amount(data["copy_change"]), key)
            self.check("balance", ZERO, e.amount, key)
        elif e.kind == "COPY_STOP":
            self.check("copy_quantity", ZERO, p.quantity, key)
            self.check("balance", p.cash, e.amount, key)
            p.cash = ZERO
            del plans[key]
        self.check("copy_cash", p.cash, _amount(data["copy_cash"]), key)
        self.check("copy_quantity", p.quantity, _amount(data["copy_quantity"]), key)

    def _trade(self, e, trade, data):
        key, kind = str(e.trade_id), e.kind
        symbol = data.get("symbol", trade.symbol)
        self.references[key] = e.sequence
        if kind in ("BUY", "SELL"):
            self.references[symbol] = e.sequence
        if trade.side == "SELL" and kind in ("HOLD", "CANCEL", "SELL"):
            self.references["spot_locked", symbol] = e.sequence
        for name in ("symbol", "side", "product"):
            if name in data and data[name] != getattr(trade, name):
                self.check("entry", 1, 0, key)
        qty = _amount(data.get("quantity", trade.quantity))
        book = self.book
        if kind == "HOLD":
            reserved = _amount(data.get("reserved", -e.amount))
            self.check("reserved", -e.amount, reserved, key)
            book.orders[key] = Lot(symbol, trade.side, trade.product, qty, reserved)
        elif kind == "CANCEL":
            order = book.orders.pop(key)
            self.check("reserved", order.collateral, e.amount, key)
            self.check("order_quantity", order.quantity, qty, key)
            if "released" in data:
                self.check("reserved", order.collateral, _amount(data["released"]), key)
        elif kind in ("BUY", "SELL", "OPEN", "PREMIUM"):
            if data.get("entry_price") is not None:
                self.check("entry_price", _amount(data["entry_price"]), trade.entry_price or ZERO, key)
            parent = data.get("parent_id")
            if parent:
                self.references[parent] = e.sequence
                order = book.orders[parent]
                remaining = _amount(data["remaining"])
                reserve = order_reserve(trade, trade.limit_price, remaining)
                if "reserved" in data:
                    self.check("reserved", reserve, _amount(data["reserved"]), parent)
                release = order.collateral - reserve
                order.quantity, order.collateral = remaining, reserve
            else:
                order = book.orders.pop(key, None)
                release = order.collateral if order else ZERO
            if kind in ("BUY", "SELL"):
                holding = book.holdings.setdefault(symbol, Inventory(symbol))
                delta = self._fill(e, data, holding, kind, symbol, trade)
                if delta is None:
                    # Older spot entries use the signed cash change and realized P&L.
                    delta = e.amount - release
                    holding.quantity += qty if kind == "BUY" else -qty
                    holding.cost_basis += -delta + (trade.realized_pnl or ZERO)
                self.check("balance", release + delta, e.amount, key)
            else:
                margin = _amount(data.get("collateral", release - e.amount - (e.fee or ZERO)))
                self.check("balance", release - margin - (e.fee or ZERO), e.amount, key)
                opening_fee = e.fee or ZERO
                if kind == "OPEN" and (price := self._execution_price(e, data, key)) is not None:
                    self.check("entry_price", price, trade.entry_price, key)
                    margin, opening_fee = margin_cost(trade, qty)
                    self.check("margin", margin, _amount(data["collateral"]), key)
                    self.check("fee", opening_fee, e.fee, key)
                book.positions[key] = Lot(symbol, trade.side, trade.product, qty, margin,
                                          opening_fee, cross=is_cross(trade))
        elif kind in ("FUNDING", "MARGIN", "PROTECT"):
            position = book.positions[key]
            if kind == "FUNDING":
                delta = _amount(data["funding"])
                position.funding += delta
                if position.cross:
                    book.cross_debt += max(ZERO, -position.collateral - delta)
                position.collateral = max(ZERO, position.collateral + delta)
            elif kind == "MARGIN":
                position.collateral -= e.amount
            self.check("margin", position.collateral, _amount(data["collateral"]), key)
        elif kind in FILLS:
            lot = book.positions[key]
            self.check("position", lot.quantity - qty, _amount(data.get("remaining", 0)), key)
            if kind == "EXPIRED":
                if data.get("price") is None or trade.strike is None:
                    self._missing(e, key)
                else:
                    payout = option_payout(trade, _amount(data["price"]))
                    self.check("balance", payout, e.amount, key)
                    self.check("fee", ZERO, e.fee, key)
                    lot.realized = payout - lot.collateral
                    self._realized(e, lot.realized, key)
            else:
                self._close(e, trade, data, key, lot, qty)
            if kind != "PARTIAL_CLOSE":
                if data.get("price") is not None:
                    self.check("trade_pnl", lot.realized, trade.realized_pnl, key)
                del book.positions[key]
        else:
            self.check("entry", 1, 0, key)

    def _close(self, e, trade, data, key, lot, qty):
        price = self._execution_price(e, data, key)
        if price is None:
            lot.realized += _amount(data.get("realized_pnl", 0))
            lot.quantity -= qty
            lot.collateral -= _amount(data.get("collateral", lot.collateral))
            return
        margin, opened, allocated, payout, fee, realized = close_amounts(
            trade, price, qty, quantity=lot.quantity, collateral=lot.collateral,
            opening_fee=lot.opening_fee, funding=lot.funding,
        )
        self.check("margin", margin, _amount(data["collateral"]), key)
        self.check("funding_allocated", allocated, _amount(data["funding"]), key)
        lot.quantity -= qty
        lot.collateral -= margin
        lot.opening_fee -= opened
        lot.funding -= allocated
        if lot.cross:
            # Bridged losses change cash, not P&L. Track the pool as a whole
            # so replay does not depend on which sibling received the offset.
            book = self.book
            final = not any(other.cross and other.quantity for other in book.positions.values())
            available = book.available - e.amount
            if final:
                payout -= book.cross_debt
                relief = max(ZERO, -available - payout)
                realized += relief
                fee = max(ZERO, fee - relief)
                payout += relief
                book.cross_debt = ZERO
            else:
                # A non-final close can repay only a share of the existing
                # offsets. Any new shortfall must exhaust available cash first.
                lower = max(-available, payout - book.cross_debt)
                upper = max(-available, payout)
                expected = min(upper, max(lower, e.amount))
                book.cross_debt += expected - payout
                payout = expected
        self.check("balance", payout, e.amount, key)
        self.check("fee", fee, e.fee, key)
        self._realized(e, realized, key)
        lot.realized += realized

    def apply(self, rows):
        for entry, trade in rows:
            expected = self.sequence + 1
            self.sequence = entry.sequence
            self.check("sequence", expected, self.sequence)
            if self.sequence == 1 and entry.kind != "GRANT":
                self.check("entry", 1, 0)
            try:
                self._post(entry, trade)
                if self.sequence == self.verified_sequence:
                    self.verified_tail = dict(self.days[self.current], snapshot=self.book.snapshot())
            except (KeyError, ValueError, TypeError, DecimalException, OverflowError, OSError, AttributeError, AssertionError):
                self.check("entry", 1, 0)

    def compare(self, wallet, actual: Books, locks):
        self.check("sequence", self.sequence, wallet.sequence, current=True)
        if not self.sequence:
            self.check("entry", 1, 0)
        wanted = self.book
        for field in ("available", "funding", "net_flow"):
            self.check(field, getattr(wanted, field), getattr(actual, field), current=True)
        for asset in sorted(wanted.currencies.keys() | actual.currencies.keys()):
            self.check("currency", wanted.currencies.get(asset, ZERO), actual.currencies.get(asset, ZERO),
                       asset, current=True)
        self.check("cross_debt", wanted.cross_debt, actual.cross_debt)
        expected_locks = wanted.locks()
        for symbol in sorted(wanted.holdings.keys() | actual.holdings.keys() | expected_locks.keys()):
            h, a = wanted.holdings.get(symbol), actual.holdings.get(symbol)
            self.check("spot_quantity", h.quantity if h else ZERO, a.quantity if a else ZERO, symbol, current=True)
            self.check("spot_locked", expected_locks.get(symbol, ZERO), locks.get(symbol, ZERO), symbol, current=True)
            self.check("cost_basis", h.cost_basis if h else ZERO, a.cost_basis if a else ZERO, symbol, current=True)
        for collection in ("orders", "positions", "plans"):
            expected_rows, rows = getattr(wanted, collection), getattr(actual, collection)
            for key in sorted(expected_rows.keys() | rows.keys()):
                expected, row = expected_rows.get(key), rows.get(key)
                item = row or expected
                if collection == "plans":
                    if expected and row and (expected.contracts or row.contracts):
                        self.check("entry", 1, int(expected.contracts == row.contracts), key, current=True)
                    keys = {"cash": "copy_cash", "quantity": "copy_quantity", "cost_basis": "copy_basis"}
                elif collection == "orders":
                    keys = {"quantity": "order_quantity", "collateral": "reserved"}
                else:
                    keys = {"quantity": "position", "collateral": "margin" if item.product == "futures" else "premium",
                            "realized": "trade_pnl", "opening_fee": "fee", "funding": "funding_allocated"}
                if not (expected and row and row.symbol == expected.symbol):
                    self.check("entry", 1, 0, key, current=True)
                elif collection != "plans" and (row.side, row.product) != (expected.side, expected.product):
                    self.check("entry", 1, 0, key, current=True)
                for attr, code in keys.items():
                    self.check(code, getattr(expected, attr, ZERO), getattr(row, attr, ZERO), key, current=True)
        return dict(ok=not self.issue_count, issue_count=self.issue_count, checks=self.checks,
                    settlement=dict(wanted.checkpoint(), initial_usdt=int(self.grant)), unverified_pnl=self.unverified,
                    issues=self.issues, sequence=wallet.sequence, snapshot=actual.snapshot(locks))
