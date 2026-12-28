"""Bounded research jobs and private reports. No route through the matching engine."""

import asyncio
import hashlib
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import ARRAY, BigInteger, Numeric, String, case, cast, column, func, literal, select

from ..errors import APIError
from ..persistence.models import User
from . import research
from .archive import Archive, DAY, EPOCH, History, fingerprint, period
from .catalogue import TIMEFRAMES
from .data_quality import recording_quality
from .jobs import BoundedJobs
from .ledger_facts import COPY_FILLS
from .models import Entry, ResearchReport, Trade
from .review import ledger_events


def _calculate(settings, series):
    try:
        return research.run(settings, series), None
    except APIError as exc:
        # APIError expects more than Exception.args when unpickled.
        return None, (exc.code, exc.message, exc.status_code)


def _metadata(report):
    return dict(id=str(report.id), created_at=report.created_at, source=report.source,
                settings=report.settings, version=report.version, fingerprint=report.fingerprint)


async def _existing(session, owner, request_id, settings):
    saved = await session.scalar(select(ResearchReport).where(
        ResearchReport.user_id == owner, ResearchReport.request_id == request_id))
    if saved and saved.settings != settings:
        raise APIError("idempotency_conflict", "Request ID already used with other settings", 409)
    if saved:
        return {**_metadata(saved), "result": saved.result}


async def _reference(session, owner, report_id):
    r = ResearchReport
    row = (await session.execute(select(
        r.settings, r.source, r.fingerprint, r.result["dataset"].label("dataset"),
    ).where(r.user_id == owner, r.id == report_id))).one_or_none()
    if not row:
        raise APIError("not_found", "Report not found", 404)
    return row


def _manifest(histories: list[History]) -> tuple[str, list[dict]]:
    dataset = []
    for history in histories:
        revisions = sorted({batch.revision for batch in history.origins.values()})
        # The same revisions can cover different bars. Tie every candle to its
        # acquisition batch and timestamp without changing the V2.6 fingerprint.
        provenance = hashlib.sha256()
        for bar in history.bars:
            batch = history.origins[bar.ts]
            provenance.update(f"{bar.ts}:{batch.revision}:{batch.recorded_at}\n".encode())
        dataset.append(dict(symbol=history.window.symbol, revision=max(revisions, default=0),
                            revisions=revisions, fingerprint=fingerprint([history]),
                            provenance_fingerprint=provenance.hexdigest()))
    checksum = dataset[0]["fingerprint"] if len(histories) == 1 else fingerprint(histories)
    return checksum, dataset


class Laboratory:
    def __init__(self, sessions, tape, telemetry=None, *, pool=None):
        self.sessions = sessions
        self.reads = BoundedJobs("archive", telemetry, pool=pool)
        # Inspecting local recording metadata must not compete with a long-running download
        # for the same owner's archive slot.
        self.recordings = BoundedJobs("recording_quality", telemetry, pool=pool, rate=2, burst=8)
        self.runs = BoundedJobs("research", telemetry, pool=pool)
        # Spawn avoids inheriting PostgreSQL sockets and the live market cache on Linux.
        self.workers = ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn"))
        self.archive = Archive(sessions, tape, self.workers)

    async def close(self):
        await asyncio.gather(self.reads.drain(), self.recordings.drain(), self.runs.drain())
        await asyncio.to_thread(self.workers.shutdown)

    async def export(self, symbol, timeframe, start, stop, cached_only=False):
        history = await self.archive.load(symbol, timeframe, start, stop, cached_only=cached_only)
        return await asyncio.to_thread(history.export)

    async def recording(self, owner, symbol, minutes, now, until):
        return await self.recordings.submit(owner, recording_quality, self.sessions, self.archive.tape,
                                            symbol, minutes, now, until)

    async def snapshot(self, settings, start, stop, reference):
        histories = []
        for symbol in settings["symbols"]:
            history = await self.archive.load(symbol, settings["timeframe"], start, stop,
                                              cached_only=reference is not None)
            if history.missing:
                raise APIError("feed_stale", "Incomplete market history. Review gaps in Data Center", 409)
            histories.append(history)
        checksum, dataset = await asyncio.to_thread(_manifest, histories)
        # Legacy snapshots have only the full content fingerprint. New reports
        # also pin the acquisition revisions covering each requested market.
        if reference is not None and (
            reference.source != histories[0].window.source or reference.fingerprint != checksum
            or (reference.dataset is not None and reference.dataset != dataset)
        ):
            raise APIError("feed_stale", "The archived data no longer matches the requested report", 409)
        return histories, checksum, dataset

    async def run(self, owner: UUID, request_id: UUID, now: int, settings: dict):
        async with self.sessions() as session:
            if saved := await _existing(session, owner, request_id, settings):
                return saved
            reference = None
            if prior := settings.get("replay_of"):
                reference = await _reference(session, owner, UUID(prior))
                # A chain of reproductions differs only in the immediate parent reference.
                if settings != dict(reference.settings, replay_of=prior):
                    raise APIError("invalid_strategy", "A reproduction must keep the original settings and execution costs")
        research.validate(settings)
        start, stop = period(date.fromisoformat(settings["start"]), date.fromisoformat(settings["end"]), now)
        histories, checksum, dataset = await self.snapshot(settings, start, stop, reference)
        series = {h.window.symbol: h.bars for h in histories}
        result, error = await asyncio.get_running_loop().run_in_executor(self.workers, _calculate, settings, series)
        if error:
            raise APIError(*error)
        result["dataset"] = dataset
        async with self.sessions.begin() as session:
            # Serialize version assignment even when a request was retried on a second worker.
            await session.execute(select(User.id).where(User.id == owner).with_for_update())
            if saved := await _existing(session, owner, request_id, settings):
                return saved
            last = await session.scalar(select(func.max(ResearchReport.version)).where(ResearchReport.user_id == owner))
            report = ResearchReport(id=uuid4(), user_id=owner, request_id=request_id, created_at=now,
                                    settings=settings, source=histories[0].window.source, version=(last or 0) + 1,
                                    fingerprint=checksum, result=result)
            session.add(report)
        return {**_metadata(report), "result": result}


