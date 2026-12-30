"""Verify an operator pin before serving a local exchange database."""
import os
from uuid import UUID


def trial_enabled() -> bool:
    value = os.environ.get("FD_TRIAL_ENABLED", "0")
    if value not in ("0", "1"):
        raise ValueError("FD_TRIAL_ENABLED must be 0 or 1")
    return value == "1"


def trial_quotes_enabled(trial: bool) -> bool:
    """The trial's read-only feed grants no connected-venue capabilities."""
    value = os.environ.get("FD_TRIAL_LIVE_QUOTES", "0")
    if value not in ("0", "1") or (value == "1" and not trial):
        raise ValueError("FD_TRIAL_LIVE_QUOTES must be 0 or 1 and requires a trial")
    return value == "1"


def verify_workspace(actual: UUID | None, *, legacy=False) -> None:
    """Pin a launcher to a previously provisioned database, never rename it on startup."""
    expected = os.environ.get("FD_EXCHANGE_WORKSPACE_ID")
    if actual is None:
        if legacy and not expected:
            return
        raise RuntimeError("Missing practice workspace identity")
    if expected:
        try:
            match = UUID(expected) == actual
        except ValueError:
            raise ValueError("Invalid FD_EXCHANGE_WORKSPACE_ID") from None
        if not match:
            raise RuntimeError("Practice workspace mismatch")
