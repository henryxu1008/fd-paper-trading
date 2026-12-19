"""Bounded, overlapping imports in UTC. New instruments require unambiguous venue terms."""

import asyncio
import re
import time
from decimal import Decimal, localcontext

from .order_wire import _BINANCE_STATES, _OKX_STATES, _SYMBOLS
from .venue_client_transport import VenueError, require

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
    if product == "spot" and kind == "fill":
        # Trade IDs, bill IDs and client IDs are not venue order IDs. Never
        # infer a link when the venue omits its assigned order identifier.
        order_id = row.get("orderId" if binance else "ordId")
        if type(order_id) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,31}", str(order_id)):
            event["order_id"] = str(order_id)
    return event


class _Import:
    def __init__(self, wire, account, since):
        self.wire, self.account = wire, account
        now = int(time.time())
        require(type(since) is int and 0 <= since <= now)
        start = since or now - _DAY + 1
        # One sync covers at most seven days. Never silently skip a gap
        # outside the OKX three-month history or cross a truncated page.
        self.start = max(start, now - 89 * _DAY)
        self.complete = self.start == start
        self.end = min(now, self.start + 7 * _DAY - 1)
        self.catchup = self.end < now
        self.instruments = []
        self.positions = []
        self.prices = {"USDT": "1"}
        self.events = {}
        self.order_updates = {}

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
            end = min((start + _DAY) * 1000 - 1, self.end * 1000)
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
        symbols = {"symbols": '["BTCUSDT","ETHUSDT"]'}
        info = await self.wire.request("instruments", symbols)
        for item in _rows(await self.wire.request("quotes", symbols)):
            require(item["symbol"] in _SYMBOLS)
            self.prices[item["symbol"][:-4]] = _num(item["price"], positive=True)
        for item in _rows(info["symbols"]):
            symbol = item["symbol"]
            require(symbol in _SYMBOLS and item["quoteAsset"] == "USDT" and item["baseAsset"] == symbol[:-4])
            if item["status"] != "TRADING" or "LIMIT" not in item["orderTypes"] or item["isSpotTradingAllowed"] is not True:
                continue
            filters = {f["filterType"]: f for f in _rows(item["filters"])}
            lot = filters["LOT_SIZE"]
            minimum = filters.get("NOTIONAL") or filters["MIN_NOTIONAL"]
            self.instruments.append(dict(
                symbol=symbol, product="spot", tick=_num(filters["PRICE_FILTER"]["tickSize"], positive=True),
                step=_num(lot["stepSize"], positive=True), minimum=_num(lot["minQty"], positive=True),
                min_notional=_num(minimum["minNotional"], positive=True), contract_size="1",
                mark_price=self.prices[symbol[:-4]], leverage="1", margin_mode="cash", position_mode="net",
            ))
        await asyncio.gather(*(self._binance_events(s) for s in _SYMBOLS))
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
                fields.update(begin=str(self.start * 1000), end=str(self.end * 1000))
            elif action == "history":
                fields.update(end=str(self.end * 1000))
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
        inst = _SYMBOLS[symbol] + ("-SWAP" if swap else "")
        params = {"instType": product.upper(), "instId": inst}
        spec = _one(await self.wire.request("instruments", params))
        require(spec["instId"] == inst and spec["instType"] == product.upper())
        if swap:
            require(spec["ctType"] == "linear" and spec["settleCcy"] == "USDT" and spec["ctValCcy"] == symbol[:-4])
            size = _num(spec["ctVal"], positive=True)
            require(Decimal(_num(spec.get("ctMult") or "1")) == 1)
            quote = _one(await self.wire.request("marks", params))
            mark = _num(quote["markPx"], positive=True)
        else:
            require(spec["baseCcy"] == symbol[:-4] and spec["quoteCcy"] == "USDT")
            size = "1"
            quote = _one(await self.wire.request("quotes", {"instId": inst}))
            mark = self.prices[symbol[:-4]] = _num(quote["last"], positive=True)
        require(quote["instId"] == inst)
        if spec["state"] == "live":
            for mode in (("isolated", "cross") if swap else ("cash",)):
                if swap and (self.account.get("posMode") != "net_mode" or self.account.get("acctLv") != "2"):
                    continue
                if not swap and (self.account.get("acctLv") not in ("1", "2")
                                 or self.account.get("enableSpotBorrow") is not False):
                    continue
                lever = await leverage(self.wire, inst, mode) if swap else "1"
                if lever:
                    self.instruments.append(dict(
                        symbol=symbol, product=product, tick=_num(spec["tickSz"], positive=True),
                        step=_num(spec["lotSz"], positive=True), minimum=_num(spec["minSz"], positive=True),
                        min_notional="0", contract_size=size, mark_price=mark, leverage=lever, margin_mode=mode,
                        position_mode="net",
                    ))
        await self._okx_events(symbol, product, inst)
        return size

    async def okx(self):
        balances = _one(await self.wire.request("account", {}))
        swaps = self.account.get("acctLv") in ("2", "3", "4")
        require(swaps or self.account.get("acctLv") == "1", "unsupported")
        await asyncio.gather(*(self._okx_market(s, "spot") for s in _SYMBOLS))
        if swaps:
            sizes = await asyncio.gather(*(self._okx_market(s, "swap") for s in _SYMBOLS))
            contracts = {f"{inst}-SWAP": (s, size) for (s, inst), size in zip(_SYMBOLS.items(), sizes)}
            for row in _rows(await self.wire.request("positions", {"instType": "SWAP"})):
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

    async def run(self):
        binance = self.wire.binance
        rows = await self.binance() if binance else await self.okx()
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
            if total:
                result = dict(asset=asset, free=format(free, "f"), locked=format(total - free, "f"),
                              total=format(total, "f"), price=self.prices.get(asset))
                if not binance:
                    result["cash"] = _num(row["cashBal"])
                balances.append(result)
        snapshot = dict(balances=balances, instruments=self.instruments, positions=self.positions,
                        events=list(self.events.values()), complete=self.complete and not self.catchup)
        if self.complete and self.catchup:
            snapshot["history_through"] = self.end
        return snapshot


async def read_account(wire, account, since):
    try:
        with localcontext() as ctx:
            ctx.prec = 72
            return await _Import(wire, account, since).run()
    except VenueError:
        raise
    except Exception:
        pass
    raise VenueError("unavailable")
