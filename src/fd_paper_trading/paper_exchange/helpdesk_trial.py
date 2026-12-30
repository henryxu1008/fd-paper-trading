"""Trial-only authorization and projections over django-helpdesk's existing records."""
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from ..errors import APIError
from ..persistence.models import User
from . import permissions
from .trial_models import TrialChallenge

EXTRA_QUEUES = ("onboarding", "bug", "suggestion")
FIRST_RESPONSE = timedelta(hours=24)
FOLLOWUP_TITLE = "Trial follow-up"
RATING_FIELD = "Customer rating"


def response_due(ticket):
    # Pre-V8.9 tickets have no stored target.
    return ticket.due_date or ticket.created + FIRST_RESPONSE


@dataclass(frozen=True)
class TrialDesk:
    """No login address or other personal profile data is sent to Django."""
    admin: bool
    batches: dict[str, str] | None

    @property
    def delegated(self):
        return self.batches is not None and not self.admin


async def scope(db, user, staff, payload, batch):
    if not staff:
        if batch is not None:
            raise APIError("forbidden", "Operator required", 403)
        return TrialDesk(False, None)
    if payload and (payload.get("assignee_id") or payload["action"] == "unassign"):
        if not user.is_admin:
            raise APIError("forbidden", "Only administrators can reassign tickets", 403)
        if target_id := payload.get("assignee_id"):
            # Hold the target's role lock until the helpdesk transaction ends.
            target = await permissions.managed_account(db, target_id)
            if not target.is_active or await permissions.current(db, target) != "support":
                raise APIError("ticket_changed", "Select an active support agent", 409)
    # Trial admission limits this projection to 500 pseudonyms. Avoid a
    # cross-schema grant, and never serialize invitation metadata to customers.
    rows = await db.execute(select(TrialChallenge.user_id, TrialChallenge.batch).where(
        TrialChallenge.purpose == "invite", TrialChallenge.consumed_at.is_not(None),
        TrialChallenge.user_id.is_not(None), TrialChallenge.retired_at.is_(None),
    ))
    return TrialDesk(user.is_admin, {f"{uid.hex}@paper.invalid": name for uid, name in rows})


async def agents(db):
    rows = await db.execute(select(User.id, User.email).join(
        permissions.Assignment, permissions.Assignment.user_id == User.id
    ).where(User.is_active, ~User.is_admin, permissions.Assignment.role == "support").order_by(User.email))
    return [{"id": uid, "email": email} for uid, email in rows]


def visible_queue(tickets, desk, uid, batch):
    """Batch names come only from the operator's visible queue, even during filtering."""
    from django.db.models import Q

    if desk.delegated:
        tickets = tickets.filter(Q(assigned_to__isnull=True) | Q(assigned_to__username=uid.hex))
    owners = tickets.order_by().values_list("submitter_email", flat=True).distinct()
    names = sorted({desk.batches.get(owner, "default") for owner in owners})
    if batch is not None:
        tickets = tickets.filter(submitter_email__in=[key for key, name in desk.batches.items() if name == batch])
    return tickets, names


def authorize(ticket, desk, uid, *, claim=False):
    if desk and desk.delegated:
        if ticket.assigned_to_id and ticket.assigned_to.username == uid.hex:
            return
        if claim:
            if ticket.assigned_to_id:
                raise APIError("ticket_changed", "Another agent already claimed this ticket", 409)
            return
        raise APIError("not_found", "Ticket not found", 404)


def _ratings(ids):
    from helpdesk.models import TicketChange

    return {key: int(score) for key, score in TicketChange.objects.filter(
        field=RATING_FIELD, followup_id__in=ids
    ).values_list("followup_id", "new_value")}


def decorate(desk, tickets, items):
    """Project a whole page in bounded queries, independent of message cursors."""
    from django.db.models import Max, Min, Q
    from django.utils import timezone
    from helpdesk.models import FollowUp, Ticket

    marks = FollowUp.objects.filter(ticket__in=tickets, public=True).values("ticket_id").annotate(
        responded=Min("date", filter=Q(user_id__isnull=False, comment__isnull=False) & ~Q(comment="")),
        resolved=Max("date", filter=Q(new_status=Ticket.RESOLVED_STATUS)),
        reopened=Max("date", filter=Q(new_status=Ticket.REOPENED_STATUS)),
        closed=Max("date", filter=Q(new_status=Ticket.CLOSED_STATUS)),
        closure=Max("id", filter=Q(new_status=Ticket.CLOSED_STATUS)),
    )
    times = {mark["ticket_id"]: mark for mark in marks}
    ratings = _ratings([row["closure"] for row in times.values() if row["closure"]])
    now = timezone.now()
    for ticket, item in zip(tickets, items):
        mark = times[ticket.pk]
        due = response_due(ticket)
        closed = mark["closed"] if ticket.status == Ticket.CLOSED_STATUS else None
        solved, reopened = mark["resolved"], mark["reopened"]
        if reopened and solved and reopened >= solved:
            solved = None
        first = mark["responded"]
        item.update(created=int(ticket.created.timestamp()), due_at=int(due.timestamp()),
                    first_response_at=int(first.timestamp()) if first else None,
                    resolved_at=int(solved.timestamp()) if solved else None,
                    closed_at=int(closed.timestamp()) if closed else None,
                    overdue=(first or closed or now) > due, rating=ratings.get(mark["closure"]) if closed else None)
        if desk.batches is not None:
            item["batch"] = desk.batches.get(ticket.submitter_email, "default")
        if desk.admin:
            item["assignee_id"] = str(UUID(ticket.assigned_to.username)) if ticket.assigned_to_id else None
        if desk.delegated and not ticket.assigned_to_id:
            item["title"] = ""


def kinds(posts, messages):
    from helpdesk.models import Ticket

    ratings = _ratings([p.id for p in posts if p.new_status == Ticket.CLOSED_STATUS])
    for post, message in zip(posts, messages):
        if post.pk in ratings:
            message.update(kind="rating", rating=ratings[post.pk])
        elif post.title == FOLLOWUP_TITLE:
            message["kind"] = "followup"
        elif post.new_status == Ticket.CLOSED_STATUS:
            message["kind"] = "close"
        elif post.new_status == Ticket.RESOLVED_STATUS:
            message["kind"] = "resolve"
        elif post.new_status == Ticket.REOPENED_STATUS and not post.comment:
            message["kind"] = "reopen"
        else:
            message["kind"] = "message"
