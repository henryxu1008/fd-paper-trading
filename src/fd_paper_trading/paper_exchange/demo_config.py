"""Owner-bound demo configuration. Resolving a binding never constructs a trading client."""
import hashlib
import os
from dataclasses import dataclass
from uuid import UUID

from . import vault_runtime as vault
from .vault_store import VaultError
from .venue_adapter import Adapter, Site, Venue
from .venue_profile import Credentials, credentials


@dataclass(frozen=True, repr=False)
class DemoAccount:
    adapter: Adapter
    values: Credentials
    generation: str
    enabled: bool
    private_stream: bool

    @property
    def binding(self) -> str:
        # Global and Binance bindings predate regional accounts. Keep their
        # orders recoverable without allowing a different site to manage them.
        key = self.values[0]
        site = self.adapter.site
        identity = key if site == Site.GLOBAL else f"okx-demo:{site}\0{key}"
        return hashlib.sha256(identity.encode()).hexdigest()


def resolve(uid: UUID, venue: Venue) -> DemoAccount | None:
    prefix = f"FD_SANDBOX_{venue.upper()}_"
    try:
        if vault.enabled():
            item = vault.demo(uid, venue)
            if not item or not item.values:
                return None
            adapter, parts, generation = item.profile.adapter, item.values[0], item.generation
            stream = item.profile.private_stream
        else:
            if os.getenv(prefix + "OWNER") != str(uid):
                return None
            fields = ["KEY", "SECRET"] + (["PASSPHRASE"] if venue == "okx" else [])
            parts = credentials(venue, [os.getenv(prefix + name, "") for name in fields])
            if not parts:
                return None
            adapter, generation = Adapter.sandbox(venue), ""
            stream = os.getenv(prefix + "STREAM") == "1"
    except (ValueError, VaultError):
        return None
    return DemoAccount(adapter, parts, generation, os.getenv(prefix + "ENABLED") == "1", stream)


def bindings(uid: UUID):
    """Expose only the non-secret directory fields to the order center."""
    for venue in ("okx", "binance"):
        if account := resolve(uid, venue):
            yield account.binding, venue, account.adapter.site
