"""Short-lived native credential snapshots for the dedicated local exchange process."""
import asyncio
import os
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from . import vault_store as store
from .vault_store import Profile, VaultError
from .venue_profile import Credentials

REFRESH = 15
MAX_AGE = 35


@dataclass(frozen=True, repr=False)
class Session:
    profile: Profile
    status: str
    values: tuple[Credentials, ...] = ()
    generation: str = ""

    def public(self):
        p = self.profile
        return dict(source="system", status=self.status, expires_at=p.expires_at,
                    trading_key=p.trade or p.demo,
                    events=[c.model_dump() for c in reversed(p.changes[-12:])])


def enabled():
    return bool(os.getenv("FD_EXCHANGE_VAULT"))


def _mode():
    mode = os.getenv("FD_EXCHANGE_VAULT")
    if mode not in ("practice", "public"):
        raise VaultError("configuration")
    return mode


# The standalone service owns one process and one environment. Readers never
# wait on a native unlock dialog. Only the scheduler publishes snapshots.
_snapshot = None


def clear():
    global _snapshot
    _snapshot = None


def _read(mode, profiles):
    results = {}
    used = {}
    backend = None
    for p in profiles:
        if p.revoked or p.expired():
            continue
        try:
            if backend is None:
                backend = store.native()
            values = store.read_slots(backend, mode, p)
            for value in values:
                used.setdefault(value[0], set()).add(p)
            results[p] = Session(p, "ready", values, uuid4().hex)
        except VaultError as error:
            results[p] = Session(p, str(error))
    for duplicates in used.values():
        if len(duplicates) > 1:
            for p in duplicates:
                results[p] = Session(p, "invalid")
    return results


async def refresh(public_quotes: bool):
    global _snapshot
    expected = "public" if public_quotes else "practice"
    try:
        if _mode() != expected:
            raise VaultError("configuration")
        profiles = store.load(expected).profiles
        started, previous = monotonic(), _snapshot
        results = await asyncio.to_thread(_read, expected, profiles)
        if _mode() != expected or store.load(expected).profiles != profiles:
            raise VaultError("configuration")
        finished = monotonic()
        if finished - started >= MAX_AGE:
            raise VaultError("configuration")
        # The old lease must still be valid *after* the OS unlock completes.
        # Crossing a gap cannot restore an earlier review or execution grant.
        if previous and previous[0] == expected and finished - previous[1] < MAX_AGE:
            for p, session in results.items():
                old = previous[2].get(p)
                if old and old.status == "ready" and old.values == session.values:
                    results[p] = old
        _snapshot = (expected, started, results)
        return len(profiles), sum(1 for item in sessions() if item.status not in ("ready", "revoked"))
    except VaultError:
        clear()
        return 0, 1


def sessions() -> list[Session]:
    mode = _mode()
    profiles = store.load(mode).profiles
    current = _snapshot
    fresh = current and current[0] == mode and monotonic() - current[1] < MAX_AGE
    rows = []
    for p in profiles:
        if p.revoked:
            rows.append(Session(p, "revoked"))
        elif p.expired():
            rows.append(Session(p, "expired"))
        elif fresh and p in current[2]:
            rows.append(current[2][p])
        else:
            rows.append(Session(p, "loading"))
    return rows


def demo(owner, venue):
    return next((item for item in sessions() if item.profile.demo and item.profile.owner == owner
                 and item.profile.venue == venue), None)


def demo_owners(venue):
    if enabled():
        return [s.profile.owner for s in sessions() if s.profile.demo and s.profile.venue == venue
                and s.status == "ready"]
    from uuid import UUID

    try:
        return [UUID(os.getenv(f"FD_SANDBOX_{venue.upper()}_OWNER", ""))]
    except ValueError:
        return []
