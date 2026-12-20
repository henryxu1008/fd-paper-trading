"""Versioned native keychain entries. The local manifest contains only policy and audit metadata."""
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .venue_adapter import Adapter
from .venue_profile import Terms, Uid, credentials, unique_fields

Mode = Literal["practice", "public"]
MAX_BYTES = 1024 * 1024
SERVICE = "fd-paper-trading.v1."
USER = "local-exchange"


class VaultError(Exception):
    """Only stable local error codes may leave the keychain boundary."""


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    action: Literal["created", "rotated", "revoked"]
    at: int = Field(strict=True, ge=1)


class Profile(Terms):
    uid: Uid | None = Field(default=None, repr=False)
    trade: StrictBool = False
    expires_at: int | None = Field(default=None, strict=True, ge=1, le=9999999999)
    version: UUID = Field(default_factory=uuid4)
    changes: tuple[Change, ...] = Field(default=(), max_length=64)

    @property
    def demo(self):
        return self.uid is None

    @property
    def adapter(self):
        return Adapter(self.venue, self.site, self.demo, self.spot_symbols)

    @property
    def identity(self):
        return self.owner, self.demo, self.id

    @property
    def revoked(self):
        return bool(self.changes and self.changes[-1].action == "revoked")

    def expired(self):
        return self.expires_at is not None and time.time() >= self.expires_at

    def slots(self, mode: Mode) -> list[str]:
        # Bind the native entry to every policy field. Editing a file cannot
        # reassign a secret to another owner/site or enable more privileges.
        roles = ["demo"] if self.demo else (["read", "trade"] if self.trade else ["read"])
        payload = self.model_dump_json(exclude={"changes"})
        return [SERVICE + hashlib.sha256(f"{mode}:{role}:{payload}".encode()).hexdigest() for role in roles]


class Index(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    schema_version: Literal[1] = 1
    profiles: tuple[Profile, ...] = Field(default=(), max_length=100)
    cleanup: tuple[Profile, ...] = Field(default=(), max_length=100)

    def check(self, mode: Mode):
        names, accounts = set(), set()
        for p in self.profiles:
            if not p.changes or p.identity in names or (mode != "public" and not p.demo):
                raise VaultError("configuration")
            if p.demo:
                if p.id != p.venue or p.trade or p.allow_auto or p.allow_swap or p.max_order or p.max_daily:
                    raise VaultError("configuration")
            elif (p.venue, p.uid) in accounts:
                raise VaultError("configuration")
            names.add(p.identity)
            if not p.demo:
                accounts.add((p.venue, p.uid))
        return self


def location(mode: Mode) -> Path:
    from platformdirs import user_config_path

    if mode not in ("practice", "public"):
        raise VaultError("configuration")
    return user_config_path("fd-paper-trading", appauthor=False) / "vault" / f"{mode}.json"


def load(mode: Mode) -> Index:
    path = location(mode)
    try:
        if path.is_symlink() or path.parent.is_symlink():
            raise VaultError("configuration")
        if not path.exists():
            return Index()
        with path.open("rb") as f:
            meta = os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or os.name == "posix" and meta.st_mode & 0o077:
                raise VaultError("configuration")
            data = f.read(MAX_BYTES + 1)
        if len(data) <= MAX_BYTES:
            return Index.model_validate(json.loads(data, object_pairs_hook=unique_fields)).check(mode)
    except (ValueError, OSError, RecursionError):
        pass
    raise VaultError("configuration")


def _save(mode: Mode, index: Index):
    path = location(mode)
    encoded = index.check(mode).model_dump_json(indent=2).encode()
    if len(encoded) > MAX_BYTES:
        raise VaultError("configuration")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())
        except OSError:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def native():
    # Use explicit backends, never an environment-selected plugin, plaintext
    # fallback, keyring CLI or a subprocess carrying credentials.
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            backend = WinVaultKeyring()
            backend.persist = "local machine"
            return backend
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            return Keyring()
        if sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring

            return Keyring()
    except Exception:
        pass
    raise VaultError("unavailable")


def read_slots(backend, mode: Mode, profile: Profile):
    try:
        values = []
        for slot in profile.slots(mode):
            raw = backend.get_password(slot, USER)
            if raw is None:
                raise VaultError("missing")
            secret = credentials(profile.venue, json.loads(raw))
            if not secret:
                raise VaultError("invalid")
            values.append(secret)
        if len({v[0] for v in values}) != len(values):
            raise VaultError("invalid")
        return tuple(values)
    except VaultError:
        raise
    except Exception:
        pass
    raise VaultError("unavailable")
