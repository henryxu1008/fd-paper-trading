"""Bounded, overlapping imports in UTC. New instruments require unambiguous venue terms."""

import json
import re
import time
from decimal import Decimal, localcontext

from .order_wire import _BINANCE_STATES, _OKX_STATES
from .venue_adapter import MAX_SPOT, SWAPS, okx_id, valid_spot_symbol
from .venue_markets import read_markets
from .venue_rules import spot_rules, swap_rules
from .venue_errors import VenueError, require
from .venue_cash import read_movements

_ASSET = re.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")
_NUMBER = re.compile(r"-?[0-9]{1,24}(?:\.[0-9]{1,24})?")
_DAY = 86400


def _num(raw, *, positive=False, signed=False) -> str:
    require(isinstance(raw, str) and _NUMBER.fullmatch(raw))
    n = Decimal(raw)
    require((not positive or n > 0) and (signed or n >= 0))
    return "0" if n == 0 else raw


def _optional(value):
    return None if value in (None, "") else _num(value)


def _rows(data):
    require(isinstance(data, list) and all(isinstance(r, dict) for r in data))
    return data


def _one(data):
    require(len(_rows(data)) == 1)
    return data[0]


async def leverage(wire, instrument, mode):
    rows = await wire.request("leverage", {"instId": instrument, "mgnMode": mode})
    if len(_rows(rows)) != 1:
        return None
    r = rows[0]
    if r.get("instId") != instrument or r.get("mgnMode") != mode or r.get("posSide") != "net":
        return None
    return _num(r["lever"], positive=True) if r.get("lever") else None


def _event(row, symbol, product, kind, binance):
    status, fee, asset = "filled", None, None
    if binance:
        at = row["updateTime" if kind == "order" else "time"]
        if kind == "order":
            side, uid, quantity = row["side"], row["orderId"], row["origQty"]
            status = _BINANCE_STATES.get(row["status"], "unknown")
        else:
            require(type(row["isBuyer"]) is bool)
            side = "BUY" if row["isBuyer"] else "SELL"
            uid, quantity, asset = row["id"], row["qty"], row["commissionAsset"]
            # Binance reports commission charged, OKX already reports a
            # signed balance change (negative cost, positive rebate).
            fee = format(Decimal(_num(row["commission"], signed=True)).copy_negate(), "f")
        price = row["price"]
    elif kind == "order":
        uid, at = row["ordId"], row["uTime"]
        side, quantity, price = row["side"].upper(), row["sz"], row["px"]
        status = _OKX_STATES.get(row["state"], "unknown")
    else:
        uid, at = row["billId"], row["ts"]
        if kind == "funding":
            side = quantity = price = None
            # Isolated funding can reduce position equity while the balance
            # change is zero. OKX records the payment in the bill's PnL.
            fee, asset, status = row.get("pnl") or row["balChg"], row["ccy"], "settled"
        else:
            side, quantity, price = row["side"].upper(), row["fillSz"], row["fillPx"]
            fee, asset = row["fee"], row["feeCcy"]
            if row.get("subType") in {"100", "101", "102", "103", "104", "105", "106", "107"}:
                kind, status = "liquidation", "settled"
    require(side in ("BUY", "SELL", None) and re.fullmatch(r"-?[0-9]{1,62}", str(uid)))
    require(re.fullmatch(r"[0-9]{1,13}", str(at)))
    if fee is not None:
        fee = _num(fee, signed=True)
        require(isinstance(asset, str) and _ASSET.fullmatch(asset))
    event = dict(id=str(uid), kind=kind, symbol=symbol, product=product, side=side, quantity=_optional(quantity),
                 price=_optional(price), fee=fee, fee_asset=asset, status="unknown" if status == "cancel_pending" else status,
                 at=int(at) // 1000)
    if kind != "order":
        event["millisecond"] = int(at) % 1000
    if kind == "order":
        if binance and row.get("type") in ("TAKE_PROFIT_LIMIT", "STOP_LOSS_LIMIT"):
            event["native_type"] = row["type"]
            event["trigger"] = _num(row["stopPrice"], positive=True)
            if row.get("orderListId") not in (None, -1):
                event["list_id"] = str(row["orderListId"])
        cumulative = row.get("executedQty" if binance else "accFillSz")
        if cumulative is not None:
            event["filled"] = _num(cumulative)
        client = row.get("clientOrderId" if binance else "clOrdId")
        if isinstance(client, str) and re.fullmatch(r"[a-f0-9]{32}", client):
            event["client_id"] = client
    if kind == "funding":
        event["cash_change"] = _num(row["balChg"], signed=True)
    if kind in ("fill", "liquidation"):
        if binance and row.get("quoteQty") is not None:
            event["quote"] = _num(row["quoteQty"], positive=True)
        if product == "swap" and row.get("fillPnl") not in ("", None):
            event["pnl"] = _num(row["fillPnl"], signed=True)
    if kind == "fill":
        # Trade IDs, bill IDs and client IDs are not venue order IDs. Never
        # infer a link when the venue omits its assigned order identifier.
        order_id = row.get("orderId" if binance else "ordId")
        if type(order_id) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,31}", str(order_id)):
            event["order_id"] = str(order_id)
    return event


