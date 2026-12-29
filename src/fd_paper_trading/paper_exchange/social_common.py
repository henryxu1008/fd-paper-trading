"""Shared validation and keyset paging for the local community."""
import unicodedata

from ..errors import APIError

PAGE = 20


def missing():
    raise APIError("not_found", "This community item is no longer available", 404)


def message(value: str, minimum=1):
    value = value.strip()
    if len(value) < minimum or any(
        unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in value
    ):
        raise APIError("invalid_content", "Enter a valid plain-text message")
    return value


async def page(db, query, key, before):
    if before is not None:
        query = query.where(key < before)
    rows = (await db.execute(query.order_by(key.desc()).limit(PAGE + 1))).all()
    return rows[:PAGE], rows[PAGE - 1][0].id if len(rows) > PAGE else None
