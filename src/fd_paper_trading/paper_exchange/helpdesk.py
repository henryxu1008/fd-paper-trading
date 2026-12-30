"""Use django-helpdesk as a private, local ticket store without a second login or mail server.

The launcher serves exactly one venue per process. Keep Django's connection and
migrations in a separate PostgreSQL schema and on its thread-sensitive executor.
"""

import hashlib
import json
import secrets
from uuid import UUID

from asgiref.sync import sync_to_async
from sqlalchemy.engine import URL

from ..errors import APIError
from . import helpdesk_trial as trial

_database: URL | None = None
_migrated = False
QUEUES = ("trading", "account", "assets", "other")
MESSAGE_PAGE_SIZE = 50


def _initialize(url: URL):
    from django.conf import settings

    global _database, _migrated
    if _database is None:
        if settings.configured:
            raise RuntimeError("The local helpdesk requires a dedicated venue process")
        import django

        settings.configure(
            SECRET_KEY=secrets.token_urlsafe(48), USE_TZ=True, TIME_ZONE="UTC",
            LOGGING_CONFIG=None, EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend",
            INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sites",
                            "helpdesk", "django_cleanup.apps.CleanupConfig"],
            SITE_ID=1, DEFAULT_AUTO_FIELD="django.db.models.AutoField", HELPDESK_TEAMS_MODE_ENABLED=False,
            DATABASES={"default": {
                "ENGINE": "django.db.backends.postgresql", "NAME": url.database, "HOST": url.host,
                "USER": url.username, "PASSWORD": url.password, "PORT": url.port,
                "OPTIONS": {"options": "-c search_path=fd_support"},
            }},
        )
        django.setup()
        _database = url
    if _database != url:
        raise RuntimeError("Refusing to share the helpdesk across venue databases")
    if not _migrated:
        from django.core.management import call_command
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS fd_support")
        call_command("migrate", interactive=False, verbosity=0, skip_checks=True)
        _migrated = True


def _summary(ticket, uid):
    from helpdesk.models import Ticket

    statuses = {Ticket.OPEN_STATUS: "open", Ticket.REOPENED_STATUS: "open",
                Ticket.RESOLVED_STATUS: "resolved", Ticket.CLOSED_STATUS: "closed"}
    return {
        "id": ticket.pk, "title": ticket.title, "category": ticket.queue.slug,
        "state": statuses[ticket.status], "updated": int(ticket.modified.timestamp()),
        "assigned": bool(ticket.assigned_to_id),
        "mine": bool(ticket.assigned_to_id and ticket.assigned_to.username == uid.hex),
    }


def _detail(ticket, uid, desk, before=None, after=None):
    from helpdesk.models import FollowUp

    posts = FollowUp.objects.filter(ticket=ticket, public=True).only(
        "id", "user_id", "comment", "date", "new_status", "title")
    if after is not None:
        posts = posts.filter(id__gt=after).order_by("id")
    else:
        if before is not None:
            posts = posts.filter(id__lt=before)
        posts = posts.order_by("-id")
    page = list(posts[:MESSAGE_PAGE_SIZE + 1])
    more = len(page) > MESSAGE_PAGE_SIZE
    page = page[:MESSAGE_PAGE_SIZE]
    if after is None:
        page.reverse()
    messages = [{"id": p.id, "staff": bool(p.user_id), "text": p.comment, "time": int(p.date.timestamp())}
                for p in page]
    item = _summary(ticket, uid)
    if desk:
        trial.decorate(desk, [ticket], [item])
        trial.kinds(page, messages)
    return {**item, "more": more, "messages": messages}


def _listing(tickets, uid, staff, desk, view, offset, category, batch):
    from helpdesk.models import Ticket

    result = {}
    if desk and staff:
        tickets, result["batches"] = trial.visible_queue(tickets, desk, uid, batch)
    if category:
        tickets = tickets.filter(queue__slug=category)
    if view == "open":
        tickets = tickets.filter(status__in=Ticket.OPEN_STATUSES)
    if view == "done":
        tickets = tickets.exclude(status__in=Ticket.OPEN_STATUSES)
    if view == "mine":
        tickets = tickets.filter(assigned_to__username=uid.hex)
    page = list(tickets.order_by("-modified", "-id")[offset:offset + 21])
    items = [_summary(t, uid) for t in page[:20]]
    if desk:
        trial.decorate(desk, page[:20], items)
    return {**result, "items": items, "more": len(page) > 20}


def _agent(uid):
    from django.contrib.auth import get_user_model

    user, _ = get_user_model().objects.get_or_create(
        username=uid.hex, defaults={"is_staff": True, "password": "!"}
    )
    return user


