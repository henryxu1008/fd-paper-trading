"""Small, explicit projection of django-helpdesk inside the venue transaction.

Django owns migrations and ticket workflows. Account retirement must not commit a
second connection before the account itself commits. Use Core DML so the same
writer-lease fence covers retention runs even when only support rows change.
"""
from datetime import UTC, datetime

from sqlalchemy import DateTime, Integer, column, select, table, text, update

RETIRED = "retired@removed.invalid"
CLOSED = 4  # django-helpdesk CLOSED_STATUS, covered by trial integration tests
ticket = table(
    "helpdesk_ticket", column("id", Integer), column("title"), column("description"), column("resolution"),
    column("submitter_email"), column("status", Integer), column("created"), column("modified", DateTime(timezone=True)),
    column("assigned_to_id"), schema="fd_support",
)
post = table(
    "helpdesk_followup", column("id"), column("ticket_id", Integer), column("date"), column("comment"),
    column("public"), column("title"), column("user_id"), column("email_recipients"), schema="fd_support",
)


async def installed(db):
    # Helpdesk is lazy. A venue without any tickets need not initialize Django.
    return await db.scalar(text("SELECT to_regclass('fd_support.helpdesk_ticket') IS NOT NULL"))


def owned(uid):
    return ticket.c.submitter_email == f"{uid.hex}@paper.invalid"


def projections(uid):
    t, f = ticket.c, post.c
    return {
        "tickets": select(t.id, t.title, t.created, t.modified, t.status).where(owned(uid)).order_by(t.id),
        "ticket_messages": select(f.ticket_id, f.date, f.comment, f.user_id.is_not(None).label("staff"))
        .select_from(post.join(ticket, t.id == f.ticket_id))
        .where(owned(uid), f.public.is_(True)).order_by(f.ticket_id, f.id),
    }


async def erase(db, *, owner=None, cutoff=None):
    if not await installed(db):
        return 0
    t = ticket.c
    query = select(t.id).order_by(t.id)
    if owner is not None:
        query = query.where(owned(owner)).with_for_update()
        # A customer can previously have held a delegated role. Remove that
        # person's replies on other tickets without deleting another customer's text.
        agent = text("SELECT id FROM fd_support.auth_user WHERE username = :username").bindparams(
            username=owner.hex).columns(id=Integer).scalar_subquery()
        await db.execute(update(post).where(post.c.user_id == agent).values(comment="[removed]"))
        await db.execute(update(ticket).where(t.assigned_to_id == agent).values(assigned_to_id=None))
    else:
        query = query.where(t.status == CLOSED, t.submitter_email != RETIRED,
                            t.modified <= datetime.fromtimestamp(cutoff, UTC)).limit(100).with_for_update(skip_locked=True)
    ids = list(await db.scalars(query))
    if ids:
        await db.execute(update(ticket).where(t.id.in_(ids)).values(
            submitter_email=RETIRED, title="[removed]", description="", resolution="", assigned_to_id=None))
        # Keep only the existing hashed idempotency receipt to prevent re-creation on replay.
        await db.execute(update(post).where(post.c.ticket_id.in_(ids)).values(
            comment="", title="", email_recipients=None))
    return len(ids)
