"""Local CLI-only vault writes. Each edit publishes one complete credential generation."""
import json
import os
import time
from uuid import uuid4

from filelock import FileLock, Timeout

from . import vault_store as store
from .venue_profile import credentials
from .vault_store import Change, Index, Mode, Profile, USER, VaultError


def _clean(mode: Mode, index: Index) -> Index:
    # A crash during staging leaves an unreachable version on this retry list.
    # Never delete a slot that an active profile still names.
    if not index.cleanup:
        return index
    keep = {s for p in index.profiles if not p.revoked for s in p.slots(mode)}
    pending = []
    for profile in index.cleanup:
        try:
            backend = store.native()
            for slot in profile.slots(mode):
                if slot not in keep and backend.get_password(slot, USER) is not None:
                    backend.delete_password(slot, USER)
                    if backend.get_password(slot, USER) is not None:
                        raise VaultError("cleanup")
        except Exception:
            pending.append(profile)
    if len(pending) != len(index.cleanup):
        index = Index(profiles=index.profiles, cleanup=tuple(pending))
        store._save(mode, index)
    return index


def _stage(mode: Mode, profile: Profile, inputs, others):
    slots = profile.slots(mode)
    try:
        if len(slots) != len(inputs):
            raise VaultError("invalid")
        values = [credentials(profile.venue, v) for v in inputs]
        if not all(values) or len({v[0] for v in values}) != len(slots):
            raise VaultError("invalid")
        keys = {v[0] for v in values}
        backend = store.native()
        for other in others:
            if not other.revoked and not other.expired():
                try:
                    active = store.read_slots(backend, mode, other)
                except VaultError as exc:
                    if str(exc) != "missing":
                        raise
                else:
                    if keys.intersection(v[0] for v in active):
                        raise VaultError("duplicate")
        for slot, parts in zip(slots, inputs, strict=True):
            if backend.get_password(slot, USER) is not None:
                raise VaultError("conflict")
            backend.set_password(slot, USER, json.dumps(parts, separators=(",", ":")))
        if store.read_slots(backend, mode, profile) != tuple(values):
            raise VaultError("unavailable")
        return
    except VaultError:
        raise
    except Exception:
        pass
    raise VaultError("unavailable")


def _publish(mode, index, profile, previous, inputs):
    old = next((p for p in index.profiles if p.identity == profile.identity), None)
    if old != previous or (inputs is None and (not old or old.revoked)):
        raise VaultError("conflict")
    if old and not old.revoked and (old.uid, old.site, old.venue) != (profile.uid, profile.site, profile.venue):
        raise VaultError("conflict")
    if inputs is not None and profile.expired():
        raise VaultError("expired")
    others = tuple(p for p in index.profiles if p != old)
    action = "revoked" if inputs is None else ("rotated" if old else "created")
    history = old.changes[-63:] if old else ()
    change = Change(action=action, at=int(time.time()))
    fresh = (old if inputs is None else profile).model_copy(update={
        "version": uuid4(), "changes": (*history, change),
    })
    retired = (old,) if old and not old.revoked else ()
    result = Index(profiles=(*others, fresh), cleanup=(*index.cleanup, *retired)).check(mode)
    if inputs is not None:
        # Record the staging slot first. Readers still see the entire old set.
        staged = Index(profiles=index.profiles, cleanup=(*index.cleanup, fresh))
        store._save(mode, staged)
        try:
            _stage(mode, fresh, inputs, others)
            store._save(mode, result)
        except Exception:
            _clean(mode, staged)
            raise
    else:
        # Local revocation must succeed even when the OS keychain is locked.
        store._save(mode, result)
    return _clean(mode, result)


def publish(mode: Mode, profile: Profile | None = None, *, previous=None, inputs=None) -> Index:
    """Compare with the reviewed version under the writer lock. No profile means retry cleanup."""
    try:
        path = store.location(mode)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink() or os.name == "posix" and path.parent.stat().st_mode & 0o077:
            raise VaultError("configuration")
        with FileLock(str(path) + ".lock", timeout=5):
            index = store.load(mode)
            if not profile or inputs is not None:
                index = _clean(mode, index)  # Revocation must precede any potentially blocking native prompt.
            return _publish(mode, index, profile, previous, inputs) if profile else index
    except VaultError:
        raise
    except Timeout:
        pass
    except (ValueError, OSError):
        pass
    raise VaultError("configuration")
