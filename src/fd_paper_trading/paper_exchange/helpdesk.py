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

from ..api.errors import APIError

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


def _detail(ticket, uid, before=None, after=None):
    from helpdesk.models import FollowUp

    posts = FollowUp.objects.filter(ticket=ticket, public=True).only("id", "user_id", "comment", "date")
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
    return {**_summary(ticket, uid), "more": more, "messages": [
        {"id": p.id, "staff": bool(p.user_id), "text": p.comment, "time": int(p.date.timestamp())}
        for p in page
    ]}


def _handle(uid: UUID, staff: bool, ticket_id: int | None, payload: dict | None, view: str, offset: int,
            before: int | None, after: int | None):
    from django.contrib.auth import get_user_model
    from helpdesk.models import FollowUp, Queue, Ticket
    from helpdesk.update_ticket import get_and_set_ticket_status

    # The origin account is supplied only by the authenticated HTTP dependency.
    # Neither real email addresses nor credentials enter the support schema.
    owner = f"{uid.hex}@paper.invalid"
    tickets = Ticket.objects.filter(queue__slug__in=QUEUES).select_related("queue", "assigned_to")
    if not staff:
        tickets = tickets.filter(submitter_email=owner)
    if not payload and ticket_id is None:
        if view == "open":
            tickets = tickets.filter(status__in=Ticket.OPEN_STATUSES)
        if view == "done":
            tickets = tickets.exclude(status__in=Ticket.OPEN_STATUSES)
        if view == "mine":
            tickets = tickets.filter(assigned_to__username=uid.hex)
        page = list(tickets.order_by("-modified", "-id")[offset:offset + 21])
        return {"items": [_summary(t, uid) for t in page[:20]], "more": len(page) > 20}

    if payload:
        prefix = f"{uid.hex}:{payload['request_id']}:"
        operation = json.dumps([staff, ticket_id, payload], sort_keys=True, default=str)
        message_id = prefix + hashlib.sha256(operation.encode()).hexdigest()
        prior = FollowUp.objects.filter(message_id__startswith=prefix).first()
        if prior:
            if prior.message_id != message_id:
                raise APIError("idempotency_conflict", "Request already used", 409)
            return _detail(tickets.get(pk=prior.ticket_id), uid, after=after)
    if ticket_id is None:
        queue, _ = Queue.objects.get_or_create(slug=payload["category"], defaults={"title": payload["category"]})
        ticket = Ticket.objects.create(queue=queue, title=payload["title"], submitter_email=owner,
                                       description=payload["text"])
        FollowUp.objects.create(ticket=ticket, comment=payload["text"], public=True, message_id=message_id)
        return _detail(ticket, uid)

    if payload:
        tickets = tickets.select_for_update(of=("self",))
    ticket = tickets.filter(pk=ticket_id).first()
    if not ticket:
        raise APIError("not_found", "Ticket not found", 404)
    if not payload:
        return _detail(ticket, uid, before=before, after=after)
    action, text = payload["action"], payload.get("text", "")
    if action in ("assign", "resolve") and not staff:
        raise APIError("forbidden", "Operator required", 403)
    if action in ("reply", "resolve") and not text:
        raise APIError("validation_error", "A message is required")
    if (ticket.status == Ticket.CLOSED_STATUS and action != "reopen"
            or action == "reopen" and ticket.status in Ticket.OPEN_STATUSES
            or action == "resolve" and ticket.status == Ticket.RESOLVED_STATUS):
        raise APIError("ticket_changed", "Ticket state changed", 409)
    if staff:
        agent, _ = get_user_model().objects.get_or_create(
            username=uid.hex, defaults={"is_staff": True, "password": "!"}
        )
        if action == "assign" or not ticket.assigned_to_id:
            ticket.assigned_to = agent
    else:
        agent = None
    if action == "assign":
        ticket.save()
        FollowUp.objects.create(ticket=ticket, title="Assigned", user=agent, public=False, message_id=message_id)
    else:
        states = {"resolve": Ticket.RESOLVED_STATUS, "close": Ticket.CLOSED_STATUS,
                  "reopen": Ticket.REOPENED_STATUS}
        state = states.get(action, ticket.status)
        if action == "reply" and state == Ticket.RESOLVED_STATUS and not staff:
            state = Ticket.REOPENED_STATUS
        if action == "resolve":
            ticket.resolution = text
        # Keep chat as plain text. The full web form also processes email,
        # attachments, ticket backlinks and template expressions.
        post = FollowUp(ticket=ticket, public=True, comment=text, user=agent, message_id=message_id)
        previous, old = get_and_set_ticket_status(state, ticket, post)
        if old != state:
            post.ticketchange_set.create(field="Status", old_value=previous, new_value=ticket.get_status_display())
    return _detail(ticket, uid, after=after)


@sync_to_async(thread_sensitive=True)
def dispatch(url: URL, uid: UUID, staff: bool, ticket_id=None, payload=None, view="all", offset=0,
             before=None, after=None) -> dict:
    from django.db import connection, transaction

    _initialize(url)
    try:
        with transaction.atomic():
            return _handle(uid, staff, ticket_id, payload, view, offset, before, after)
    finally:
        connection.close()
