"""Read-only stream identity and status independent of the socket and refresh workers."""
from dataclasses import dataclass
from uuid import UUID

from .venue_adapter import Adapter


@dataclass(frozen=True, repr=False)
class Subscription:
    owner: UUID
    binding: str
    adapter: Adapter
    read_key: str

    @classmethod
    def live(cls, account):
        return cls(account.owner, account.binding, account.adapter, account.key_id())

    @classmethod
    def sandbox(cls, owner, conn):
        return cls(owner, conn.binding, conn.client.adapter, conn.client.stream_key())


def _status(state, source):
    streams = getattr(getattr(state, "exchange_runtime", None), "streams", None)
    return streams.status(source) if streams else {"phase": "stopped"}


def live_status(state, account):
    return _status(state, Subscription.live(account)) if account.private_stream else None


def sandbox_status(state, owner, conn):
    if conn and conn.private_stream:
        return _status(state, Subscription.sandbox(owner, conn))
    return None
