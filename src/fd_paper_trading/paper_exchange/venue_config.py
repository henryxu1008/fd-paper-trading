"""Execution-capable accounts share validation with the read-only directory."""
from uuid import UUID

from .venue_bindings import Binding
from .venue_client import VenueClient
from .venue_errors import VenueError


class Account(Binding):
    def client(self, write: bool = False) -> VenueClient:
        credentials = self._write if write else self._read
        if not credentials:
            raise VenueError("configuration")
        return VenueClient(self.venue, *credentials, adapter=self.adapter)


def configured_accounts() -> list[Account]:
    return Account.configured()


def accounts(uid: UUID) -> list[Account]:
    return [row for row in configured_accounts() if row.owner == uid]