def _apply(ticket, uid, staff, payload, message_id):
    from helpdesk.models import FollowUp, Ticket
    from helpdesk.update_ticket import get_and_set_ticket_status

    action, text = payload["action"], payload.get("text", "")
    if action in ("assign", "unassign", "resolve", "followup") and not staff:
        raise APIError("forbidden", "Operator required", 403)
    if action == "rate" and staff:
        raise APIError("forbidden", "Only the customer can rate a resolution", 403)
    if action in ("reply", "resolve", "followup") and not text:
        raise APIError("validation_error", "A message is required")
    if (ticket.status == Ticket.CLOSED_STATUS and action != "reopen"
            or action == "reopen" and ticket.status in Ticket.OPEN_STATUSES
            or action in ("rate", "followup") and ticket.status != Ticket.RESOLVED_STATUS
            or action == "unassign" and not ticket.assigned_to_id
            or action == "resolve" and ticket.status == Ticket.RESOLVED_STATUS):
        raise APIError("ticket_changed", "Ticket state changed", 409)
    agent = _agent(uid) if staff else None
    if action in ("assign", "unassign"):
        old = ticket.assigned_to.username if ticket.assigned_to_id else None
        target = _agent(payload["assignee_id"]) if "assignee_id" in payload else agent
        ticket.assigned_to = target if action == "assign" else None
        post = FollowUp.objects.create(ticket=ticket, title="Assigned" if ticket.assigned_to else "Unassigned",
                                       user=agent, public=False, message_id=message_id)
        post.ticketchange_set.create(field="Assigned to", old_value=old,
                                     new_value=ticket.assigned_to.username if ticket.assigned_to else None)
        return

    if staff and not ticket.assigned_to_id:
        ticket.assigned_to = agent
    states = {"resolve": Ticket.RESOLVED_STATUS, "close": Ticket.CLOSED_STATUS,
              "reopen": Ticket.REOPENED_STATUS, "rate": Ticket.CLOSED_STATUS}
    state = states.get(action, ticket.status)
    if action == "reply" and state == Ticket.RESOLVED_STATUS and not staff:
        state = Ticket.REOPENED_STATUS
    if action == "resolve":
        ticket.resolution = text
    # Keep chat as plain text. The full web form also processes email,
    # attachments, ticket backlinks and template expressions.
    post = FollowUp(ticket=ticket, public=True, comment=text, user=agent, message_id=message_id)
    if action == "followup":
        post.title = trial.FOLLOWUP_TITLE
    previous, old = get_and_set_ticket_status(state, ticket, post)
    if old != state:
        post.ticketchange_set.create(field="Status", old_value=previous, new_value=ticket.get_status_display())
    if action == "rate":
        post.ticketchange_set.create(field=trial.RATING_FIELD, new_value=str(payload["rating"]))


def _handle(uid: UUID, staff: bool, ticket_id: int | None, payload: dict | None, view: str, offset: int,
            before: int | None, after: int | None, desk, category, batch):
    from helpdesk.models import FollowUp, Queue, Ticket

    # The origin account is supplied only by the authenticated HTTP dependency.
    # Neither real email addresses nor credentials enter the support schema.
    owner = f"{uid.hex}@paper.invalid"
    queues = QUEUES + trial.EXTRA_QUEUES if desk else QUEUES
    tickets = Ticket.objects.filter(queue__slug__in=queues).select_related("queue", "assigned_to")
    if desk:
        from .privacy_support import RETIRED

        tickets = tickets.exclude(submitter_email=RETIRED)
    if not staff:
        tickets = tickets.filter(submitter_email=owner)
    if not payload and ticket_id is None:
        return _listing(tickets, uid, staff, desk, view, offset, category, batch)

    prior = None
    if payload:
        prefix = f"{uid.hex}:{payload['request_id']}:"
        operation = json.dumps([staff, ticket_id, payload], sort_keys=True, default=str)
        message_id = prefix + hashlib.sha256(operation.encode()).hexdigest()
        prior = FollowUp.objects.filter(message_id__startswith=prefix).first()
        if prior:
            if prior.message_id != message_id:
                raise APIError("idempotency_conflict", "Request already used", 409)
            ticket_id = prior.ticket_id
        tickets = tickets.select_for_update(of=("self",))

    if ticket_id is None:
        queue, _ = Queue.objects.get_or_create(slug=payload["category"], defaults={"title": payload["category"]})
        ticket = Ticket.objects.create(queue=queue, title=payload["title"], submitter_email=owner,
                                       description=payload["text"])
        if desk:
            # Preserve this ticket's SLA even if a later release changes the target.
            ticket.due_date = trial.response_due(ticket)
            ticket.save(update_fields=["due_date"])
        FollowUp.objects.create(ticket=ticket, comment=payload["text"], public=True, message_id=message_id)
        return _detail(ticket, uid, desk)

    ticket = tickets.filter(pk=ticket_id).first()
    if not ticket:
        raise APIError("not_found", "Ticket not found", 404)
    # Re-check access after locking, including on an idempotent replay. A
    # previous assignee cannot use an old request to recover the conversation.
    claim = bool(payload and not prior and payload.get("action") == "assign")
    trial.authorize(ticket, desk, uid, claim=claim)
    if payload and not prior:
        _apply(ticket, uid, staff, payload, message_id)
    return _detail(ticket, uid, desk, before=before, after=after)


@sync_to_async(thread_sensitive=True)
def dispatch(url: URL, uid: UUID, staff: bool, ticket_id=None, payload=None, view="all", offset=0,
             before=None, after=None, desk=None, category=None, batch=None) -> dict:
    from django.db import connection, transaction

    _initialize(url)
    try:
        with transaction.atomic():
            return _handle(uid, staff, ticket_id, payload, view, offset, before, after, desk, category, batch)
    finally:
        connection.close()
