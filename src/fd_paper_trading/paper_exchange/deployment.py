"""Verify an operator pin before serving a local exchange database."""
import os
from uuid import UUID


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
