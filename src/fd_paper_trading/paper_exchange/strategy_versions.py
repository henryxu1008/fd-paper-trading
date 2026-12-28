"""Version changes use the same owner -> wallet lock order as live grants and the sweeper."""
from uuid import UUID, uuid4

from sqlalchemy import select, tuple_

from ..errors import APIError
from . import plan_diagnostics, strategies, strategy_attribution, strategy_decisions as decisions
from .order_receipts import TERMINAL
from .leaders import STEP, completed_bars
from .models import ARCHIVED_STRATEGY, CopyPlan, Wallet
from .quant_models import Decision, Version, VersionAction
from .venue_models import Plan, VenueOrder, audit

MAX_VERSIONS = 50
ARCHIVE_PAGE = 25


def check(ok, detail="Review the current strategy version again"):
    if not ok:
        raise APIError("strategy_version", detail, 409)


async def _plan(exchange, pid):
    row = await exchange.session.scalar(select(CopyPlan).where(
        CopyPlan.user_id == exchange.user_id, CopyPlan.id == pid,
    ).execution_options(populate_existing=True))
    if not row or strategies.origin(row) != "strategy" or "params" not in row.spec:
        raise APIError("not_found", "Unknown personal strategy", 404)
    return row


async def archive(exchange, before: UUID | None = None):
    """List only the owner's stopped templates, independently of active wallet holdings."""
    p = CopyPlan
    scope = (p.user_id == exchange.user_id, ARCHIVED_STRATEGY)
    query = select(p.id, p.symbol, p.started_at, p.spec["template"].astext.label("template"),
                   p.spec["version"].as_integer().label("version")).where(*scope)
    if before is not None:
        stamp = await exchange.session.scalar(select(p.started_at).where(*scope, p.id == before))
        if stamp is None:
            raise APIError("not_found", "Unknown archived strategy", 404)
        query = query.where(tuple_(p.started_at, p.id) < (stamp, before))
    rows = (await exchange.session.execute(query.order_by(
        p.started_at.desc(), p.id.desc(),
    ).limit(ARCHIVE_PAGE + 1))).all()
    return dict(items=[dict(id=r.id, symbol=r.symbol, template=r.template, version=r.version or 1,
                            started_at=r.started_at) for r in rows[:ARCHIVE_PAGE]],
                before=rows[ARCHIVE_PAGE - 1].id if len(rows) > ARCHIVE_PAGE else None)


async def _versions(db, plan):
    rows = list(await db.scalars(select(Version).where(Version.plan_id == plan.id).order_by(Version.number)))
    if not rows:
        # Legacy V5.5 plans are read as v1. Materialize the original before
        # any change. GET never alters a plan or its journal.
        check(plan.spec.get("version", 1) == 1)
        rows.append(decisions.version(plan, plan.started_at))
    return rows


def _active_shadow(plan):
    # Older stopped plans may still contain the last trial balances.
    return None if plan.status in ("EXITING", "STOPPED") else plan.spec.get("shadow")


def _review(plan, versions):
    shadow = _active_shadow(plan)
    return decisions.fingerprint([str(plan.id), str(decisions.release(plan)), plan.status,
                                  plan.publication.id if plan.publication else None,
                                  shadow["program"]["release"] if shadow else None,
                                  [v.digest for v in versions]])


async def _released(db, pid):
    active = await db.scalars(select(VersionAction.result["version"].as_integer()).where(
        VersionAction.plan_id == pid, VersionAction.kind.in_(("promote", "rollback")),
    ).distinct())
    return {1, *active}


async def _save(exchange, plan, versions, command, now, end):
    check(len(versions) < MAX_VERSIONS, "Version capacity reached")
    spec = strategies.validate(dict(command, symbol=plan.symbol, budget=plan.budget))
    bars = await completed_bars(exchange.tape, spec, end)
    if not bars:
        raise APIError("feed_stale", "Waiting for completed candles", 409)
    strategies.check_size(spec, bars[-1].close, plan.budget)
    row = decisions.version(plan, now, versions[-1].number + 1, dict(template=spec.template, params=spec.params))
    check(all(row.digest != v.digest for v in versions), "Identical strategy version already exists")
    exchange.session.add(row)
    return row.number


async def _release(db, plan, target, operation, end):
    check(not plan.publication, "Withdraw the public listing before changing its signals")
    check(target.number != plan.spec.get("version", 1))
    check((operation == "rollback") == (target.number in await _released(db, plan.id)))
    plans = list(await db.scalars(select(Plan).where(
        Plan.owner == plan.user_id, Plan.source_id == plan.id,
    )))
    if plans:
        pending = await db.scalar(select(VenueOrder.request_id).where(
            VenueOrder.owner == plan.user_id, VenueOrder.plan_id.in_([p.id for p in plans]),
            VenueOrder.status.not_in(TERMINAL),
        ).limit(1))
        check(not pending, "Resolve all outstanding strategy orders first")
    for grant in plans:
        if grant.status == "active":
            grant.status = "paused"
            audit(db, grant, "strategy_" + operation, grant.id)
    # Preserve the real sleeve, protections and entry history. Drop the
    # previous last_buy, shadow balances and permission generation, even on rollback.
    plan.spec = dict(origin="strategy", version=target.number, release=str(uuid4()),
                     template=target.definition["template"], params=target.definition["params"])
    plan.last_bar, plan.reason = max(plan.last_bar, end), None


