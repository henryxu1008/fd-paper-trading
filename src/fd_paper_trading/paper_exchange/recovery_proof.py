"""Pure, bounded checks shared by the offline operator and the release gate."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .venue_revisions import HEAD, ROLLBACK_TARGETS

# Downgrades to 6.5.1 and above preserve the workspace identity.
SUPPORTED = (*ROLLBACK_TARGETS[ROLLBACK_TARGETS.index("venue_651_operations"):], HEAD)

Count = Annotated[int, Field(ge=0, le=10**12)]
Millis = Annotated[int, Field(gt=0, le=10**15)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Inventory(Record):
    wallets: Count
    entries: Count
    orders: Count
    ledger_digest: Digest
    funds_digest: Digest
    orders_digest: Digest
    controls_digest: Digest
    sealed_controls_digest: Digest
    strategies_digest: Digest
    days_digest: Digest
    blocked_days: Count


class Snapshot(Record):
    version: Literal["7.5"]
    mode: Literal["target", "rehearsal"]
    target: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")]
    source: Literal["local_synthetic", "public"]
    workspace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
    release: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    revision: Annotated[str, Field(pattern=r"^venue_[a-z0-9_]{1,26}$")]
    host: Digest
    cluster: Digest
    started_ms: Millis
    finished_ms: Millis
    inventory: Inventory
    failures: Count
    unresolved: Count


class Observation(Record):
    operation: Literal["restore", "rollback"]
    snapshots: Annotated[list[Snapshot], Field(min_length=2, max_length=4)]
    backup_ms: Millis | None = None
    failure_ms: Millis | None = None

    def compare(self):
        """Recompute equality and elapsed time. Never accept a supplied verdict."""
        rows = self.snapshots
        first, last = rows[0], rows[-1]
        if last.revision != HEAD:
            raise ValueError("The final database must be on the current schema")
        for row in rows:
            if (row.started_ms > row.finished_ms
                    or any(getattr(row, k) != getattr(first, k)
                           for k in ("mode", "target", "source", "workspace_id"))):
                raise ValueError("Inconsistent site or clock")
        if any(a.finished_ms >= b.started_ms for a, b in zip(rows, rows[1:])):
            raise ValueError("Missing or overlapping observation intervals")
        counts = last.inventory
        measured = dict(started_at=first.started_ms // 1000, wallets=counts.wallets, entries=counts.entries,
                        orders=counts.orders, unresolved=max(row.unresolved for row in rows),
                        blocked_days=max(row.inventory.blocked_days for row in rows),
                        failures=max(row.failures for row in rows))
        inventories = [row.inventory for row in rows]
        if self.operation == "restore":
            # The destination must actually have revoked grants and paused active
            # plans. Never normalize its raw state or a missed seal would pass.
            inventories[0] = first.inventory.model_copy(update={"controls_digest": first.inventory.sealed_controls_digest})
        for name in ("ledger", "funds", "orders", "controls", "strategies", "days"):
            digests = {getattr(row, name + "_digest") for row in inventories}
            measured[name + "_changed"] = int(len(digests) > 1)
        if any(row.sealed_controls_digest != counts.sealed_controls_digest for row in inventories):
            measured["controls_changed"] = 1
        clean = (min(counts.wallets, counts.orders, counts.entries) > 0
                 and not measured["failures"] and not measured["unresolved"] and not measured["blocked_days"]
                 and all(row == counts for row in inventories))
        if self.operation == "restore":
            if (len(rows) != 2 or first.release != last.release or first.revision != last.revision
                    or not self.backup_ms or not self.failure_ms
                    or not first.finished_ms <= self.backup_ms <= self.failure_ms <= last.started_ms):
                raise ValueError("Invalid recovery boundary")
            cross_host = first.mode == "target" and first.host != last.host and first.cluster != last.cluster
            measured.update(cross_host=int(cross_host), rto_ms=last.finished_ms - self.failure_ms,
                            gap_seconds=(self.failure_ms - self.backup_ms + 999) // 1000,
                            entry_deficit=max(0, first.inventory.entries - counts.entries))
            # An aggregate mismatch cannot identify individual missing entries.
            # Only certify zero loss on a frozen source and an identical restore.
            if clean:
                measured.update(missing_entries=0, recovered_entries=0)
            clean = clean and measured["rto_ms"] > 0 and (first.mode == "rehearsal" or cross_host)
        else:
            if len(rows) != 4 or self.backup_ms is not None or self.failure_ms is not None:
                raise ValueError("Expected the full upgrade/rollback/upgrade cycle")
            old, new, back, again = rows
            if (old.revision not in SUPPORTED
                    or old.release == new.release or old.release != back.release or new.release != again.release
                    or old.revision != back.revision or new.revision != again.revision
                    or any((row.host, row.cluster) != (old.host, old.cluster) for row in rows)):
                raise ValueError("Inconsistent rollback sequence")
            measured.update(duration_ms=back.finished_ms - new.finished_ms,
                            errors=int(not clean))
        return clean, measured, last.finished_ms // 1000


def check_proof(record, site, operation):
    """Private evidence in, publishable counters only out. Budgets are applied separately."""
    try:
        proof = Observation.model_validate(record.get("observation"))
        clean, measured, at = proof.compare()
    except ValueError:
        return None
    last = proof.snapshots[-1]
    if (proof.operation != operation or last.mode != "target" or type(record.get("at")) is not int or at > record["at"]
            or any(getattr(last, k) != site.get(k)
                   for k in ("version", "target", "source", "release", "workspace_id"))):
        return None
    fields = ("rto_ms", "gap_seconds", "missing_entries", "recovered_entries", "unresolved") \
        if operation == "restore" else ("duration_ms", "errors")
    matches = all(type(record.get(k)) is int and record[k] == measured.get(k) for k in fields)
    return clean and matches, measured, at
