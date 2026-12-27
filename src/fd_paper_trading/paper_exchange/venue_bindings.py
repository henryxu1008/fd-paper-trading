"""Operator-supplied account bindings. No client-supplied hosts or credentials."""

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, PrivateAttr

from . import vault_runtime as vault
from .venue_adapter import DEFAULT_SPOT, Site
from .venue_profile import Credentials, Terms, Uid, credentials, unique_fields
from .vault_store import VaultError
from .venue_errors import VenueError

Prefix = Annotated[str, Field(pattern=r"^FD_[A-Z][A-Z0-9_]{0,59}$")]


def _credentials(prefix: str | None, venue: str) -> Credentials | None:
    if not prefix:
        return None
    fields = ["KEY", "SECRET"]
    if venue == "okx":
        fields.append("PASSPHRASE")
    values = [os.getenv(f"{prefix}_{name}", "") for name in fields]
    return credentials(venue, values)


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


class Binding(Terms):
    uid: Uid = Field(repr=False, exclude=True)
    read_env: Prefix | None = Field(default=None, repr=False, exclude=True)
    write_env: Prefix | None = Field(default=None, repr=False, exclude=True)

    # Freeze one complete credential generation for validation and signing.
    _read: Credentials | None = PrivateAttr(default=None)
    _write: Credentials | None = PrivateAttr(default=None)
    _managed: vault.Session | None = PrivateAttr(default=None)

    def model_post_init(self, context):
        if isinstance(context, vault.Session):
            if self.read_env or self.write_env or context.profile.demo:
                raise ValueError("Conflicting credential source")
            self._managed = context
            if context.values:
                self._read = context.values[0]
                self._write = context.values[1] if context.profile.trade else None
            return
        if not self.read_env or any(p and p.startswith("FD_SANDBOX_") for p in (self.read_env, self.write_env)):
            raise ValueError("Expected dedicated production credentials")
        self._read = _credentials(self.read_env, self.venue)
        self._write = _credentials(self.write_env, self.venue)

    @classmethod
    def from_vault(cls, session):
        fields = session.profile.model_dump(mode="json", include=set(Terms.model_fields) | {"uid"})
        return cls.model_validate(fields, context=session)

    @property
    def managed(self):
        return self._managed is not None

    @property
    def has_reader(self):
        return self._read is not None

    @property
    def trade_requested(self):
        return self._managed.profile.trade if self._managed else self.write_env is not None

    def key_status(self):
        if self._managed:
            return self._managed.public()
        ready = self.has_reader and (not self.trade_requested or self.has_key_pair)
        return dict(source="environment", status="ready" if ready else "missing", expires_at=None,
                    trading_key=self.trade_requested, events=[])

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
        if self._managed:
            return _fingerprint(*credentials, self._managed.generation, *self.spot_symbols)
        if self.spot_symbols != DEFAULT_SPOT:
            return _fingerprint(*credentials, "spot", *self.spot_symbols)
        return _fingerprint(*credentials)

    @classmethod
    def _load(cls, path: Path) -> list[Self]:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise ValueError("Expected a regular file")
        with path.open("rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or os.name == "posix" and meta.st_mode & 0o022:
                raise ValueError("Unsafe operator file permissions")
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Configuration too large")
        entries = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)
        if not isinstance(entries, list) or len(entries) > 100:
            raise ValueError("Invalid account list")
        rows = [cls.model_validate(item) for item in entries]
        # One external account belongs to one local owner, irrespective of key or alias.
        if len({(r.venue, r.uid) for r in rows}) != len(rows) or len({(r.owner, r.id) for r in rows}) != len(rows):
            raise ValueError("Duplicate account")
        prefixes = [p for row in rows for p in (row.read_env, row.write_env) if p]
        keys = [c[0] for row in rows for c in (row._read, row._write) if c]
        sandbox_keys = {os.getenv(f"FD_SANDBOX_{venue}_KEY") for venue in ("BINANCE", "OKX")}
        if len(prefixes) != len(set(prefixes)) or len(keys) != len(set(keys)) or sandbox_keys.intersection(keys):
            raise ValueError("Credential reuse")
        return rows

    @classmethod
    def configured(cls) -> list[Self]:
        if vault.enabled():
            try:
                return [cls.from_vault(s) for s in vault.sessions() if not s.profile.demo]
            except (VaultError, ValueError):
                pass
            raise VenueError("configuration")
        path = os.getenv("FD_VENUE_ACCOUNTS_FILE")
        if not path:
            return []
        try:
            return cls._load(Path(path))
        except (ValueError, OSError, RecursionError):
            # No file paths, JSON fragments or secret-bearing validation errors.
            pass
        raise VenueError("configuration")


def bindings(uid: UUID) -> list[tuple[str, str, Site, str, bool]]:
    """Return only directory metadata. No live client or credentials reach the order center."""
    return [(a.binding, a.venue, a.site, a.id, a.has_reader) for a in Binding.configured() if a.owner == uid]
