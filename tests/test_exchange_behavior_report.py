"""Business reports reconcile with committed local records and checked exports."""
import csv
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO
from uuid import UUID

from sqlalchemy import select, update

from fd_paper_trading.paper_exchange.access import AdminAudit, SecurityEvent
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.ledger_facts import FILLS
from fd_paper_trading.paper_exchange.models import Entry
from fd_paper_trading.persistence.models import User
from test_exchange_advanced import cancel
from test_exchange_governance import CONTENT, REPORT, administrator, delegate, item, read, write
from test_exchange_risk import Samples
from test_exchange_strategies import dca
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


def pinned(report, *, days=7):
    return f"{REPORT}.csv?days={days}&as_of={report['as_of']}&snapshot={report['snapshot']}"


async def test_distinct_behavior_and_first_vs_returning_reconcile_across_utc_days(venue):
    v = venue
    admin = await administrator(v)
    visitor = await user(v.client)
    visitor_id = UUID((await wallet(v, visitor))["user"]["id"])
    only_login = UUID((await wallet(v, await user(v.client)))["user"]["id"])
    # Security events and creation times use wall-clock time, independent of
    # the synthetic exchange clock. Fix them explicitly in this disposable DB.
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(SecurityEvent).values(time=NOW))
        await db.execute(update(User).values(created_at=datetime.fromtimestamp(NOW, UTC)))
        await db.execute(update(User).where(User.id == only_login).values(
            created_at=datetime.fromtimestamp(NOW + 7 * DAY, UTC).replace(microsecond=999999)))
        for uid, offset in ((visitor_id, 6), (visitor_id, 6), (only_login, 7), (only_login, 8)):
            db.add(SecurityEvent(user_id=uid, action="login", time=NOW + offset * DAY, device="private"))
        db.add(SecurityEvent(user_id=visitor_id, action="logout", time=NOW + 7 * DAY, device="private"))
    await submit(v, order())  # Before the seven-day window.
    v.clock.advance(6 * DAY)
    await submit(v, order(quoted_at=v.clock.now), auth=visitor)
    for interval in (2, 3):
        await command(v, "/strategies", auth=visitor, **dca(interval, quoted_at=v.clock.now))
    v.clock.advance(DAY)
    accepted = order(quoted_at=v.clock.now)
    await submit(v, accepted)
    assert (await submit(v, accepted))["replayed"]
    await submit(v, order(quoted_at=v.clock.now), auth=visitor)
    for _ in range(2):
        activity = await write(v, admin, CONTENT, **item(start=v.clock.now, end=v.clock.now + 99))
        await write(v, visitor, f"/community/activities/{activity['id']}/join", revision=1)
    report = await read(v, admin, REPORT + "?days=7")
    assert str(visitor_id) not in str(report) and "private" not in str(report)
    yesterday, today = report["daily"][-2:]
    assert all(not day["active"] and not day["fills_by_kind"] for day in report["daily"][:-2])
    assert yesterday["active"] == yesterday["first_traders"] == yesterday["traders"] == yesterday["logins"] == 1
    assert (yesterday["strategy_users"], yesterday["strategy_starts"]) == (1, 2)
    assert (today["active"], today["logins"], today["registrations"]) == (3, 1, 1)
    assert today["first_traders"] == 0 and today["returning_traders"] == 2
    totals = report["totals"]
    assert totals["first_traders"] == totals["returning_traders"] == totals["participants"] == 1
    assert totals["logins"] == totals["traders"] == 2
    assert totals["orders"] == totals["filled_orders"] == totals["fills"] == totals["active"] == 3
    assert totals["strategy_users"] == 1 and totals["strategy_starts"] == 2
    assert totals["registrations"] == 1
    assert totals["first_traders"] + totals["returning_traders"] == totals["traders"]


async def test_placed_cohort_counts_partial_children_once_and_never_credits_future_fills(venue):
    v = venue
    admin = await administrator(v)
    # Keep wall-clock sign-ins outside both days. A previously placed
    # order's automatic execution does not imply an active visitor today.
    async with v.app.state.db.session_factory.begin() as db:
        await db.execute(update(SecurityEvent).values(time=NOW - 30 * DAY))
    tape = Samples(v)
    tape.publish(0, 110)
    first = await submit(v, order(limit_price="100", quantity="3", display_quantity="1"))
    before = await read(v, admin, REPORT + "?days=7")
    assert before["totals"]["orders"] == 1 and not before["totals"]["filled_orders"]
    for offset in (DAY, DAY + 1):
        tape.publish(offset, 99, depth=1)
        await tape.settle()
    await cancel(v, first["id"])
    after = await read(v, admin, REPORT + "?days=7")
    original, next_day = after["daily"][-2:]
    assert original["orders"] == original["filled_orders"] == 1
    assert original["fills"] == 0 and next_day["orders"] == next_day["filled_orders"] == 0
    assert next_day["fills"] == 2 and next_day["first_traders"] == 1
    assert original["active"] == 1 and next_day["active"] == 0
    assert after["totals"]["orders"] == after["totals"]["filled_orders"] == 1
    # The parent is now cancelled. Neither cancellation nor the child fills
    # may affect a recomputation at the original cutoff.
    rows = list(csv.DictReader(StringIO(await read(v, admin, pinned(before)))))
    assert rows[-1]["orders"] == "1" and rows[-1]["filled_orders"] == rows[-1]["fills"] == "0"
    assert rows[-1]["snapshot"] == before["snapshot"]


