"""Follow individual paper fills without entering the source wallet transaction.

Order a bounded batch by committed journal sequence. New risk has a time and
price limit. Exits can outlive their signal and never depend on a new opener.
"""
from decimal import ROUND_DOWN, Decimal

from ..errors import APIError
from . import copy_contracts as contracts, fill_channels as channels, risk
from .catalogue import PAIRS, QUANTITY_STEP
from .matching import arrival, buy_size, fill_facts, quote_depth, settle_spot, walk
from .rules import ZERO, cash, number
from .tape import session_open


def enabled(p):
    return (p.spec or {}).get("mode") == "fills"


def summary(p, frame):
    return {"channel": {
        "product": p.spec["product"], "leverage": p.spec["leverage"],
        "slippage_pct": p.spec["slippage_pct"], "last_signal": p.spec.get("last_signal"),
        "closing": bool(p.spec.get("pending")), "positions": contracts.summary(p, frame.mark),
    }}


async def resume(copier, p):
    db = copier.exchange.session
    channel, through = await channels.source(db, p.leader)
    if not channel:
        raise APIError("trader_unavailable", "Channel withdrawn", 409)
    # Drain reductions even across a pause. Never copy an opening accumulated
    # while paused, including a burst which exceeds one worker batch.
    p.spec = dict(p.spec, skip_through=through)
    p.status, p.reason = "RUNNING", None
    return copier.record(p, "COPY_RESUME")


def fraction(size, total, held):
    if not total or size >= total:
        return held
    return (held * size / total).quantize(QUANTITY_STEP, rounding=ROUND_DOWN)