class _Import:
    def __init__(self, wire, account, since, balance_window):
        self.wire, self.account, self.since = wire, account, since
        self.cash_through = None
        self.instruments = []
        self.positions = []
        self.prices = {"USDT": "1"}
        self.events = {}
        self.order_updates = {}
        if wire.binance:
            # The account identity call already supplied the cash balances.
            require(balance_window)
            self._observation(*balance_window)

    def _observation(self, requested, now):
        self.observed_from, self.observed_at = requested, now
        require(type(self.since) is int and 0 <= self.since <= now and requested <= now)
        start = self.since or now - _DAY + 1
        # One sync covers at most seven days. Never silently skip a gap
        # outside the OKX three-month history or cross a truncated page.
        self.start = max(start, now - 89 * _DAY)
        self.complete = self.start == start
        self.end = min(now, self.start + 7 * _DAY - 1)
        self.catchup = self.end < now

    def _add(self, row, symbol, product, kind, *, pending=False):
        event = _event(row, symbol, product, kind, self.wire.binance)
        key = (event["kind"], symbol, product, event["id"])
        old = self.events.get(key)
        if not pending and not old and not self.start <= event["at"] <= self.end:
            return
        if kind == "order":
            # Pending, archive and recent order pages can overlap or race.
            # Preserve millisecond order until after choosing one observation.
            updated = int(row["updateTime" if self.wire.binance else "uTime"])
            if old:
                previous = self.order_updates[key]
                if updated < previous:
                    return
                if updated == previous:
                    rank = {"unknown": 0, "open": 1, "partial": 2}
                    if rank.get(event["status"], 3) < rank.get(old["status"], 3):
                        return
                    if (old["status"] == event["status"] and old.get("filled") and event.get("filled")
                            and Decimal(old["filled"]) > Decimal(event["filled"])):
                        return
                    if old["status"] not in rank and old["status"] != event["status"]:
                        raise VenueError("conflict")
            self.order_updates[key] = updated
        elif old and old != event:
            raise VenueError("conflict")
        if event["status"] == "unknown":
            self.complete = False
        self.events[key] = event

    async def _binance_events(self, symbol):
        # Open orders can predate the incremental history cursor.
        for row in _rows(await self.wire.request("open", {"symbol": symbol})):
            require(row["symbol"] == symbol)
            self._add(row, symbol, "spot", "order", pending=True)
        # Binance windows are limited to one day. Include recent orders
        # across the cursor for updates on previously resting orders.
        for start in range(self.start, self.end + 1, _DAY):
            end = min((start + _DAY) * 1000 - 1, self.end * 1000 + 999)
            fields = dict(symbol=symbol, limit="1000", endTime=str(end))
            orders = _rows(await self.wire.request("history", fields))
            if len(orders) >= 1000 and int(orders[0]["time"]) >= start * 1000:
                self.complete = False
            for row in orders:
                require(row["symbol"] == symbol)
                self._add(row, symbol, "spot", "order")
            fills = _rows(await self.wire.request("fills", {**fields, "startTime": str(start * 1000)}))
            if len(fills) >= 1000:
                self.complete = False
            for row in fills:
                require(row["symbol"] == symbol)
                self._add(row, symbol, "spot", "fill")

    async def binance(self):
        watch = self.wire.adapter.symbols
        symbols = {"symbols": json.dumps(watch, separators=(",", ":"))}
        info = await self.wire.request("instruments", symbols)
        for item in _rows(await self.wire.request("quotes", symbols)):
            base = item["symbol"][:-4]
            require(item["symbol"] in watch and base not in self.prices)
            self.prices[base] = _num(item["price"], positive=True)
        seen = set()
        for item in _rows(info["symbols"]):
            symbol = item["symbol"]
            require(symbol in watch and symbol not in seen)
            seen.add(symbol)
            rules = spot_rules(item, symbol, True, adapter=self.wire.adapter)
            if rules:
                self.instruments.append(dict(
                    **rules, product="spot", contract_size="1", mark_price=self.prices[symbol[:-4]],
                    leverage="1", margin_mode="cash", position_mode="net",
                ))
        require(seen == set(watch))
        await read_markets(*(self._binance_events(s) for s in watch))
        return _rows(self.account["balances"])

    async def _okx_events(self, symbol, product, inst):
        # The archive omits unfilled cancellations. The recent history feed
        # retains them for two hours, so read it even during a long catch-up.
        endpoints = ["open", "history", "recent", "fills"]
        if product == "swap":
            endpoints.append("bills")
        for action in endpoints:
            fields = dict(instType=product.upper(), instId=inst, limit="100")
            if action in ("fills", "bills"):
                fields.update(begin=str(self.start * 1000), end=str(self.end * 1000 + 999))
            elif action == "history":
                fields.update(end=str(self.end * 1000 + 999))
            cursor = "billId" if action in ("fills", "bills") else "ordId"
            for _ in range(5):
                rows = _rows(await self.wire.request(action, fields))
                for row in rows:
                    require(row["instId"] == inst and row["instType"] == product.upper())
                    if action == "bills" and row["subType"] not in ("173", "174"):
                        continue
                    kind = {"fills": "fill", "bills": "funding"}.get(action, "order")
                    self._add(row, symbol, product, kind, pending=action == "open" or (
                        action == "recent" and self.catchup and row.get("state") == "canceled"
                    ))
                if len(rows) < 100:
                    break
                if action == "history" and int(rows[-1]["cTime"]) < self.start * 1000:
                    break
                after = rows[-1][cursor]
                require(isinstance(after, str) and re.fullmatch(r"[0-9]{1,32}", after) and after != fields.get("after"))
                fields = {**fields, "after": after}
            else:
                self.complete = False

    async def _okx_market(self, symbol, product):
        swap = product == "swap"
        inst = okx_id(symbol) + ("-SWAP" if swap else "")
        params = {"instType": product.upper(), "instId": inst}
        spec = _one(await self.wire.request("instruments", params))
        size, rules = swap_rules(spec, symbol) if swap else (
            "1", spot_rules(spec, symbol, False, adapter=self.wire.adapter),
        )
        if rules:
            if swap:
                quote = _one(await self.wire.request("marks", params))
                mark = _num(quote["markPx"], positive=True)
            else:
                quote = _one(await self.wire.request("quotes", {"instId": inst}))
                mark = self.prices[symbol[:-4]] = _num(quote["last"], positive=True)
            require(quote["instId"] == inst)
            for mode in (("isolated", "cross") if swap else ("cash",)):
                if swap and (self.account.get("posMode") != "net_mode" or self.account.get("acctLv") != "2"):
                    continue
                if not swap and (self.account.get("acctLv") not in ("1", "2")
                                 or self.account.get("enableSpotBorrow") is not False):
                    continue
                lever = await leverage(self.wire, inst, mode) if swap else "1"
                if lever:
                    self.instruments.append(dict(
                        rules, contract_size=size, product=product, mark_price=mark,
                        leverage=lever, margin_mode=mode, position_mode="net",
                    ))
        await self._okx_events(symbol, product, inst)
        return size

    async def okx(self):
        swaps = self.account.get("acctLv") in ("2", "3", "4")
        require(swaps or self.account.get("acctLv") == "1", "unsupported")
        # Keep the related observations together, before any history pages.
        requested = int(time.time())
        balances = _one(await self.wire.request("account", {}))
        self.cash_through = int(time.time())
        positions = _rows(await self.wire.request("positions", {"instType": "SWAP"})) if swaps else []
        self._observation(requested, int(time.time()) if swaps else self.cash_through)
        await read_markets(*(self._okx_market(s, "spot") for s in self.wire.adapter.symbols))
        if swaps:
            contracts = {}
            if self.wire.adapter.swaps:
                sizes = await read_markets(*(self._okx_market(s, "swap") for s in SWAPS))
                contracts = {f"{okx_id(s)}-SWAP": (s, size) for s, size in zip(SWAPS, sizes, strict=True)}
            for row in positions:
                qty = Decimal(_num(row["pos"], signed=True))
                if not qty:
                    continue
                if row["instId"] not in contracts:
                    self.complete = False
                    continue
                symbol, size = contracts[row["instId"]]
                require(row["posSide"] in ("long", "short", "net") and row["mgnMode"] in ("isolated", "cross"))
                side = ("LONG" if qty > 0 else "SHORT") if row["posSide"] == "net" else row["posSide"].upper()
                mark = _num(row["markPx"], positive=True)
                self.positions.append(dict(
                    symbol=symbol, side=side, quantity=format(abs(qty), "f"), mark_price=mark,
                    notional=format(abs(qty) * Decimal(size) * Decimal(mark), "f"), leverage=_optional(row.get("lever")),
                    margin_mode=row["mgnMode"], liquidation_price=_optional(row.get("liqPx")),
                    margin_ratio=_optional(row.get("mgnRatio")),
                ))
        return _rows(balances["details"])

    async def run(self, history_symbols):
        # Removed markets stay read-only until every outstanding order is
        # settled. Never add them to quotes, tradable instruments or preflight.
        require(all(valid_spot_symbol(symbol) for symbol in history_symbols), "configuration")
        retired = sorted(set(history_symbols).difference(self.wire.adapter.symbols))
        binance = self.wire.binance
        rows = await self.binance() if binance else await self.okx()
        for start in range(0, len(retired), MAX_SPOT):
            await read_markets(*(
                self._binance_events(s) if binance else self._okx_events(s, "spot", okx_id(s))
                for s in retired[start:start + MAX_SPOT]
            ))
        balances = []
        for row in rows:
            asset = row["asset" if binance else "ccy"]
            if not isinstance(asset, str) or not _ASSET.fullmatch(asset):
                self.complete = False
                continue
            if binance:
                free = Decimal(_num(row["free"]))
                total = free + Decimal(_num(row["locked"]))
            else:
                # OKX equity includes unrealized PnL. Cap available cash at
                # equity and never count borrowing capacity as a free balance.
                total = Decimal(_num(row["eq"]))
                free = min(Decimal(_num(row["availBal"])), total)
            if total or (not binance and Decimal(_num(row["cashBal"]))):
                result = dict(asset=asset, free=format(free, "f"), locked=format(total - free, "f"),
                              total=format(total, "f"), price=self.prices.get(asset))
                if not binance:
                    result["cash"] = _num(row["cashBal"])
                balances.append(result)
        movements, covered = await read_movements(self.wire, self.start, self.end)
        self.complete &= covered
        snapshot = dict(balances=balances, instruments=self.instruments, positions=self.positions,
                        observed_from=self.observed_from, observed_at=self.observed_at,
                        movements=[m.model_dump() for m in movements],
                        events=list(self.events.values()), complete=self.complete and not self.catchup)
        if self.cash_through is not None:
            snapshot["cash_through"] = self.cash_through
        if self.complete and self.catchup:
            snapshot["history_through"] = self.end
        return snapshot


async def read_account(wire, account, since, *, history_symbols=(), balance_window=None):
    try:
        with localcontext() as ctx:
            ctx.prec = 72
            return await _Import(wire, account, since, balance_window).run(history_symbols)
    except VenueError:
        raise
    except Exception:
        pass
    raise VenueError("unavailable")
