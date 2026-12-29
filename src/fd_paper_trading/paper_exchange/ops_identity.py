"""Read a single deployment identity through either SQLAlchemy or offline psql."""
from uuid import UUID

from sqlalchemy import text

from .deployment import trial_enabled, verify_workspace

# Old archives do not have a workspace_id column. Read the singleton as JSON
# to distinguish an absent key from a broken, present-but-null identity.
VENUE_IDENTITY = "SELECT to_jsonb(v) FROM exchange_venue AS v WHERE id=1"


def verify_venue(row, source, *, legacy=False) -> UUID | None:
    if not isinstance(row, dict) or row.get("source") != source:
        raise RuntimeError("Venue source mismatch")
    mode = row.get("trial_mode", False if legacy else None)
    if mode is not trial_enabled() or (mode and source != "local_synthetic"):
        raise RuntimeError("Practice trial mode mismatch")
    try:
        workspace = UUID(str(row["workspace_id"])) if "workspace_id" in row else None
    except ValueError:
        raise RuntimeError("Invalid practice workspace identity") from None
    verify_workspace(workspace, legacy=legacy)
    return workspace


async def read_venue(db, source, *, legacy=False) -> UUID | None:
    return verify_venue(await db.scalar(text(VENUE_IDENTITY)), source, legacy=legacy)