async def summaries(exchange, before: int | None):
    r = ResearchReport
    query = select(r.id, r.created_at, r.source, r.settings, r.version, r.fingerprint,
                   r.result["stats"].label("stats")).where(r.user_id == exchange.user_id)
    if before:
        query = query.where(r.version < before)
    rows = await exchange.session.execute(query.order_by(r.version.desc()).limit(50))
    return {"items": [{**_metadata(row), "stats": row.stats} for row in rows]}


async def get_report(exchange, report_id, *, details=True):
    r = ResearchReport
    columns = [r.id, r.created_at, r.source, r.settings, r.version, r.fingerprint]
    if details:
        columns.append(r.result)
    row = (await exchange.session.execute(select(*columns).where(
        r.user_id == exchange.user_id, r.id == report_id))).one_or_none()
    if row is None:
        raise APIError("not_found", "Report not found", 404)
    return {**_metadata(row), **({"result": row.result} if details else {})}


def _open_prices(histories: list[History]):
    # Use only the validated input. Rejoining the mutable archive after the
    # checksum would introduce a race with a restore. Three typed arrays keep
    # PostgreSQL parameter count constant even for four 10,000-bar markets.
    symbols, timestamps, opens = [], [], []
    for history in histories:
        symbols.extend([history.window.symbol] * len(history.bars))
        timestamps.extend(bar.ts for bar in history.bars)
        opens.extend(bar.open for bar in history.bars)
    return func.unnest(
        literal(symbols, type_=ARRAY(String)), literal(timestamps, type_=ARRAY(BigInteger)),
        literal(opens, type_=ARRAY(Numeric)),
    ).table_valued(column("symbol", String), column("ts", BigInteger), column("price", Numeric)).render_derived()


async def deviation(exchange, report_id, lab: Laboratory):
    """All own spot executions in the study period, vs. their archived candle opens."""
    report = await _reference(exchange.session, exchange.user_id, report_id)
    await exchange.session.rollback()
    settings = report.settings
    start = (date.fromisoformat(settings["start"]) - EPOCH).days * DAY
    stop = ((date.fromisoformat(settings["end"]) - EPOCH).days + 1) * DAY
    symbol = func.coalesce(Trade.symbol, Entry.detail["symbol"].astext)
    price = cast(Entry.detail["price"].astext, Numeric)
    buy = Entry.kind.in_(("BUY", "COPY_BUY"))
    step = TIMEFRAMES[settings["timeframe"]]
    histories, _, _ = await lab.reads.submit(exchange.user_id, lab.snapshot, settings, start, stop, report)
    c = _open_prices(histories)
    expected = c.c.price
    cost = (price / expected - 1) * case((buy, 10000), else_=-10000)
    q = ledger_events(
        exchange, symbol.label("symbol"), case((buy, "BUY"), else_="SELL").label("side"),
        Entry.occurred_at.label("time"), price.label("price"), expected.label("expected"), cost.label("bps"),
        func.count().over().label("fills"), func.count(cost).over().label("matched"), func.avg(cost).over().label("mean"),
        symbol=None, product=None, source=None,
    ).outerjoin(c, (c.c.symbol == symbol) & (c.c.ts == Entry.occurred_at - Entry.occurred_at % step)).where(
        Entry.kind.in_(("BUY", "SELL", *COPY_FILLS)), symbol.in_(settings["symbols"]),
        Entry.occurred_at >= start, Entry.occurred_at < stop, price.is_not(None),
    ).order_by(Entry.occurred_at.desc(), Entry.sequence.desc()).limit(200)
    rows = (await exchange.session.execute(q)).all()
    return dict(fills=rows[0].fills if rows else 0, matched=rows[0].matched if rows else 0,
                mean_bps=float(rows[0].mean) if rows and rows[0].mean is not None else None,
                rows=[dict(symbol=r.symbol, side=r.side, time=r.time, price=float(r.price),
                           expected=float(r.expected) if r.expected is not None else None,
                           bps=float(r.bps) if r.bps is not None else None) for r in rows])