class Follower:
    def __init__(self, copier, plan):
        self.writer = copier
        self.exchange = copier.exchange
        self.wallet = copier.wallet
        self.p = plan
        self.now = copier.now
        self.frame = self.exchange.frame(plan.symbol, self.now)
        self.pair = PAIRS[plan.symbol]
        self.futures = plan.spec["product"] == "futures"

    def note(self, status, reason, **facts):
        self.writer.note(self.p, status, reason, frame=self.frame, **facts)

    def skip(self, reason):
        self.p.reason = reason
        row = self.writer.record(self.p, "COPY_SKIP")
        self.note("blocked", reason, sequence=row.sequence)

    def post(self, kind, result, change, fee, realized, side, remaining=ZERO, **facts):
        p = self.p
        p.cash += change
        p.fees += fee
        p.fills += 1
        action = side
        if kind == "COPY_CLOSE":
            action = "SELL" if side == "LONG" else "BUY"
        row = self.writer.record(
            p, kind, fee=fee, side=side, realized_pnl=number(realized), copy_change=number(change),
            remaining=number(remaining), sample=self.frame.at, **arrival(self.frame, action), **fill_facts(result), **facts,
        )
        self.note("partial" if remaining else "filled", p.reason, sequence=row.sequence,
                  quantity=number(result.filled_quantity), cash_change=number(change), fee=number(fee),
                  side="BUY" if action in ("LONG", "BUY") else "SELL")

    def open(self, signal):
        p, frame = self.p, self.frame
        if self.now - signal.at > channels.MAX_AGE or signal.at < p.started_at:
            return self.skip("SIGNAL_EXPIRED")
        if not session_open(self.exchange.tape, self.pair, self.now):
            return self.skip("MARKET_CLOSED")
        cap = min(p.cash, p.fixed)
        if cap < 1:
            return self.skip("TOO_SMALL")
        buy = signal.side != "SHORT"
        slip = Decimal(p.spec["slippage_pct"]) / 100
        limit = Decimal(signal.price) * (1 + slip if buy else 1 - slip)
        if (frame.quote.ask > limit if buy else frame.quote.bid < limit):
            return self.skip("SLIPPAGE_LIMIT")
        rate = self.pair.quote_per_usdt
        if self.futures:
            leverage = p.spec["leverage"]
            lots = p.spec["contracts"]
            if len(lots) >= channels.MAX_POSITIONS:
                return self.skip("POSITION_LIMIT")
            # Limit adverse execution. A favorable higher bid also needs a
            # larger initial margin, so size shorts against the best bid.
            size = contracts.sized(p.symbol, cap, leverage, limit if buy else frame.quote.bid)
        else:
            size = buy_size(self.wallet, frame, cap, rate)
        if not size:
            return self.skip("NO_DEPTH")
        result, depth = quote_depth(self.wallet, frame, buy, size, limit)
        filled, px = result.filled_quantity, result.avg_fill_price
        if not filled:
            return self.skip("NO_DEPTH")
        if self.futures:
            if px * filled / rate < 1:
                return self.skip("TOO_SMALL")
            lot, margin, fee = contracts.opened(p.symbol, signal.side, leverage, filled, px, frame.at)
            exposure = sum((risk.exposure(contracts.position(p.symbol, item)) for item in lots.values()), ZERO)
            if margin + fee > cap or exposure + px * filled / rate > 50000:
                return self.skip("POSITION_LIMIT")
            slot = str(p.fills + 1)
            links = {**p.spec["links"], str(signal.key): dict(slot=slot, size=signal.size)}
            lots = {**lots, slot: lot}
            p.spec = dict(p.spec, contracts=lots, links=links)
            contracts.update(p, lots)
            change = -margin - fee
            extra = dict(slot=slot, leverage=leverage, collateral=number(margin))
        else:
            change, fee, _ = settle_spot(p, self.pair, "BUY", fill_facts(result))
            total = Decimal(p.spec.get("source_size", "0")) + Decimal(signal.size)
            p.spec = dict(p.spec, source_size=number(total))
            extra = {}
        if -change > cap:
            raise ValueError("Copy budget exceeded")
        self.wallet.liquidity = depth
        self.post("COPY_OPEN" if self.futures else "COPY_BUY", result, change, fee, None, signal.side,
                  remaining=size - filled, signal_price=signal.price, **extra)

    def reduce(self, slot, requested):
        """Return an unfilled reduction to be retried at a later executable book."""
        p = self.p
        lot = p.spec["contracts"][slot] if self.futures else None
        side = lot["side"] if lot else "SELL"
        result = walk(self.wallet, self.frame, side == "SHORT", requested)
        size = result.filled_quantity
        if not size:
            self.note("waiting", "NO_DEPTH")
            return requested
        extra = {}
        if lot:
            remaining, result_cash = contracts.reduced(p.symbol, lot, size, result.avg_fill_price)
            change, fee, realized = result_cash.payout, result_cash.fee, result_cash.realized
            lots = {**p.spec["contracts"], slot: remaining}
            if not remaining:
                del lots[slot]
            p.spec = dict(p.spec, contracts=lots)
            contracts.update(p, lots)
            p.realized_pnl += realized
            extra = dict(slot=slot, leverage=lot["leverage"], entry_price=lot["entry_price"],
                         collateral=number(result_cash.margin), funding=number(result_cash.funding))
        else:
            change, fee, realized = settle_spot(p, self.pair, "SELL", fill_facts(result))
        self.post("COPY_CLOSE" if lot else "COPY_SELL", result, change, fee, realized, side,
                  remaining=requested - size, **extra)
        return requested - size

    def close_signal(self, signal):
        p = self.p
        size = Decimal(signal.size)
        slot = None
        if self.futures:
            key = str(signal.key)
            link = p.spec["links"].get(key)
            if not link:
                return  # The position predates subscription or its opening was skipped.
            slot = link["slot"]
            held = Decimal(p.spec["contracts"][slot]["quantity"])
            remaining = Decimal(link["size"])
            links = {**p.spec["links"]}
            if size >= remaining:
                del links[key]
            else:
                links[key] = dict(link, size=number(remaining - size))
            p.spec = dict(p.spec, links=links)
        else:
            if not p.quantity:
                return
            held = p.quantity
            remaining = Decimal(p.spec["source_size"])
            p.spec = dict(p.spec, source_size=number(max(ZERO, remaining - size)))
        target = fraction(size, remaining, held)
        if target:
            self.retry(slot, target)

    def retry(self, slot, size):
        due = self.reduce(slot, size)
        self.p.spec = dict(self.p.spec, pending=dict(slot=slot, size=number(due)) if due else None)

    def exit(self):
        p = self.p
        if self.futures:
            for key, lot in sorted(p.spec["contracts"].items(), key=lambda pair: int(pair[0])):
                self.reduce(key, Decimal(lot["quantity"]))
        elif p.quantity:
            self.reduce(None, p.quantity)
        if not p.quantity:
            p.spec = dict(p.spec, links={}, pending=None, source_size="0")
            return self.writer.finish(p)

    def stop(self, reason):
        p = self.p
        p.status, p.reason = "EXITING", reason
        p.spec = dict(p.spec, links={}, pending=None, source_size="0")
        if not p.quantity:
            return self.writer.finish(p)
        entry = self.writer.record(p, "COPY_EXIT")
        if self.writer.executable(p.symbol, self.frame):
            self.exit()
        else:
            self.note("waiting", "FEED_STALE")
        return entry

    def protection(self):
        p, frame = self.p, self.frame
        if self.futures:
            for slot, lot in p.spec["contracts"].items():
                if risk.isolated_breach(contracts.position(p.symbol, lot), frame.mark):
                    return "LIQUIDATED"
                if frame.at >= lot["next_funding"]:
                    # Like other funded plans, use only observed executable
                    # frames. No invented charges for missed market intervals.
                    rate = risk.funding_rate(frame.book)
                    lot, change = contracts.funded(p.symbol, lot, frame.mark, rate, frame.at)
                    lots = {**p.spec["contracts"], slot: lot}
                    p.spec = dict(p.spec, contracts=lots)
                    contracts.update(p, lots)
                    self.writer.record(p, "COPY_FUNDING", slot=slot, side=lot["side"], funding=number(change),
                                       funding_rate=number(rate), price=number(frame.mark), sample=frame.at)
                    if risk.isolated_breach(contracts.position(p.symbol, lot), frame.mark):
                        return "LIQUIDATED"
            value = contracts.value(p, frame.mark)
        else:
            value = p.cash + cash(frame.mark * p.quantity / self.pair.quote_per_usdt)
        if (value - p.budget) * 100 <= -p.stop_pct * p.budget:
            return "STOP_LOSS"
        return None

    async def advance(self):
        p = self.p
        if p.status == "EXITING":
            if self.writer.executable(p.symbol, self.frame):
                self.exit()
            else:
                self.note("waiting", "FEED_STALE")
            return
        db = self.exchange.session
        channel, through = await channels.source(db, p.leader)
        if not channel:
            self.stop("SOURCE_ENDED")
            return
        cursor = p.spec["cursor"]
        batch = await channels.read_batch(db, channel, cursor, through) if through > cursor else []
        # All reads have completed. Revalidate immediately before any
        # synchronous book changes, including risk exits on a paused plan.
        if not self.writer.executable(p.symbol, self.frame):
            return self.note("waiting", "FEED_STALE")
        if reason := self.protection():
            return self.stop(reason)
        if pending := p.spec.get("pending"):
            self.retry(pending["slot"], Decimal(pending["size"]))
            if p.spec.get("pending"):
                return
        if (not batch and through != cursor) or cursor < channel.after_sequence:
            return self.note("waiting", "SEQUENCE_GAP")
        for event in batch:
            if event.sequence != cursor + 1:
                return self.note("waiting", "SEQUENCE_GAP")
            if event.kind:
                if event.at > min(self.now, self.frame.at):
                    return self.note("waiting", "WAIT_FILL")
                p.reason = "SIGNAL"
                p.last_bar = event.at
                p.spec = dict(p.spec, last_signal=event.at)
                if event.kind in ("BUY", "OPEN"):
                    if p.status == "PAUSED" or event.sequence <= p.spec.get("skip_through", 0):
                        self.skip("PAUSED")
                    else:
                        self.open(event)
                else:
                    self.close_signal(event)
            cursor = event.sequence
            p.spec = dict(p.spec, cursor=cursor)
            if event.kind:
                if reason := self.protection():
                    return self.stop(reason)
                if p.spec.get("pending"):
                    return
        if not batch and not p.spec.get("last_signal") and p.status == "RUNNING":
            self.note("waiting", "WAIT_FILL")