async def change(exchange, pid, operation, payload):
    db, uid = exchange.session, exchange.user_id
    command = payload.model_dump(mode="json", exclude={"request_id", "current_password"})
    previous = await db.get(VersionAction, (uid, payload.request_id))
    if previous:
        check(previous.plan_id == pid and previous.kind == operation and previous.command == command)
        return dict(previous.result, replayed=True)
    # The interactive dependency has already locked the owner. No network
    # lookup, trading API or wallet mutation is performed by a version command.
    wallet = await db.get(Wallet, uid, with_for_update=True, populate_existing=True)
    plan = await _plan(exchange, pid)
    check(wallet and plan.status in ("RUNNING", "PAUSED"))
    versions = await _versions(db, plan)
    check(payload.review_id == _review(plan, versions))
    current = plan.spec.get("version", 1)
    check(any(v.number == current and decisions.fingerprint(decisions.definition(plan)) == v.digest for v in versions))
    db.add(versions[0])
    now = exchange.clock()
    now -= now % exchange.tape.tick
    end = now - now % STEP
    if operation == "save":
        number = await _save(exchange, plan, versions, command, now, end)
    else:
        number = payload.version
        target = next((v for v in versions if v.number == number), None)
        check(target and target.digest == decisions.fingerprint(target.definition)
              and target.definition["engine"] == decisions.ENGINE)
        shadow = _active_shadow(plan)
        if operation == "shadow":
            check(not shadow and number != current and plan.status == "RUNNING")
            program = dict(template=target.definition["template"], params=target.definition["params"],
                           version=number, release=str(uuid4()))
            plan.spec = dict(plan.spec, shadow=dict(program=program, last_bar=0, **decisions.balances(plan)))
            frame = exchange.frame(plan.symbol, now).require(now)
            await decisions.advance_shadow(exchange, wallet, plan, end, frame, now=now, starting=True)
        elif operation == "stop":
            check(shadow and shadow["program"]["version"] == number)
            plan_diagnostics.note(plan, now, "stopped", "SHADOW_STOPPED", shadow=True)
            decisions.end_shadow(plan)
        elif operation in ("promote", "rollback"):
            await _release(db, plan, target, operation, end)
            plan_diagnostics.note(plan, now, "paused" if plan.status == "PAUSED" else "started", operation.upper())
        else:
            raise APIError("invalid_action", "Unknown strategy operation")
    result = dict(version=number, release=str(decisions.release(plan)), previous=current)
    db.add(VersionAction(owner=uid, request_id=payload.request_id, plan_id=pid, kind=operation,
                         command=command, at=now, result=result))
    await db.commit()
    return dict(result, replayed=False)


async def performance(exchange, pid, before=None, as_of=None):
    plan = await _plan(exchange, pid)
    return await strategy_attribution.performance(exchange.session, plan, before, as_of)


async def history(exchange, pid, before=None):
    db = exchange.session
    plan = await _plan(exchange, pid)
    versions = await _versions(db, plan)
    released = await _released(db, pid)
    shadow = _active_shadow(plan)
    live = []
    for v in versions:
        live.append(dict(version=v.number, digest=v.digest, created_at=v.created_at, released=v.number in released,
                         **v.definition))
    changes = await db.scalars(select(VersionAction).where(
        VersionAction.plan_id == pid, VersionAction.owner == plan.user_id,
    ).order_by(VersionAction.at.desc(), VersionAction.request_id).limit(20))
    records = [dict(kind=x.kind, version=x.result["version"], previous=x.result["previous"], at=x.at) for x in changes]
    page = await strategy_attribution.observations(db, plan, before)
    return dict(plan_id=pid, current=plan.spec.get("version", 1), release=decisions.release(plan), versions=live,
                diagnostics=plan_diagnostics.history(plan),
                status=plan.status, published=bool(plan.publication), changes=records, review_id=_review(plan, versions),
                shadow=dict(version=shadow["program"]["version"], cash=shadow["cash"], quantity=shadow["quantity"],
                            selling=shadow.get("selling", False), last_bar=shadow["last_bar"],
                            missed_at=shadow.get("missed_at")) if shadow else None, **page)


async def replay(exchange, pid, release: UUID, bar_end: int, workshop):
    await _plan(exchange, pid)
    row = await exchange.session.get(Decision, (pid, release, bar_end))
    if not row:
        raise APIError("not_found", "Unknown observation", 404)
    args = row.inputs, row.result, row.digest
    await exchange.session.rollback()
    return await workshop.previews.submit(exchange.user_id, decisions.replay, *args)