async def test_ledger_kind_breakdown_missing_fees_and_csv_are_auditable_without_identifiers(venue):
    v = venue
    admin = await administrator(v)
    analyst = await delegate(v, admin, "analyst")
    visitor = await user(v.client)
    account = (await wallet(v, visitor))["user"]
    await submit(v, order(), auth=visitor)
    await submit(v, order(side="SELL"), auth=visitor)
    await command(v, "/strategies", auth=visitor, **dca(mirror=True, quoted_at=NOW))
    async with v.app.state.db.session_factory.begin() as db:
        # Model a legacy fee gap. Never report complete fees for this period.
        await db.execute(update(Entry).where(Entry.kind == "BUY").values(fee=None))
        facts = (await db.execute(select(Entry.kind, Entry.fee).where(Entry.kind.in_(FILLS)))).all()
    report = await read(v, analyst, REPORT + "?days=7")
    totals = report["totals"]
    assert len(report["snapshot"]) == 64 and "@" not in str(report)
    assert report["fills_by_kind"] == report["daily"][-1]["fills_by_kind"]
    kinds = {fact["kind"]: fact for fact in report["fills_by_kind"]}
    assert set(kinds) == {"BUY", "SELL", "COPY_BUY"}
    assert totals["missing_fees"] == kinds["BUY"]["missing_fees"] == 1
    assert totals["fills"] == len(facts) == 3 and totals["orders"] == 2
    assert Decimal(totals["fees"]) == sum(fee for _, fee in facts if fee is not None)
    output = await read(v, analyst, pinned(report))
    for value in (account["email"], account["id"], "BTCUSDT"):
        assert value not in output and value not in str(report)
    rows = list(csv.DictReader(StringIO(output)))
    total = rows[-1]
    assert len(rows) == 8 and total["day_utc"] == "TOTAL"
    assert int(total["missing_fees"]) == int(total["BUY_missing_fees"]) == 1
    assert sum(int(total[f"{kind}_fills"]) for kind in FILLS) == totals["fills"]
    assert sum(Decimal(total[f"{kind}_fees"]) for kind in FILLS) == Decimal(totals["fees"])
    assert all(row["snapshot"] == report["snapshot"] for row in rows)
    logs = await read(v, admin, "/admin/audit?action=analytics_export")
    assert report["snapshot"] in logs["items"][0]["change"]
    async with v.app.state.db.session_factory() as db:
        audit = (await db.scalars(select(AdminAudit).where(AdminAudit.action == "analytics_export"))).one()
        assert audit.intent == {"start": report["start"], "end": NOW, "snapshot": report["snapshot"]}


async def test_changed_snapshot_permissions_and_resource_caps_fail_before_export(venue):
    v = venue
    admin = await administrator(v)
    operator = await delegate(v, admin, "operator")
    before = await read(v, operator, REPORT + "?days=7")
    await read(v, operator, pinned(before), 403)
    # Same-second write changes the aggregate despite an unchanged cutoff.
    await submit(v, order(), auth=operator)
    response = await v.client.get(BASE + pinned(before), headers=admin)
    assert response.status_code == 409 and response.json()["error"]["code"] == "report_changed"
    current = await read(v, admin, REPORT + "?days=7")
    assert current["as_of"] == before["as_of"] and current["snapshot"] != before["snapshot"]
    await read(v, admin, pinned(current, days=30), 409)
    await read(v, admin, REPORT + ".csv?days=7&as_of=1", 422)
    await read(v, admin, REPORT + ".csv?days=7&snapshot=" + current["snapshot"], 422)
    await read(v, admin, pinned(dict(current, as_of=NOW + 1)), 409)
    limits = v.app.state.workspace_limits
    owner = UUID((await wallet(v, admin))["user"]["id"])
    with ExitStack() as stack:
        for _ in range(limits.compute.per_owner):
            stack.enter_context(limits.compute.claim(owner))
        await read(v, admin, REPORT, 429)
        await read(v, admin, pinned(current), 429)
        assert (await read(v, operator, REPORT + "?days=7")) == current
    assert not (await read(v, admin, "/admin/audit?action=analytics_export"))["items"]
    assert limits.exports.usage(owner)["used"] == 0
    assert current["snapshot"] in await read(v, admin, pinned(current))
