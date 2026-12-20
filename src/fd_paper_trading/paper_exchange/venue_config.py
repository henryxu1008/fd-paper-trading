"""Operator-supplied account bindings. No client-supplied hosts or credentials."""

import hashlib
import json
import os
import re
import stat
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictBool, StrictInt, field_validator

from .venue_adapter import Adapter, DEFAULT_SPOT, MAX_SPOT, Site, Symbol
from .venue_client import VenueClient, VenueError

Prefix = Annotated[str, Field(pattern=r"^FD_[A-Z][A-Z0-9_]{0,59}$")]
Credentials = tuple[str, str, str]


def _credentials(prefix: str | None, venue: str) -> Credentials | None:
    if not prefix:
        return None
    fields = ["KEY", "SECRET"]
    if venue == "okx":
        fields.append("PASSPHRASE")
    values = [os.getenv(f"{prefix}_{name}", "") for name in fields]
    if not all(re.fullmatch(r"[!-~]{1,512}", s) for s in values):
        return None
    return values[0], values[1], values[2] if venue == "okx" else ""


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    owner: UUID
    venue: Literal["binance", "okx"]
    site: Site = Site.GLOBAL
    spot_symbols: tuple[Symbol, ...] = Field(default=DEFAULT_SPOT, min_length=1, max_length=MAX_SPOT)
    private_stream: StrictBool = False
    uid: str = Field(pattern=r"^[1-9][0-9]{0,63}$", repr=False, exclude=True)
    read_env: Prefix = Field(repr=False, exclude=True)
    write_env: Prefix | None = Field(default=None, repr=False, exclude=True)
    max_order: Decimal = Decimal(0)
    max_daily: Decimal = Decimal(0)
    max_leverage: StrictInt = Field(default=1, ge=1, le=125)
    allow_swap: StrictBool = False
    allow_auto: StrictBool = False

    # Freeze credentials for this operation so UID checks, request signing
    # and key fingerprints always refer to the same material during rotation.
    _read: Credentials | None = PrivateAttr(default=None)
    _write: Credentials | None = PrivateAttr(default=None)

    @field_validator("max_order", "max_daily", mode="before")
    @classmethod
    def _limit(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?", value):
            raise ValueError("Invalid limit")
        return Decimal(value)

    @property
    def adapter(self) -> Adapter:
        return Adapter(self.venue, self.site, False, self.spot_symbols)

    def model_post_init(self, context):
        if not self.adapter.swaps and self.allow_swap:
            raise ValueError("Swaps unavailable for this account")
        if self.max_order > self.max_daily:
            raise ValueError("Order limit exceeds daily limit")
        if any(p and p.startswith("FD_SANDBOX_") for p in (self.read_env, self.write_env)):
            raise ValueError("Sandbox credentials cannot be reused")
        self._read = _credentials(self.read_env, self.venue)
        self._write = _credentials(self.write_env, self.venue)

    @property
    def has_key_pair(self) -> bool:
        return bool(self._read and self._write)

    @property
    def has_limits(self) -> bool:
        return self.max_order > 0 and self.max_daily > 0

    @property
    def can_write(self) -> bool:
        return self.has_key_pair and self.has_limits

    @property
    def binding(self) -> str:
        # Aliases, permissions, and key rotation cannot change the historical identity.
        # Preserve existing order, budget and recovery keys for Global.
        if self.site == Site.GLOBAL:
            return _fingerprint(self.venue, self.uid)
        return _fingerprint(self.venue, self.site, self.uid)

    def key_id(self, write: bool = False) -> str:
        credentials = self._write if write else self._read
        if not credentials:
            return ""
        if self.spot_symbols != DEFAULT_SPOT:
            return _fingerprint(*credentials, "spot", *self.spot_symbols)
        return _fingerprint(*credentials)

    def client(self, write: bool = False) -> VenueClient:
        credentials = self._write if write else self._read
        if not credentials:
            raise VenueError("configuration")
        return VenueClient(self.venue, *credentials, adapter=self.adapter)


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Duplicate configuration field")
    return row


def _load(path: Path) -> list[Account]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular file")
    with path.open("rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or os.name == "posix" and meta.st_mode & 0o022:
            raise ValueError("Unsafe operator file permissions")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Configuration too large")
    entries = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError("Invalid account list")
    rows = [Account.model_validate(item) for item in entries]
    # One external account belongs to one local owner, irrespective of key or alias.
    if len({(r.venue, r.uid) for r in rows}) != len(rows) or len({(r.owner, r.id) for r in rows}) != len(rows):
        raise ValueError("Duplicate account")
    prefixes = [p for row in rows for p in (row.read_env, row.write_env) if p]
    keys = [c[0] for row in rows for c in (row._read, row._write) if c]
    sandbox_keys = {os.getenv(f"FD_SANDBOX_{venue}_KEY") for venue in ("BINANCE", "OKX")}
    if len(prefixes) != len(set(prefixes)) or len(keys) != len(set(keys)) or sandbox_keys.intersection(keys):
        raise ValueError("Credential reuse")
    return rows


def configured_accounts() -> list[Account]:
    path = os.getenv("FD_VENUE_ACCOUNTS_FILE")
    if not path:
        return []
    try:
        return _load(Path(path))
    except (ValueError, OSError, RecursionError):
        # No file paths, JSON fragments or secret-bearing validation errors.
        pass
    raise VenueError("configuration")


def accounts(uid: UUID) -> list[Account]:
    return [row for row in configured_accounts() if row.owner == uid]
