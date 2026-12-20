"""Manual, deployment-scoped acceptance. No field in this report grants a permission."""
import json
import os
import re
from pathlib import Path

from . import access

TTL = 30 * 86400
MAX_BYTES = 128 * 1024
# Only these counters and disposition codes may leave the evidence reader.
CHECKS = {
    "peak": ("passed", ("concurrency", "requests", "errors", "p95_ms", "limit_ms")),
    "failover": ("taken_over", ("nodes", "duplicates", "duration_ms", "limit_ms")),
    "restore": ("reconciled", ("rto_ms", "rto_limit_ms", "gap_seconds", "gap_limit_seconds",
                                "missing_entries", "unresolved")),
    "rollback": ("rolled_back", ("duration_ms", "limit_ms", "errors")),
    "orders": ("verified", ("unverified",)),
    "funds": ("reconciled", ("differences",)),
    "shutdown": ("stopped", ("duration_ms", "limit_ms", "unexpected_writes")),
    "device": ("verified", ()),
}


def read():
    path = Path(os.getenv("FD_VENUE_EVIDENCE_FILE", ""))
    try:
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return {}
        with path.open("rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        if len(content) <= MAX_BYTES:
            data = json.loads(content.decode("utf-8-sig"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _dated(item, now):
    return (isinstance(item, dict) and type(item.get("at")) is int
            and isinstance(item.get("reference"), str) and bool(item["reference"].strip())
            and 0 <= now - item["at"] < TTL)


def legacy(data, now):
    return {k: True for k in ("backup", "device") if _dated(data.get(k), now) and data[k].get("passed") is True}


def _within_budget(key, m):
    if "limit_ms" in m and (not m["limit_ms"] or m.get("duration_ms", m.get("p95_ms")) > m["limit_ms"]):
        return False
    if key == "peak":
        return 2 <= m["concurrency"] <= m["requests"] and m["errors"] == 0
    if key == "failover":
        return m["nodes"] >= 2 and m["duplicates"] == 0
    if key == "restore":
        return (m["rto_limit_ms"] > 0 and m["rto_ms"] <= m["rto_limit_ms"]
                and m["gap_seconds"] <= m["gap_limit_seconds"] and m["unresolved"] == 0)
    return all(m.get(k, 0) == 0 for k in ("errors", "unverified", "differences", "unexpected_writes"))


def _check(key, item, now):
    if item is None:
        return dict(id=key, status="missing")
    if not _dated(item, now):
        stale = isinstance(item, dict) and type(item.get("at")) is int and now - item["at"] >= TTL
        return dict(id=key, status="expired" if stale else "invalid")
    expected, fields = CHECKS[key]
    if any(type(item.get(k)) is not int or not 0 <= item[k] <= 10**12 for k in fields):
        return dict(id=key, status="invalid")
    measures = {k: item[k] for k in fields}
    disposition = expected if item.get("disposition") == expected else "pending"
    passed = item.get("passed") is True and disposition == expected and _within_budget(key, measures)
    return dict(id=key, status="passed" if passed else "failed", measured_at=item["at"],
                disposition=disposition, measures=measures)


def matrix(data, source, now=None):
    target = os.getenv("FD_EXCHANGE_TARGET", "")
    release = os.getenv("FD_EXCHANGE_RELEASE", "")
    evidence = data.get("acceptance")
    scope = "missing"
    if evidence is not None:
        scope = "mismatch"
        if (isinstance(evidence, dict) and evidence.get("version") == "5.5"
                and evidence.get("scope") == "target" and evidence.get("source") == source
                and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", target) and target == evidence.get("target")
                and re.fullmatch(r"[0-9a-f]{40}", release) and release == evidence.get("release")
                and isinstance(evidence.get("checks"), dict)):
            scope = "matched"
    records = evidence["checks"] if scope == "matched" else {}
    now = access.now() if now is None else now
    checks = [_check(key, records.get(key), now) for key in CHECKS]
    return dict(version="5.5", scope=scope, complete=all(c["status"] == "passed" for c in checks),
                checks=checks)
